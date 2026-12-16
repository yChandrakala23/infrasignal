"""GPS track parsing, interpolation, and serialization for the dashcam pipeline.

Supported formats:
  - GPX 1.1 (stdlib xml.etree.ElementTree, no gpxpy)
  - CSV with required columns: timestamp, lat, lon  (pandas)
  - EXIF GPS extracted from JPEG/PNG image files  (Pillow)

Public API
----------
TrackPoint          – dataclass for a single GPS fix
parse_gpx           – bytes → list[TrackPoint]
parse_csv           – bytes → list[TrackPoint]
extract_exif_track  – list[Path] → list[TrackPoint]
interpolate_position– (track, datetime) → TrackPoint
serialize_gpx       – list[TrackPoint] → str (GPX 1.1 XML)
serialize_csv       – list[TrackPoint] → str (CSV)
"""

import io
import logging
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import List

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# GPX 1.1 namespace
# ---------------------------------------------------------------------------
_GPX_NS = "http://www.topografix.com/GPX/1/1"


# ---------------------------------------------------------------------------
# Data type
# ---------------------------------------------------------------------------

@dataclass
class TrackPoint:
    """One point on a GPS track.

    ts              UTC, timezone-aware datetime.
    lat, lon        Decimal degrees (WGS-84).
    interp_method   How this point was obtained:
                      "gpx_waypoint"       – directly from a <trkpt>
                      "csv_row"            – directly from a CSV row
                      "exif"               – from image EXIF GPS data
                      "linear"             – linearly interpolated
                      "linear_gap_flagged" – interpolated over a >60 s gap
                      "clamp_start"        – query before first point → first point
                      "clamp_end"          – query after last point  → last point
    """
    ts: datetime
    lat: float
    lon: float
    interp_method: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require_tz(ts: datetime) -> None:
    """Raise ValueError if *ts* is not timezone-aware."""
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise ValueError(
            "interpolate_position requires a timezone-aware datetime; "
            f"got naive datetime {ts!r}"
        )


def _parse_iso_utc(s: str) -> datetime:
    """Parse an ISO 8601 UTC timestamp (e.g. '2024-01-01T10:00:00Z' or
    '2024-01-01T10:00:00+00:00') and return a timezone-aware UTC datetime."""
    s = s.strip()
    # Replace trailing 'Z' with '+00:00' for fromisoformat compatibility
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as exc:
        raise ValueError(f"Cannot parse timestamp {s!r}: {exc}") from exc
    if dt.tzinfo is None:
        # Assume UTC if no timezone given
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _validate_lat(lat: float, source: str = "") -> None:
    if not (-90.0 <= lat <= 90.0):
        raise ValueError(
            f"Latitude {lat} out of range [-90, 90]{' in ' + source if source else ''}"
        )


def _validate_lon(lon: float, source: str = "") -> None:
    if not (-180.0 <= lon <= 180.0):
        raise ValueError(
            f"Longitude {lon} out of range [-180, 180]{' in ' + source if source else ''}"
        )


# ---------------------------------------------------------------------------
# GPX parser
# ---------------------------------------------------------------------------

