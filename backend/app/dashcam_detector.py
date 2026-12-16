"""Dashcam detection engine.

Provides lazy YOLO model loading, frame extraction from video, and inference.
The module loads cleanly even when `ultralytics` or `cv2` are not installed;
those imports are deferred so the rest of the application starts normally.
"""
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Iterator, Optional

import numpy as np

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level state

_model: Optional["YOLO"] = None  # noqa: F821  (YOLO resolved at runtime)
_model_version: str = "unknown"
DEFAULT_MODEL_PATH = "models/yolov8n-rdd2022-pretrained.pt"

# Maps YOLO class index → damage class label (RDD2022 ordering for India subset)
_CLASS_MAP: dict[int, str] = {
    0: "D00",  # longitudinal crack
    1: "D10",  # transverse crack
    2: "D20",  # alligator crack
    3: "D40",  # pothole
}

# ---------------------------------------------------------------------------
# Data structures


@dataclass
class Detection:
    damage_class: str           # D00 | D10 | D20 | D40
    confidence: float           # 0.0 – 1.0
    bbox_norm: list[float]      # [x1, y1, x2, y2] normalised 0–1
    model_version: str


# ---------------------------------------------------------------------------
# Model loading


def resolve_model_path(raw: str) -> Path:
    """Turn DASHCAM_MODEL_PATH into a real path. An absolute path is used as it is. A relative path is tried against the
    current folder, the backend folder and the project folder (in that order), so `models/x.pt` and `../models/x.pt` both work
    whether the server is started from the project folder or from backend/."""
    p = Path(raw).expanduser()
    if p.is_absolute():
        return p
    here = Path(__file__).resolve()
    for base in (Path.cwd(), here.parents[1], here.parents[2]):
        cand = (base / p).resolve()
        if cand.exists():
            return cand
    return (here.parents[2] / p).resolve()


def load_model() -> bool:
    """Load YOLO weights from DASHCAM_MODEL_PATH.

    Returns True on success, False if the model could not be loaded (the app
    can still start; detection endpoints will return HTTP 503).
    """
    global _model, _model_version

    path_str = os.environ.get("DASHCAM_MODEL_PATH", "").strip() or DEFAULT_MODEL_PATH   # the weights shipped with the project
    _model_version = os.environ.get("DASHCAM_MODEL_VERSION") or os.path.splitext(os.path.basename(path_str))[0] or "unknown"

    if not path_str:
        logger.warning("dashcam: DASHCAM_MODEL_PATH is not set; detection disabled")
        _model = None
        return False

    model_path = resolve_model_path(path_str)
    if not model_path.exists():
        logger.warning(
            "dashcam: model weights not found at %s (from DASHCAM_MODEL_PATH=%s); detection disabled", model_path, path_str
        )
        _model = None
        return False
    path_str = str(model_path)

    try:
        from ultralytics import YOLO  # deferred — heavy optional dependency

        _model = YOLO(str(model_path))
        logger.info("dashcam: loaded model weights from %s (version=%s)", path_str, _model_version)
        return True

    except ImportError:
        logger.warning(
            "dashcam: ultralytics is not installed; detection disabled"
        )
        _model = None
        return False

    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "dashcam: failed to load model from %s: %s; detection disabled",
            path_str,
            exc,
        )
        _model = None
        return False


# ---------------------------------------------------------------------------
# Frame extraction

# Pattern for ISO-ish timestamp embedded in a filename, e.g. "20240115_143022"
_TS_RE = re.compile(r"(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})")


def _start_time_from_filename(video_path: Path) -> datetime:
    """Try to parse a UTC start time from a filename; fall back to now()."""
    m = _TS_RE.search(video_path.stem)
    if m:
        year, month, day, hour, minute, second = (int(g) for g in m.groups())
        try:
            return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def extract_frames(
    video_path: Path, fps: float = 1.0, start: Optional[datetime] = None
) -> Iterator[tuple[datetime, np.ndarray]]:
    """Yield ``(frame_timestamp, frame_array)`` sampled at *fps* frames per second.

    Parameters
    ----------
    video_path:
        Path to the video file.
    fps:
        Target sampling rate in frames per second (default 1.0).

    Raises
    ------
    ValueError
        If the video file cannot be opened.
    """
    import cv2  # deferred — optional heavy dependency

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError(f"Cannot open video: {video_path}")

    # A time in the file name wins; otherwise the video is taken to start with the GPS track.
    video_start = _start_time_from_filename(video_path) if _TS_RE.search(video_path.stem) or start is None else start

    try:
        native_fps = cap.get(cv2.CAP_PROP_FPS)
        if not native_fps or native_fps <= 0:
            native_fps = 1.0

        frame_interval = max(1, int(round(native_fps / fps)))

        raw_index = 0      # index of every frame read from the file
        output_index = 0   # index among yielded frames

        while True:
            ret, frame = cap.read()
            if not ret:
                break

            if raw_index % frame_interval == 0:
                frame_ts = video_start + timedelta(seconds=output_index / fps)
                yield frame_ts, frame
                output_index += 1

            raw_index += 1

    finally:
        cap.release()


