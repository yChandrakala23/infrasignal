"""Dashcam pipeline orchestrator — deduplication and report matching.

This module provides two standalone functions used by the pipeline:

  deduplicate(detections)         — merge spatially/temporally close same-class hits
  match_reports(db, detections, radius_m) — link each detection to the nearest report

The ``run_pipeline`` orchestrator (task 8) will be added to this file later.
"""

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from .spatial import haversine_m, reports_near
from . import models as m
from . import dashcam_gps, dashcam_detector

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration helpers
# ---------------------------------------------------------------------------

def _env_float(name: str, default: float) -> float:
    """Read *name* from the environment and coerce to float.

    Falls back to *default* and logs a WARNING if the value is present but
    not parseable.
    """
    raw = os.environ.get(name, "")
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning(
            "dashcam: %s=%r is not a valid float; using default %.1f",
            name, raw, default,
        )
        return default


# ---------------------------------------------------------------------------
# Data type
# ---------------------------------------------------------------------------

@dataclass
class RawDetection:
    """An in-memory detection produced by the pipeline before DB persistence.

    Fields mirror the ``DashcamDetection`` ORM model but carry no DB identity.
    """
    damage_class: str           # D00 | D10 | D20 | D40
    confidence: float           # 0.0 – 1.0
    bbox_norm: list             # [x1, y1, x2, y2] normalised 0–1
    model_version: str
    lat: float
    lon: float
    frame_timestamp: datetime   # UTC, timezone-aware
    is_demo: bool
    matched_report_id: Optional[int] = None
    frame_crop_path: Optional[str] = None


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------

def deduplicate(detections: list) -> list:
    """Merge consecutive detections of the same damage class within
    ``DASHCAM_DEDUPE_RADIUS_M`` metres and 10 seconds.

    Algorithm (matches the design spec exactly):
    1. Sort all detections by ``frame_timestamp`` ascending.
    2. Group by ``damage_class``.
    3. Within each group iterate forward with an ``is_merged`` boolean array.
       For each unmerged detection *d*, collect every subsequent unmerged
       detection *d'* where:
         haversine_m(d, d') <= dedupe_radius_m
         AND |d'.frame_timestamp - d.frame_timestamp| <= 10 s
       Mark them merged; keep the one with the highest confidence.

    Returns a list whose length is <= len(detections).
    The order of survivors in the output matches the order they were first
    encountered during the forward scan (i.e. earliest timestamp wins the
    anchor position).
    """
    if not detections:
        return []

    dedupe_radius_m = _env_float("DASHCAM_DEDUPE_RADIUS_M", 10.0)

    # 1. Sort by timestamp
    sorted_dets = sorted(detections, key=lambda d: d.frame_timestamp)

    # 2. Group by damage_class
    classes: dict[str, list] = {}
    for d in sorted_dets:
        classes.setdefault(d.damage_class, []).append(d)

    survivors: list = []

    # 3. Merge within each class group
    for damage_class, group in classes.items():
        n = len(group)
        is_merged = [False] * n

        for i in range(n):
            if is_merged[i]:
                continue

            # Collect the merge group: d itself plus qualifying neighbours
            merge_group = [group[i]]

            for j in range(i + 1, n):
                if is_merged[j]:
                    continue
                d_anchor = group[i]
                d_cand = group[j]

                dist_m = haversine_m(
                    d_anchor.lat, d_anchor.lon,
                    d_cand.lat, d_cand.lon,
                )
                time_diff_s = abs(
                    (d_cand.frame_timestamp - d_anchor.frame_timestamp)
                    .total_seconds()
                )

                if dist_m <= dedupe_radius_m and time_diff_s <= 10.0:
                    merge_group.append(d_cand)
                    is_merged[j] = True

            # Keep the detection with the highest confidence
            best = max(merge_group, key=lambda d: d.confidence)
            survivors.append(best)

    return survivors


# ---------------------------------------------------------------------------
# Report matching
# ---------------------------------------------------------------------------

def match_reports(db, detections: list, radius_m: float = None) -> list:
    """For each detection, find the nearest citizen report within *radius_m*
    created in the last 90 days.  Sets ``matched_report_id`` on each
    detection in-place and also returns the same list for convenience.

    *radius_m* defaults to ``DASHCAM_MATCH_RADIUS_M`` env var (default 25.0).
    If *radius_m* is supplied explicitly it takes precedence.
    """
    if radius_m is None:
        radius_m = _env_float("DASHCAM_MATCH_RADIUS_M", 25.0)

    for det in detections:
        since = det.frame_timestamp - timedelta(days=90)
        nearby = reports_near(db, det.lat, det.lon, radius_m, since=since)

        if not nearby:
            det.matched_report_id = None
            continue

        # Pick the nearest report when multiple qualify
        nearest = min(
            nearby,
            key=lambda r: haversine_m(det.lat, det.lon, r.lat, r.lon),
        )
        det.matched_report_id = nearest.id

    return detections