def parse_gpx(content: bytes) -> List[TrackPoint]:
    """Parse a GPX 1.1 file and return a list of TrackPoints sorted by time.

    Uses xml.etree.ElementTree from the Python standard library only.

    Raises ValueError on malformed XML or when a track point is missing
    required elements (latitude, longitude, or <time>).
    Returns an empty list when the document contains no track points.
    """
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed GPX XML: {exc}") from exc

    ns = _GPX_NS

    # Support both namespaced and un-namespaced GPX documents
    def _find_trkpts(root_el):
        # Try with namespace first
        pts = root_el.findall(f".//{{{ns}}}trkpt")
        if not pts:
            # Fallback: no namespace (some generators omit it)
            pts = root_el.findall(".//trkpt")
        return pts

    trkpts = _find_trkpts(root)
    if not trkpts:
        return []

    points: List[TrackPoint] = []
    for idx, trkpt in enumerate(trkpts):
        lat_s = trkpt.get("lat")
        lon_s = trkpt.get("lon")
        if lat_s is None or lon_s is None:
            raise ValueError(
                f"GPX track point #{idx} is missing lat or lon attribute"
            )
        try:
            lat = float(lat_s)
            lon = float(lon_s)
        except ValueError as exc:
            raise ValueError(
                f"GPX track point #{idx} has non-numeric coordinates: {exc}"
            ) from exc

        _validate_lat(lat, source=f"GPX track point #{idx}")
        _validate_lon(lon, source=f"GPX track point #{idx}")

        # <time> element (required for interpolation)
        # NOTE: Use explicit `is None` checks — Element.__bool__ tests len(children),
        # so a leaf <time> element (no children) would be falsy in boolean context.
        _time_ns = trkpt.find(f"{{{ns}}}time")
        time_el = _time_ns if _time_ns is not None else trkpt.find("time")
        if time_el is None or not (time_el.text or "").strip():
            raise ValueError(
                f"GPX track point #{idx} is missing a <time> element"
            )
        ts = _parse_iso_utc(time_el.text.strip())

        points.append(TrackPoint(ts=ts, lat=lat, lon=lon, interp_method="gpx_waypoint"))

    points.sort(key=lambda p: p.ts)
    return points


# ---------------------------------------------------------------------------
# CSV parser
# ---------------------------------------------------------------------------

def parse_csv(content: bytes) -> List[TrackPoint]:
    """Parse a CSV track file and return a list of TrackPoints sorted by time.

    Required columns (case-insensitive): timestamp, lat, lon.

    Raises ValueError when any required column is absent.
    """
    import pandas as pd  # deferred import – heavy dependency

    try:
        df = pd.read_csv(io.BytesIO(content))
    except Exception as exc:
        raise ValueError(f"Cannot read CSV: {exc}") from exc

    # Case-insensitive column lookup
    col_map = {c.lower(): c for c in df.columns}
    required = {"timestamp", "lat", "lon"}
    missing = required - set(col_map)
    if missing:
        raise ValueError(f"Missing required columns: {', '.join(sorted(missing))}")

    ts_col = col_map["timestamp"]
    lat_col = col_map["lat"]
    lon_col = col_map["lon"]

    points: List[TrackPoint] = []
    for row_idx, row in df.iterrows():
        ts = _parse_iso_utc(str(row[ts_col]))
        try:
            lat = float(row[lat_col])
            lon = float(row[lon_col])
        except (ValueError, TypeError) as exc:
            raise ValueError(
                f"CSV row {row_idx}: non-numeric coordinate: {exc}"
            ) from exc

        _validate_lat(lat, source=f"CSV row {row_idx}")
        _validate_lon(lon, source=f"CSV row {row_idx}")

        points.append(TrackPoint(ts=ts, lat=lat, lon=lon, interp_method="csv_row"))

    points.sort(key=lambda p: p.ts)
    return points


# ---------------------------------------------------------------------------
# EXIF GPS extractor
# ---------------------------------------------------------------------------

def _dms_to_decimal(dms_rationals, ref: str) -> float:
    """Convert DMS (degrees/minutes/seconds as (numerator, denominator) tuples)
    to decimal degrees.  *ref* is 'N', 'S', 'E', or 'W'."""
    def _ratio(r):
        # Pillow may return IFDRational, plain float, int, or (num, den) tuple
        if isinstance(r, tuple):
            return r[0] / r[1] if r[1] != 0 else 0.0
        try:
            # IFDRational or plain numeric
            return float(r)
        except Exception:
            return 0.0

    deg = _ratio(dms_rationals[0])
    minutes = _ratio(dms_rationals[1])
    seconds = _ratio(dms_rationals[2])
    decimal = deg + minutes / 60.0 + seconds / 3600.0
    if ref in ("S", "W"):
        decimal = -decimal
    return decimal


