"""Dashcam API router — upload, session management, review, and stats.

Task 9 implements POST /sessions.
Task 10 adds GET /detections, PATCH /detections/{id}/review, GET /stats.
"""
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..db import SessionLocal, get_db
from ..deps import officer
from .. import models as m
from .. import dashcam_detector
from ..dashcam_pipeline import run_pipeline
from ..dashcam_gps import extract_exif_track
from .. import dashcam_upload as up

logger = logging.getLogger(__name__)

UPLOAD_DIR = os.getenv("UPLOAD_DIR", "uploads")

router = APIRouter(prefix="/api/gov/dashcam", tags=["dashcam"])

# ---------------------------------------------------------------------------
# Allowed file extensions
# ---------------------------------------------------------------------------

_VIDEO_EXTS = {".mp4", ".avi", ".mov"}
_IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
_TRACK_EXTS = {".gpx", ".csv"}


# ---------------------------------------------------------------------------
# Background task wrapper — owns its own DB session
# ---------------------------------------------------------------------------

def _run_pipeline_bg(session_id: int) -> None:
    """Run the pipeline in a BackgroundTasks thread with its own DB session."""
    db = SessionLocal()
    try:
        run_pipeline(session_id, db)
    except Exception as exc:
        logger.error(
            "dashcam: background pipeline failed for session %d: %s",
            session_id, exc, exc_info=True,
        )
    finally:
        db.close()


# ---------------------------------------------------------------------------
# POST /sessions
# ---------------------------------------------------------------------------