# ---------------------------------------------------------------------------
# Inference


def run_inference(frame: np.ndarray) -> list[Detection]:
    """Run YOLOv8n inference on a single BGR frame.

    Returns an empty list immediately when the model is not loaded.
    Maps YOLO class indices to damage class labels via ``_CLASS_MAP`` and
    filters detections whose confidence falls below ``DASHCAM_MIN_CONFIDENCE``
    (default 0.35: on the 25 labelled RDD images available, precision 0.73 / recall 0.25 against 0.86 / 0.19 at 0.5 and 0.62 / 0.25 at 0.25).
    """
    if _model is None:
        return []

    try:
        min_conf = float(os.environ.get("DASHCAM_MIN_CONFIDENCE", "0.35"))
    except ValueError:
        logger.warning(
            "dashcam: DASHCAM_MIN_CONFIDENCE is not a valid float; using default 0.35"
        )
        min_conf = 0.35

    results = _model.predict(frame, verbose=False, conf=min_conf)   # conf= makes DASHCAM_MIN_CONFIDENCE the real floor (YOLO's own default would be 0.25)

    detections: list[Detection] = []
    for result in results:
        boxes = result.boxes
        if boxes is None:
            continue
        for box in boxes:
            cls_idx = int(box.cls[0])
            damage_class = _CLASS_MAP.get(cls_idx)
            if damage_class is None:
                continue  # unknown class index — skip

            conf = float(box.conf[0])
            if conf < min_conf:
                continue

            # xyxyn: normalized [x1, y1, x2, y2] tensor, shape (1, 4)
            coords = box.xyxyn[0].tolist()

            detections.append(
                Detection(
                    damage_class=damage_class,
                    confidence=conf,
                    bbox_norm=coords,
                    model_version=_model_version,
                )
            )

    return detections


# ---------------------------------------------------------------------------
# Crop saving


def save_crop(
    frame: np.ndarray,
    bbox_norm: list[float],
    dest_dir: Path,
    name: str,
) -> str:
    """Crop the bounding-box region from *frame* and save it as a JPEG.

    Parameters
    ----------
    frame:
        BGR image array with shape ``(H, W, 3)``.
    bbox_norm:
        Normalised bounding box ``[x1, y1, x2, y2]`` in the range ``[0, 1]``.
    dest_dir:
        Directory to write the JPEG into; created if it does not exist.
    name:
        Filename stem (without extension); ``.jpg`` is appended automatically.

    Returns
    -------
    str
        Path string of the saved JPEG file.
    """
    import cv2  # deferred — optional heavy dependency

    dest_dir.mkdir(parents=True, exist_ok=True)

    h, w = frame.shape[:2]
    x1_n, y1_n, x2_n, y2_n = bbox_norm

    # Convert normalised → pixel coordinates
    x1 = int(x1_n * w)
    y1 = int(y1_n * h)
    x2 = int(x2_n * w)
    y2 = int(y2_n * h)

    # Apply padding, clamped to frame bounds
    pad = 20
    x1 = max(0, x1 - pad)
    y1 = max(0, y1 - pad)
    x2 = min(w, x2 + pad)
    y2 = min(h, y2 + pad)

    crop = frame[y1:y2, x1:x2]

    save_path = dest_dir / f"{name}.jpg"
    cv2.imwrite(str(save_path), crop)

    # Return relative to backend/ root when possible
    try:
        backend_root = Path(__file__).resolve().parent.parent
        return str(save_path.resolve().relative_to(backend_root))
    except ValueError:
        return str(save_path)