def extract_exif_track(image_paths: List[Path]) -> List[TrackPoint]:
    """Extract GPS TrackPoints from EXIF data in a list of images.

    Images with no GPS EXIF are silently skipped.
    Returns an empty list if no images contain GPS data.
    """
    from PIL import Image, ExifTags  # deferred import

    # Build a tag name → tag id mapping
    _TAG_ID = {v: k for k, v in ExifTags.TAGS.items()}
    GPS_INFO_TAG = _TAG_ID.get("GPSInfo", 34853)

    points: List[TrackPoint] = []

    for img_path in image_paths:
        img_path = Path(img_path)
        try:
            with Image.open(img_path) as img:
                exif_data = img._getexif()  # type: ignore[attr-defined]
        except Exception as exc:
            logger.debug("Cannot open %s for EXIF: %s", img_path, exc)
            continue

        if not exif_data:
            continue

        gps_info = exif_data.get(GPS_INFO_TAG)
        if not gps_info:
            continue

        # GPSInfo keys are numeric; map them via GPSInfo tag dict
        gps_tags = ExifTags.GPSTAGS  # e.g. {1: "GPSLatitudeRef", 2: "GPSLatitude", ...}
        gps_named = {gps_tags.get(k, k): v for k, v in gps_info.items()}

        lat_dms = gps_named.get("GPSLatitude")
        lat_ref = gps_named.get("GPSLatitudeRef", "N")
        lon_dms = gps_named.get("GPSLongitude")
        lon_ref = gps_named.get("GPSLongitudeRef", "E")

        if lat_dms is None or lon_dms is None:
            continue

        try:
            lat = _dms_to_decimal(lat_dms, lat_ref)
            lon = _dms_to_decimal(lon_dms, lon_ref)
        except Exception as exc:
            logger.debug("Cannot convert DMS for %s: %s", img_path, exc)
            continue

        # Validate coordinate ranges; skip silently if out of range
        try:
            _validate_lat(lat)
            _validate_lon(lon)
        except ValueError:
            continue

        # Timestamp: try GPS timestamp in EXIF, fall back to file mtime
        ts: datetime | None = None
        gps_date = gps_named.get("GPSDateStamp") or gps_named.get("GPSDate")
        gps_time = gps_named.get("GPSTimeStamp")
        if gps_date and gps_time:
            try:
                # GPSDateStamp format: "YYYY:MM:DD"
                date_str = str(gps_date).replace(":", "-")
                # GPSTimeStamp is a tuple of three rationals: (H, M, S)
                def _r(x):
                    if isinstance(x, tuple):
                        return x[0] / x[1] if x[1] else 0.0
                    return float(x)
                h = int(_r(gps_time[0]))
                m = int(_r(gps_time[1]))
                s_full = _r(gps_time[2])
                s = int(s_full)
                us = int((s_full - s) * 1_000_000)
                ts = datetime.fromisoformat(f"{date_str}T{h:02d}:{m:02d}:{s:02d}").replace(
                    microsecond=us, tzinfo=timezone.utc
                )
            except Exception as exc:
                logger.debug("Cannot parse GPS timestamp for %s: %s", img_path, exc)

        if ts is None:
            # Fall back to file modification time
            try:
                mtime = img_path.stat().st_mtime
                ts = datetime.fromtimestamp(mtime, tz=timezone.utc)
            except Exception:
                ts = datetime.now(timezone.utc)

        points.append(TrackPoint(ts=ts, lat=lat, lon=lon, interp_method="exif"))

    points.sort(key=lambda p: p.ts)
    return points


# ---------------------------------------------------------------------------
# Interpolation
# ---------------------------------------------------------------------------