@router.post("/sessions", status_code=202)
async def create_session(
    background_tasks: BackgroundTasks,
    video: Optional[UploadFile] = File(None),
    images: Optional[List[UploadFile]] = File(None),
    track_file: Optional[UploadFile] = File(None),
    is_demo: bool = Form(False),
    u=Depends(officer),
    db: Session = Depends(get_db),
):
    """Upload dashcam footage with a GPS track and trigger the detection pipeline.

    At least one of *video* or *images* must be provided.
    GPS must come from *track_file* (GPX/CSV) or from EXIF data embedded in
    the uploaded images.  Returns HTTP 202 immediately; processing continues
    in a background thread.

    HTTP 400  — no footage provided, or no usable GPS found.
    HTTP 503  — detection model weights are not loaded.
    """
    # ------------------------------------------------------------------
    # Validate: at least one source of footage
    # ------------------------------------------------------------------
    has_video = video is not None and video.filename
    has_images = bool(images and any(f.filename for f in images))

    if not has_video and not has_images:
        raise HTTPException(400, detail="Provide at least one video file or one or more images")

    # ------------------------------------------------------------------
    # Validate: model must be loaded
    # ------------------------------------------------------------------
    if dashcam_detector._model is None:
        raise HTTPException(503, detail="Detection unavailable: model weights not loaded")

    # ------------------------------------------------------------------
    # Read uploaded bytes early so we can probe EXIF before creating DB rows
    # ------------------------------------------------------------------
    video_bytes: Optional[bytes] = None
    video_ext: str = ""
    if has_video:
        video_ext = Path(video.filename).suffix.lower()
        video_bytes = await up.read_limited(video, up.limits()["video"], "video")
        up.check_video(video_bytes, video_ext)

    image_data: list[tuple[str, bytes]] = []  # (original_filename, bytes)
    if has_images:
        named = [f for f in images if f.filename]
        if len(named) > up.limits()["images"]:
            raise HTTPException(413, detail=f"At most {up.limits()['images']} images per upload")
        for img_file in named:
            data = await up.read_limited(img_file, up.limits()["image"], "image")
            up.check_image(data, Path(img_file.filename).suffix.lower())
            image_data.append((img_file.filename, data))

    track_bytes: Optional[bytes] = None
    track_ext: str = ""
    if track_file and track_file.filename:
        track_ext = Path(track_file.filename).suffix.lower()
        track_bytes = await up.read_limited(track_file, up.limits()["track"], "GPS track file")
        if track_ext in up.TRACK_EXTS:
            up.check_track(track_bytes, track_ext)

    # ------------------------------------------------------------------
    # Determine track_format and validate GPS availability
    # ------------------------------------------------------------------
    track_format: str

    if track_bytes is not None and track_ext in _TRACK_EXTS:
        track_format = "gpx" if track_ext == ".gpx" else "csv"
    elif not has_video and image_data:
        # No explicit track file — check EXIF in the uploaded images
        # Write images to a temp location to allow Pillow to open them
        import tempfile, shutil
        tmp_dir = Path(tempfile.mkdtemp())
        try:
            img_paths: list[Path] = []
            for fname, fdata in image_data:
                p = tmp_dir / Path(fname).name
                p.write_bytes(fdata)
                img_paths.append(p)

            exif_track = extract_exif_track(img_paths)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        if not exif_track:
            raise HTTPException(400, detail="No usable GPS data found")
        track_format = "exif"
    else:
        # Video-only upload with no track file
        raise HTTPException(400, detail="No usable GPS data found")

    # ------------------------------------------------------------------
    # Create the DashcamSession row (without stored_path yet — need the id)
    # ------------------------------------------------------------------
    session = m.DashcamSession(
        uploaded_by=u.id,
        origin="officer",
        status="queued",
        is_demo=is_demo,
        track_format=track_format,
        video_filename=Path(video.filename).name if has_video else None,
    )
    db.add(session)
    db.flush()   # get session.id before creating the directory

    # ------------------------------------------------------------------
    # Create storage directory and save files
    # ------------------------------------------------------------------
    session_dir = Path(UPLOAD_DIR) / "dashcam" / str(session.id)
    session_dir.mkdir(parents=True, exist_ok=True)

    if has_video and video_bytes is not None:
        video_dest = session_dir / f"video{video_ext}"
        video_dest.write_bytes(video_bytes)
        # Store just the filename component (the pipeline rebuilds the full path)
        session.video_filename = video_dest.name

    if image_data:
        for idx, (fname, fdata) in enumerate(image_data):
            ext = Path(fname).suffix.lower() or ".jpg"
            img_dest = session_dir / f"img_{idx:04d}{ext}"
            img_dest.write_bytes(fdata)

    if track_bytes is not None and track_format in ("gpx", "csv"):
        track_dest = session_dir / f"track.{track_format}"
        track_dest.write_bytes(track_bytes)

    session.stored_path = str(session_dir)
    db.commit()

    # ------------------------------------------------------------------
    # Trigger pipeline asynchronously
    # ------------------------------------------------------------------
    background_tasks.add_task(_run_pipeline_bg, session.id)

    return {"session_id": session.id, "status": "queued"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_VALID_STATUSES = {"unverified", "confirmed", "rejected"}


def _detection_dict(det: m.DashcamDetection, origin: Optional[str] = None) -> dict:
    """Serialize a DashcamDetection row to a plain dict for API responses."""
    crop_url = (
        f"/api/gov/dashcam/crops/{det.id}" if det.frame_crop_path else None
    )
    return {
        "id": det.id,
        "source_id": det.source_id,
        "frame_timestamp": det.frame_timestamp.isoformat() if det.frame_timestamp else None,
        "lat": det.lat,
        "lon": det.lon,
        "damage_class": det.damage_class,
        "confidence": det.confidence,
        "bbox": det.bbox,
        "frame_crop_path": det.frame_crop_path,
        "crop_url": crop_url,
        "model_version": det.model_version,
        "is_demo": det.is_demo,
        "status": det.status,
        "reviewed_by": det.reviewed_by,
        "reviewed_at": det.reviewed_at.isoformat() if det.reviewed_at else None,
        "matched_report_id": det.matched_report_id,
        "origin": origin,
    }


# ---------------------------------------------------------------------------
# GET /detections
# ---------------------------------------------------------------------------

@router.get("/detections")
def list_detections(
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    min_confidence: Optional[float] = None,
    matched: Optional[bool] = None,
    page: int = 1,
    page_size: int = 100,
    u=Depends(officer),
    db: Session = Depends(get_db),
):
    """Return a paginated, filtered list of dashcam detections.

    All query parameters are optional and combine with AND logic.
    Results are sorted by frame_timestamp descending.
    """
    if page < 1:
        raise HTTPException(400, detail="page must be >= 1")
    if not (1 <= page_size <= 100):
        raise HTTPException(400, detail="page_size must be between 1 and 100")

    q = db.query(m.DashcamDetection)

    if status is not None:
        if status not in _VALID_STATUSES:
            raise HTTPException(
                400,
                detail=f"status must be one of: {', '.join(sorted(_VALID_STATUSES))}",
            )
        q = q.filter(m.DashcamDetection.status == status)

    if date_from is not None:
        try:
            dt_from = datetime.fromisoformat(date_from)
        except ValueError:
            raise HTTPException(400, detail="date_from must be a valid ISO 8601 date/datetime")
        q = q.filter(m.DashcamDetection.frame_timestamp >= dt_from)

    if date_to is not None:
        try:
            dt_to = datetime.fromisoformat(date_to)
        except ValueError:
            raise HTTPException(400, detail="date_to must be a valid ISO 8601 date/datetime")
        q = q.filter(m.DashcamDetection.frame_timestamp <= dt_to)

    if min_confidence is not None:
        q = q.filter(m.DashcamDetection.confidence >= min_confidence)

    if matched is True:
        q = q.filter(m.DashcamDetection.matched_report_id.isnot(None))
    elif matched is False:
        q = q.filter(m.DashcamDetection.matched_report_id.is_(None))

    total = q.count()
    items = (
        q.order_by(m.DashcamDetection.frame_timestamp.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    origins = {sid: o for sid, o in db.query(m.DashcamSession.id, m.DashcamSession.origin).filter(
        m.DashcamSession.id.in_({d.source_id for d in items}) if items else False)}
    return {
        "items": [_detection_dict(d, origins.get(d.source_id)) for d in items],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


# ---------------------------------------------------------------------------
# PATCH /detections/{id}/review
# ---------------------------------------------------------------------------

class _ReviewBody(BaseModel):
    action: str  # "confirm" | "reject"


@router.patch("/detections/{detection_id}/review")
def review_detection(
    detection_id: int,
    body: _ReviewBody,
    u=Depends(officer),
    db: Session = Depends(get_db),
):
    """Confirm or reject a dashcam detection.

    HTTP 404  — detection not found.
    HTTP 409  — detection already confirmed or rejected.
    HTTP 400  — action value is not 'confirm' or 'reject'.
    """
    det = db.get(m.DashcamDetection, detection_id)
    if det is None:
        raise HTTPException(404, detail="Detection not found")

    if det.status in ("confirmed", "rejected"):
        raise HTTPException(409, detail="Detection already reviewed")

    if body.action == "confirm":
        det.status = "confirmed"
    elif body.action == "reject":
        det.status = "rejected"
    else:
        raise HTTPException(400, detail="action must be 'confirm' or 'reject'")

    det.reviewed_by = u.id
    det.reviewed_at = datetime.utcnow()
    db.commit()
    db.refresh(det)
    return _detection_dict(det)


# ---------------------------------------------------------------------------
# GET /stats
# ---------------------------------------------------------------------------

@router.get("/stats")
def get_stats(
    u=Depends(officer),
    db: Session = Depends(get_db),
):
    """Return aggregated statistics for all dashcam detections.

    Returns:
        by_status: counts for unverified, confirmed, rejected
        by_class:  counts for D00, D10, D20, D40
        confirmation_rate: confirmed / (confirmed + rejected), or null
    """
    # --- counts by status
    status_rows = (
        db.query(m.DashcamDetection.status, func.count(m.DashcamDetection.id))
        .group_by(m.DashcamDetection.status)
        .all()
    )
    by_status: dict = {"unverified": 0, "confirmed": 0, "rejected": 0}
    for status_val, cnt in status_rows:
        if status_val in by_status:
            by_status[status_val] = cnt

    # --- counts by damage class
    class_rows = (
        db.query(m.DashcamDetection.damage_class, func.count(m.DashcamDetection.id))
        .group_by(m.DashcamDetection.damage_class)
        .all()
    )
    by_class: dict = {"D00": 0, "D10": 0, "D20": 0, "D40": 0}
    for cls_val, cnt in class_rows:
        if cls_val in by_class:
            by_class[cls_val] = cnt

    # --- confirmation rate
    confirmed = by_status["confirmed"]
    rejected = by_status["rejected"]
    reviewed = confirmed + rejected
    confirmation_rate: Optional[float] = (confirmed / reviewed) if reviewed > 0 else None

    return {
        "model_loaded": dashcam_detector._model is not None,
        "total": sum(by_status.values()),
        "demo": db.query(func.count(m.DashcamDetection.id)).filter(m.DashcamDetection.is_demo.is_(True)).scalar(),
        "by_status": by_status,
        "by_class": by_class,
        "confirmation_rate": confirmation_rate,
    }


@router.get("/crops/{detection_id}")
def crop(detection_id: int, u=Depends(officer), db: Session = Depends(get_db)):
    """The cropped frame for one detection (staff only; never public)."""
    det = db.get(m.DashcamDetection, detection_id)
    if det is None or not det.frame_crop_path:
        raise HTTPException(404, detail="No image for this detection")
    backend = Path(__file__).resolve().parents[2]
    path = Path(det.frame_crop_path)
    path = (path if path.is_absolute() else backend / path).resolve()
    root = Path(UPLOAD_DIR).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, detail="No image for this detection")
    return FileResponse(path, media_type="image/jpeg")


@router.get("/sessions")
def list_sessions(u=Depends(officer), db: Session = Depends(get_db)):
    """The ten most recent uploads and what happened to them."""
    rows = db.query(m.DashcamSession).order_by(m.DashcamSession.id.desc()).limit(10)
    return [{"id": s.id, "created_at": s.created_at, "status": s.status, "frames": s.frame_count,
             "detections": s.detection_count, "message": s.error_message, "file": s.video_filename, "demo": s.is_demo, "origin": s.origin} for s in rows]
