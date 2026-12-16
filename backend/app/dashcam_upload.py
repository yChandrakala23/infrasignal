"""Safe handling of dashcam uploads (officer endpoint and public citizen endpoint).

Limits are read from the environment on every call so they can be changed in .env:
  DASHCAM_MAX_VIDEO_MB   (default 300)    DASHCAM_MAX_TRACK_MB (default 5)
  DASHCAM_MAX_IMAGE_MB   (default 15)     DASHCAM_MAX_IMAGES   (default 60)
Files are read in chunks and refused as soon as they exceed the limit, so a large upload never fills memory. File type is
checked by content (magic bytes), not just by the name the sender gives it. Stored names never use the sender's file name.
"""
import os
from pathlib import Path
from fastapi import HTTPException, UploadFile

VIDEO_EXTS = {".mp4", ".avi", ".mov"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
TRACK_EXTS = {".gpx", ".csv"}
CHUNK = 1024 * 1024


def _mb(name: str, default: int) -> int:
    try:
        return max(1, int(float(os.getenv(name, default)))) * 1024 * 1024
    except ValueError:
        return default * 1024 * 1024


def limits() -> dict:
    return {"video": _mb("DASHCAM_MAX_VIDEO_MB", 300), "track": _mb("DASHCAM_MAX_TRACK_MB", 5),
            "image": _mb("DASHCAM_MAX_IMAGE_MB", 15), "images": int(os.getenv("DASHCAM_MAX_IMAGES", "60") or 60)}


async def read_limited(f: UploadFile, max_bytes: int, what: str) -> bytes:
    """Read an upload in chunks; HTTP 413 as soon as it is larger than `max_bytes`."""
    buf = bytearray()
    while True:
        chunk = await f.read(CHUNK)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise HTTPException(413, detail=f"The {what} is larger than the {max_bytes // (1024 * 1024)} MB limit")
    return bytes(buf)


def looks_like_video(data: bytes, ext: str) -> bool:
    head = data[:16]
    if ext in (".mp4", ".mov"):
        return head[4:8] == b"ftyp" or data[4:8] in (b"moov", b"mdat", b"free", b"wide", b"skip")
    if ext == ".avi":
        return head[:4] == b"RIFF" and head[8:12] == b"AVI "
    return False


def looks_like_image(data: bytes, ext: str) -> bool:
    if ext in (".jpg", ".jpeg"):
        return data[:3] == b"\xff\xd8\xff"
    if ext == ".png":
        return data[:8] == b"\x89PNG\r\n\x1a\n"
    return False


def looks_like_track(data: bytes, ext: str) -> bool:
    try:
        text = data[:4000].decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    if ext == ".gpx":
        return "<gpx" in text.lower()
    return b"\x00" not in data[:4000] and "," in text


def check_video(data: bytes, ext: str) -> None:
    if ext not in VIDEO_EXTS:
        raise HTTPException(400, detail="Video must be MP4, AVI or MOV")
    if not looks_like_video(data, ext):
        raise HTTPException(400, detail="The video file is not a valid MP4, AVI or MOV file")


def check_track(data: bytes, ext: str) -> None:
    if ext not in TRACK_EXTS:
        raise HTTPException(400, detail="Track file must be GPX or CSV")
    if not looks_like_track(data, ext):
        raise HTTPException(400, detail="The GPS track file is not a valid GPX or CSV file")


def check_image(data: bytes, ext: str) -> None:
    if ext not in IMAGE_EXTS or not looks_like_image(data, ext):
        raise HTTPException(400, detail="Images must be genuine JPEG or PNG files")


def new_session_dir(upload_dir: str, session_id: int) -> Path:
    d = Path(upload_dir) / "dashcam" / str(session_id)
    d.mkdir(parents=True, exist_ok=True)
    return d