# ---------------------------------------------------------------------------
# Full pipeline orchestrator
# ---------------------------------------------------------------------------

def run_pipeline(session_id: int, db) -> dict:
    """Execute the full dashcam processing pipeline for *session_id*.

    Stages
    ------
    1.  Load ``DashcamSession`` from DB; mark ``status="processing"``.
    2.  Parse GPS track from the file(s) in ``session.stored_path``.
    3.  Extract frames (video → cv2 iterator; image batch → sorted file list).
    4.  For each frame: interpolate GPS position, run YOLO inference, build
        ``RawDetection`` objects with crop paths saved.
    5.  Deduplicate raw detections.
    6.  Match detections to nearby citizen reports.
    7.  Persist ``DashcamDetection`` ORM rows with ``status="unverified"``.
    8.  Set ``session.status="done"`` with frame/detection counts; commit.

    Returns
    -------
    dict
        ``{"status": "done",   "frame_count": int, "detection_count": int}``
        or
        ``{"status": "failed", "error": str}`` on GPS-parse failure.

    Any unexpected critical exception is re-raised after marking the session
    ``failed``.
    """
    # ------------------------------------------------------------------
    # Stage 1 — load session and mark processing
    # ------------------------------------------------------------------
    session = db.get(m.DashcamSession, session_id)
    if session is None:
        raise ValueError(f"DashcamSession {session_id} not found")

    session.status = "processing"
    db.commit()

    stored = Path(session.stored_path) if session.stored_path else Path(".")
    crops_dir = stored / "crops"

    try:
        # --------------------------------------------------------------
        # Stage 2 — parse GPS track
        # --------------------------------------------------------------
        track: list = []
        try:
            fmt = (session.track_format or "").lower()
            if fmt == "gpx":
                gpx_path = stored / "track.gpx"
                track_bytes = gpx_path.read_bytes()
                track = dashcam_gps.parse_gpx(track_bytes)
            elif fmt == "csv":
                csv_path = stored / "track.csv"
                track_bytes = csv_path.read_bytes()
                track = dashcam_gps.parse_csv(track_bytes)
            elif fmt == "exif":
                image_exts = {".jpg", ".jpeg", ".png"}
                image_paths = sorted(
                    p for p in stored.iterdir()
                    if p.is_file() and p.suffix.lower() in image_exts
                )
                track = dashcam_gps.extract_exif_track(image_paths)
            else:
                raise ValueError(f"Unknown track_format {session.track_format!r}")

        except ValueError as exc:
            session.status = "failed"
            session.error_message = str(exc)
            db.commit()
            return {"status": "failed", "error": str(exc)}

        # --------------------------------------------------------------
        # Stage 3 — build a frame source (iterator of (ts, array) or
        #           [(path, ts)] for image batches)
        # --------------------------------------------------------------
        is_video = bool(session.video_filename)
        image_position: dict = {}  # photo time -> its own EXIF position

        if is_video:
            video_path = stored / session.video_filename
            start = min((pt.ts for pt in track), default=None)
            frame_source = dashcam_detector.extract_frames(video_path, fps=1.0, start=start)
        else:
            # Image batch: list all JPEG/PNG files sorted by name
            image_exts = {".jpg", ".jpeg", ".png"}
            image_files = sorted(
                p for p in stored.iterdir()
                if p.is_file() and p.suffix.lower() in image_exts
            )
            # Build a simple generator that yields (timestamp, numpy_array)
            # For image batches the timestamp comes from the GPS track
            # interpolation; we seed an arbitrary base and let interpolation
            # clamp as needed.  The actual lat/lon comes from EXIF track, so
            # we just need a usable datetime per image.  We derive it from the
            # track when available, otherwise use file mtime.
            import cv2  # deferred — optional heavy dependency

            def _image_batch_frames(paths):
                for p in paths:
                    try:
                        img = cv2.imread(str(p))
                        if img is None:
                            logger.warning("dashcam pipeline: cannot read image %s; skipping", p)
                            continue
                        # Each photo is placed by its own EXIF GPS, or by a time in its file name
                        # matched against the track. The upload time says nothing about where it was taken.
                        own = dashcam_gps.extract_exif_track([p])
                        if own:
                            image_position[own[0].ts] = own[0]
                            yield own[0].ts, img
                        elif dashcam_detector._TS_RE.search(p.stem):
                            yield dashcam_detector._start_time_from_filename(p), img
                        else:
                            logger.warning("dashcam pipeline: %s has no GPS position or time; skipping", p)
                    except Exception as exc:
                        logger.warning("dashcam pipeline: error reading %s: %s; skipping", p, exc)

            frame_source = _image_batch_frames(image_files)

        # --------------------------------------------------------------
        # Stages 4 — iterate frames, interpolate GPS, run inference
        # --------------------------------------------------------------
        all_raw: list[RawDetection] = []
        frame_count = 0
        unplaced = 0

        for frame_idx, (frame_ts, frame_array) in enumerate(frame_source):
            try:
                # Interpolate GPS position for this frame
                gps_pt = image_position.get(frame_ts)
                if gps_pt is None:
                    times = [pt.ts for pt in track]
                    slack = timedelta(seconds=5)
                    if not times or not (min(times) - slack <= frame_ts <= max(times) + slack):
                        unplaced += 1  # outside the GPS track: the position is unknown, so nothing is recorded
                        continue
                    gps_pt = dashcam_gps.interpolate_position(track, frame_ts)
                lat, lon = gps_pt.lat, gps_pt.lon

                # Run YOLO inference (returns [] when model not loaded)
                raw_detections = dashcam_detector.run_inference(frame_array)

                for det_idx, det in enumerate(raw_detections):
                    crop_name = f"det_{session_id}_{frame_idx}_{det_idx}"
                    crop_path = dashcam_detector.save_crop(
                        frame_array,
                        det.bbox_norm,
                        crops_dir,
                        crop_name,
                    )

                    all_raw.append(
                        RawDetection(
                            damage_class=det.damage_class,
                            confidence=det.confidence,
                            bbox_norm=det.bbox_norm,
                            model_version=det.model_version,
                            lat=lat,
                            lon=lon,
                            frame_timestamp=frame_ts,
                            is_demo=bool(session.is_demo),
                            frame_crop_path=crop_path,
                        )
                    )

                frame_count += 1

            except Exception as exc:  # single-frame failure — skip, don't halt
                logger.warning(
                    "dashcam pipeline: error on frame %d of session %d: %s; skipping",
                    frame_idx, session_id, exc,
                )

        # --------------------------------------------------------------
        # Stage 5 — deduplication
        # --------------------------------------------------------------
        if unplaced and not frame_count:
            msg = "No frame time falls inside the GPS track. Check that the video and the track are from the same trip."
            session.status, session.error_message = "failed", msg
            db.commit()
            return {"status": "failed", "error": msg}
        if unplaced:
            session.error_message = f"{unplaced} frame(s) outside the GPS track were skipped."
        deduped = deduplicate(all_raw)

        # --------------------------------------------------------------
        # Stage 6 — report matching
        # --------------------------------------------------------------
        match_reports(db, deduped)

        # --------------------------------------------------------------
        # Stage 7 — persist DashcamDetection rows
        # --------------------------------------------------------------
        for raw in deduped:
            det_row = m.DashcamDetection(
                source_id=session_id,
                frame_timestamp=raw.frame_timestamp,
                lat=raw.lat,
                lon=raw.lon,
                damage_class=raw.damage_class,
                confidence=raw.confidence,
                bbox=raw.bbox_norm,
                frame_crop_path=raw.frame_crop_path,
                model_version=raw.model_version,
                is_demo=raw.is_demo,
                status="unverified",
                reviewed_by=None,
                reviewed_at=None,
                matched_report_id=raw.matched_report_id,
            )
            db.add(det_row)

        # --------------------------------------------------------------
        # Stage 8 — mark session done
        # --------------------------------------------------------------
        session.status = "done"
        session.frame_count = frame_count
        session.detection_count = len(deduped)
        db.commit()

        return {
            "status": "done",
            "frame_count": frame_count,
            "detection_count": len(deduped),
        }

    except Exception as exc:
        # Critical error: mark session failed, then re-raise so the caller
        # (background thread) can log the full traceback.
        try:
            session.status = "failed"
            existing = session.error_message or ""
            session.error_message = (existing + "\n" + str(exc)).strip()
            db.commit()
        except Exception:
            pass  # don't obscure the original exception
        raise
