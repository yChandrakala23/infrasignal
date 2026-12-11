"""Unit tests for dashcam_gps — parsing, interpolation, and serialization.

Task 15.1: edge-case unit tests (no Hypothesis; property tests are 15.2–15.5).
Requirements: 19.6, 23.2, 24.2, 3.1–3.4
"""

import io
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest

from app.dashcam_gps import (
    TrackPoint,
    parse_csv,
    parse_gpx,
    extract_exif_track,
    interpolate_position,
    serialize_gpx,
    serialize_csv,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_BASE_TS = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


def _utc(second: int = 0) -> datetime:
    """Return a UTC datetime offset by *second* seconds from a fixed base timestamp."""
    return _BASE_TS + timedelta(seconds=second)


def _csv_bytes(*rows: str, header="timestamp,lat,lon") -> bytes:
    return (header + "\n" + "\n".join(rows)).encode()


_MINIMAL_GPX = b"""\
<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
  <trk><trkseg>
    <trkpt lat="12.971598" lon="77.594562"><time>2024-01-01T10:00:00Z</time></trkpt>
    <trkpt lat="12.972000" lon="77.595000"><time>2024-01-01T10:00:30Z</time></trkpt>
  </trkseg></trk>
</gpx>
"""


# ---------------------------------------------------------------------------
# parse_csv — missing columns
# ---------------------------------------------------------------------------

class TestParseCsvMissingColumns:
    def test_missing_lat_raises(self):
        """parse_csv raises ValueError when 'lat' column is missing."""
        data = _csv_bytes(
            "2024-01-01T10:00:00Z,77.594562",
            header="timestamp,lon",
        )
        with pytest.raises(ValueError, match="lat"):
            parse_csv(data)

    def test_missing_timestamp_raises(self):
        """parse_csv raises ValueError when 'timestamp' column is missing."""
        data = _csv_bytes(
            "12.971598,77.594562",
            header="lat,lon",
        )
        with pytest.raises(ValueError, match="timestamp"):
            parse_csv(data)

    def test_missing_lon_raises(self):
        """parse_csv raises ValueError when 'lon' column is missing."""
        data = _csv_bytes(
            "2024-01-01T10:00:00Z,12.971598",
            header="timestamp,lat",
        )
        with pytest.raises(ValueError, match="lon"):
            parse_csv(data)


# ---------------------------------------------------------------------------
# parse_gpx — malformed XML and valid document
# ---------------------------------------------------------------------------

class TestParseGpx:
    def test_malformed_xml_raises(self):
        """parse_gpx raises ValueError on malformed XML."""
        with pytest.raises(ValueError, match="[Mm]alformed|[Pp]arse|XML"):
            parse_gpx(b"<this is not valid xml<<<")

    def test_minimal_valid_gpx(self):
        """parse_gpx returns a correct list from a minimal valid GPX document."""
        points = parse_gpx(_MINIMAL_GPX)

        assert len(points) == 2

        p0, p1 = points  # sorted by time

        # Coordinates
        assert abs(p0.lat - 12.971598) < 1e-6
        assert abs(p0.lon - 77.594562) < 1e-6
        assert abs(p1.lat - 12.972000) < 1e-6
        assert abs(p1.lon - 77.595000) < 1e-6

        # Timestamps are UTC-aware
        assert p0.ts.tzinfo is not None
        assert p1.ts.tzinfo is not None
        assert p0.ts == datetime(2024, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        assert p1.ts == datetime(2024, 1, 1, 10, 0, 30, tzinfo=timezone.utc)

        # interp_method
        assert p0.interp_method == "gpx_waypoint"
        assert p1.interp_method == "gpx_waypoint"

    def test_gpx_sorted_by_time(self):
        """parse_gpx returns points sorted by ascending timestamp."""
        gpx = b"""\
<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
  <trk><trkseg>
    <trkpt lat="1.0" lon="1.0"><time>2024-01-01T10:00:30Z</time></trkpt>
    <trkpt lat="0.0" lon="0.0"><time>2024-01-01T10:00:00Z</time></trkpt>
  </trkseg></trk>
</gpx>
"""
        points = parse_gpx(gpx)
        assert points[0].ts < points[1].ts

    def test_empty_gpx_returns_empty_list(self):
        """parse_gpx returns an empty list when no track points are present."""
        gpx = b"""\
<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
  <trk><trkseg></trkseg></trk>
</gpx>
"""
        assert parse_gpx(gpx) == []


# ---------------------------------------------------------------------------
# extract_exif_track — image with no GPS EXIF
# ---------------------------------------------------------------------------

class TestExtractExifTrack:
    def test_no_exif_gps_returns_empty(self, tmp_path: Path):
        """extract_exif_track returns an empty list for a JPEG with no GPS EXIF."""
        from PIL import Image

        img_path = tmp_path / "no_gps.jpg"
        img = Image.new("RGB", (8, 8), color=(128, 128, 128))
        img.save(img_path, format="JPEG")

        result = extract_exif_track([img_path])
        assert result == []

    def test_nonexistent_file_skipped(self, tmp_path: Path):
        """extract_exif_track silently skips files that cannot be opened."""
        result = extract_exif_track([tmp_path / "does_not_exist.jpg"])
        assert result == []

    def test_empty_list_returns_empty(self):
        """extract_exif_track on empty input returns empty list."""
        assert extract_exif_track([]) == []


# ---------------------------------------------------------------------------
# interpolate_position — error conditions
# ---------------------------------------------------------------------------

class TestInterpolateErrors:
    def test_empty_track_raises(self):
        """interpolate_position raises ValueError on an empty track."""
        with pytest.raises(ValueError, match="[Ee]mpty|empty"):
            interpolate_position([], _utc())

    def test_naive_datetime_raises(self):
        """interpolate_position raises ValueError on a naive (non-UTC) datetime."""
        track = [TrackPoint(ts=_utc(0), lat=0.0, lon=0.0, interp_method="gpx_waypoint")]
        naive = datetime(2024, 1, 1, 10, 0, 0)  # no tzinfo
        with pytest.raises(ValueError, match="[Tt]imezone|timezone|naive"):
            interpolate_position(track, naive)


# ---------------------------------------------------------------------------
# interpolate_position — clamping
# ---------------------------------------------------------------------------

class TestInterpolateClamping:
    @pytest.fixture
    def two_point_track(self):
        return [
            TrackPoint(ts=_utc(second=0), lat=10.0, lon=20.0, interp_method="gpx_waypoint"),
            TrackPoint(ts=_utc(second=60), lat=10.6, lon=20.6, interp_method="gpx_waypoint"),
        ]

    def test_clamp_before_start(self, two_point_track):
        """interpolate_position returns first point's coords for a timestamp before the track."""
        result = interpolate_position(two_point_track, _utc(second=0) - timedelta(seconds=5))
        assert result.lat == 10.0
        assert result.lon == 20.0
        assert result.interp_method == "clamp_start"

    def test_clamp_at_exact_start(self, two_point_track):
        """interpolate_position clamps to start for a timestamp equal to the first point."""
        result = interpolate_position(two_point_track, _utc(second=0))
        assert result.lat == 10.0
        assert result.lon == 20.0
        assert result.interp_method == "clamp_start"

    def test_clamp_after_end(self, two_point_track):
        """interpolate_position returns last point's coords for a timestamp after the track."""
        result = interpolate_position(two_point_track, _utc(second=60) + timedelta(seconds=5))
        assert result.lat == 10.6
        assert result.lon == 20.6
        assert result.interp_method == "clamp_end"

    def test_clamp_at_exact_end(self, two_point_track):
        """interpolate_position clamps to end for a timestamp equal to the last point."""
        result = interpolate_position(two_point_track, _utc(second=60))
        assert result.lat == 10.6
        assert result.lon == 20.6
        assert result.interp_method == "clamp_end"


# ---------------------------------------------------------------------------
# interpolate_position — midpoint interpolation
# ---------------------------------------------------------------------------

class TestInterpolateMidpoint:
    def test_exact_midpoint(self):
        """interpolate_position returns exact midpoint coords at halfway timestamp."""
        track = [
            TrackPoint(ts=_utc(second=0), lat=0.0, lon=0.0, interp_method="gpx_waypoint"),
            TrackPoint(ts=_utc(second=20), lat=1.0, lon=2.0, interp_method="gpx_waypoint"),
        ]
        mid_ts = _utc(second=10)
        result = interpolate_position(track, mid_ts)

        assert abs(result.lat - 0.5) < 1e-9
        assert abs(result.lon - 1.0) < 1e-9
        assert result.interp_method == "linear"

    def test_one_quarter_interpolation(self):
        """interpolate_position returns 25% position at one-quarter timestamp."""
        track = [
            TrackPoint(ts=_utc(second=0), lat=0.0, lon=0.0, interp_method="gpx_waypoint"),
            TrackPoint(ts=_utc(second=40), lat=4.0, lon=8.0, interp_method="gpx_waypoint"),
        ]
        result = interpolate_position(track, _utc(second=10))
        assert abs(result.lat - 1.0) < 1e-9
        assert abs(result.lon - 2.0) < 1e-9
        assert result.interp_method == "linear"


# ---------------------------------------------------------------------------
# interpolate_position — gap flagging
# ---------------------------------------------------------------------------

class TestInterpolateGapFlag:
    def test_gap_over_60s_flags_method(self):
        """interpolate_position sets interp_method='linear_gap_flagged' for a gap > 60 s."""
        track = [
            TrackPoint(ts=_utc(second=0), lat=0.0, lon=0.0, interp_method="gpx_waypoint"),
            TrackPoint(ts=_utc(second=120), lat=1.0, lon=1.0, interp_method="gpx_waypoint"),
        ]
        result = interpolate_position(track, _utc(second=60))
        assert result.interp_method == "linear_gap_flagged"

    def test_gap_exactly_60s_not_flagged(self):
        """interpolate_position does NOT flag a gap of exactly 60 s."""
        track = [
            TrackPoint(ts=_utc(second=0), lat=0.0, lon=0.0, interp_method="gpx_waypoint"),
            TrackPoint(ts=_utc(second=60), lat=0.0, lon=0.0, interp_method="gpx_waypoint"),
        ]
        # ts at the boundary is clamped to end, not interpolated, so use a point
        # that sits strictly between two points with exactly-60s gap.
        track2 = [
            TrackPoint(ts=_utc(second=0), lat=0.0, lon=0.0, interp_method="gpx_waypoint"),
            TrackPoint(ts=_utc(second=60), lat=1.0, lon=1.0, interp_method="gpx_waypoint"),
            TrackPoint(ts=_utc(second=120), lat=2.0, lon=2.0, interp_method="gpx_waypoint"),
        ]
        result = interpolate_position(track2, _utc(second=30))
        assert result.interp_method == "linear"

    def test_gap_61s_flagged(self):
        """interpolate_position flags a gap of 61 s."""
        track = [
            TrackPoint(ts=_utc(second=0), lat=0.0, lon=0.0, interp_method="gpx_waypoint"),
            TrackPoint(ts=_utc(second=61), lat=1.0, lon=1.0, interp_method="gpx_waypoint"),
            TrackPoint(ts=_utc(second=122), lat=2.0, lon=2.0, interp_method="gpx_waypoint"),
        ]
        result = interpolate_position(track, _utc(second=30))
        assert result.interp_method == "linear_gap_flagged"


# ---------------------------------------------------------------------------
# Serializer smoke tests (round-trip sanity; full property tests are 15.4–15.5)
# ---------------------------------------------------------------------------

class TestSerializers:
    @pytest.fixture
    def sample_track(self):
        return [
            TrackPoint(ts=_utc(second=0), lat=12.9716, lon=77.5946, interp_method="gpx_waypoint"),
            TrackPoint(ts=_utc(second=30), lat=12.9720, lon=77.5950, interp_method="gpx_waypoint"),
        ]

    def test_serialize_gpx_produces_valid_xml(self, sample_track):
        """serialize_gpx produces a string that parse_gpx can re-parse."""
        gpx_str = serialize_gpx(sample_track)
        assert isinstance(gpx_str, str)
        reparsed = parse_gpx(gpx_str.encode())
        assert len(reparsed) == len(sample_track)

    def test_serialize_csv_produces_parseable_csv(self, sample_track):
        """serialize_csv produces a string that parse_csv can re-parse."""
        csv_str = serialize_csv(sample_track)
        assert isinstance(csv_str, str)
        assert csv_str.splitlines()[0].startswith("timestamp")
        reparsed = parse_csv(csv_str.encode())
        assert len(reparsed) == len(sample_track)

    def test_serialize_gpx_empty_track(self):
        """serialize_gpx handles an empty track without error."""
        result = serialize_gpx([])
        assert "<gpx" in result

    def test_serialize_csv_empty_track(self):
        """serialize_csv handles an empty track — header row only."""
        result = serialize_csv([])
        assert result.strip() == "timestamp,lat,lon"