def interpolate_position(track: List[TrackPoint], ts: datetime) -> TrackPoint:
    """Return the GPS position at timestamp *ts* by linear interpolation.

    Parameters
    ----------
    track:
        A non-empty list of TrackPoints (need not be sorted; will be sorted
        internally).
    ts:
        A timezone-aware UTC datetime for which the position is requested.

    Returns
    -------
    A new TrackPoint with the interpolated (or clamped) position.
    The *interp_method* field records how the position was derived:
      "clamp_start"        – ts is at or before the first track point
      "clamp_end"          – ts is at or after the last track point
      "linear"             – linear interpolation between two surrounding points
      "linear_gap_flagged" – interpolated, but the surrounding gap > 60 seconds

    Raises
    ------
    ValueError  if the track is empty.
    ValueError  if *ts* is a naive (non-timezone-aware) datetime.
    """
    if not track:
        raise ValueError("Track is empty")

    _require_tz(ts)

    sorted_track = sorted(track, key=lambda p: p.ts)
    first = sorted_track[0]
    last = sorted_track[-1]

    # Clamp to start
    if ts <= first.ts:
        return TrackPoint(
            ts=ts, lat=first.lat, lon=first.lon, interp_method="clamp_start"
        )

    # Clamp to end
    if ts >= last.ts:
        return TrackPoint(
            ts=ts, lat=last.lat, lon=last.lon, interp_method="clamp_end"
        )

    # Find the two surrounding points
    p1 = p2 = None
    for i in range(len(sorted_track) - 1):
        if sorted_track[i].ts <= ts <= sorted_track[i + 1].ts:
            p1 = sorted_track[i]
            p2 = sorted_track[i + 1]
            break

    # Should never be None given the clamp checks above, but guard anyway
    if p1 is None or p2 is None:  # pragma: no cover
        return TrackPoint(ts=ts, lat=last.lat, lon=last.lon, interp_method="clamp_end")

    gap_s = (p2.ts - p1.ts).total_seconds()
    span_s = (ts - p1.ts).total_seconds()

    if gap_s == 0:
        # Identical timestamps: return p1's position
        frac = 0.0
    else:
        frac = span_s / gap_s

    lat = p1.lat + frac * (p2.lat - p1.lat)
    lon = p1.lon + frac * (p2.lon - p1.lon)

    if gap_s > 60.0:
        logger.warning(
            "GPS interpolation gap of %.1f s between %s and %s exceeds 60 s; "
            "position accuracy may be reduced.",
            gap_s, p1.ts.isoformat(), p2.ts.isoformat(),
        )
        method = "linear_gap_flagged"
    else:
        method = "linear"

    return TrackPoint(ts=ts, lat=lat, lon=lon, interp_method=method)


# ---------------------------------------------------------------------------
# Serializers (round-trip counterparts)
# ---------------------------------------------------------------------------

def serialize_gpx(track: List[TrackPoint]) -> str:
    """Serialize a list of TrackPoints to a GPX 1.1 XML string.

    The output is a minimal but valid GPX document containing a single
    <trk><trkseg> with one <trkpt> per point.  Timestamps are emitted in
    ISO 8601 UTC format ending with 'Z', e.g. '2024-01-01T10:00:00Z'.
    """
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<gpx version="1.1" creator="InfraSignal"',
        f'     xmlns="{_GPX_NS}">',
        "  <trk>",
        "    <trkseg>",
    ]
    for pt in track:
        # Ensure UTC, format as ISO 8601 with trailing Z
        ts_utc = pt.ts.astimezone(timezone.utc)
        ts_str = ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(
            f'      <trkpt lat="{pt.lat:.9f}" lon="{pt.lon:.9f}">'
            f"<time>{ts_str}</time></trkpt>"
        )
    lines += [
        "    </trkseg>",
        "  </trk>",
        "</gpx>",
    ]
    return "\n".join(lines)


def serialize_csv(track: List[TrackPoint]) -> str:
    """Serialize a list of TrackPoints to a CSV string with header row.

    Columns: timestamp, lat, lon.
    Timestamps are emitted in ISO 8601 UTC format ending with 'Z'.
    """
    rows = ["timestamp,lat,lon"]
    for pt in track:
        ts_utc = pt.ts.astimezone(timezone.utc)
        ts_str = ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        rows.append(f"{ts_str},{pt.lat:.9f},{pt.lon:.9f}")
    return "\n".join(rows)
