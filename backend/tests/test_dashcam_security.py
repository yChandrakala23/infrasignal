"""Dashcam: model loading and path resolution, the confidence floor, upload security (officer and public endpoints)."""
import numpy as np
import pytest
from pathlib import Path

FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64
GPX = b'<?xml version="1.0"?><gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg><trkpt lat="12.97" lon="77.59"><time>2026-01-01T10:00:00Z</time></trkpt><trkpt lat="12.971" lon="77.591"><time>2026-01-01T10:00:10Z</time></trkpt></trkseg></trk></gpx>'
MODEL = Path(__file__).resolve().parents[2] / "models" / "yolov8n-rdd2022-pretrained.pt"


@pytest.fixture(autouse=True)
def _reset_limiter():
    from app.ratelimit import dashcam_upload_limiter
    dashcam_upload_limiter.reset()
    yield
    dashcam_upload_limiter.reset()


def _public(client, video=("clip.mp4", FAKE_MP4), track=("t.gpx", GPX)):
    return client.post("/api/public/dashcam/upload", files={"video": (video[0], video[1], "application/octet-stream"),
                                                             "track_file": (track[0], track[1], "application/octet-stream")})


# ---- model location and loading
def test_model_path_resolves_from_backend_and_project_folder():
    from app.dashcam_detector import resolve_model_path
    assert MODEL.exists(), "the project ships the RDD2022 weights in models/"
    for raw in ("models/yolov8n-rdd2022-pretrained.pt", "../models/yolov8n-rdd2022-pretrained.pt", str(MODEL)):
        assert resolve_model_path(raw).resolve() == MODEL.resolve(), raw


def test_real_model_loads_and_runs_on_a_frame(monkeypatch):
    pytest.importorskip("ultralytics"); pytest.importorskip("cv2")
    from app import dashcam_detector as d
    monkeypatch.setenv("DASHCAM_MODEL_PATH", "models/yolov8n-rdd2022-pretrained.pt")
    monkeypatch.setenv("DASHCAM_MODEL_VERSION", "yolov8n-rdd2022-pretrained")
    old = d._model
    try:
        assert d.load_model() is True and d._model is not None
        assert list(d._model.names.values()) == ["longitudinal_crack", "transverse_crack", "alligator_crack", "pothole"]
        assert d.run_inference(np.full((480, 640, 3), 128, dtype=np.uint8)) == []   # a blank grey frame has no road damage
    finally:
        d._model = old


def test_missing_weights_disable_detection_without_crashing(monkeypatch):
    from app import dashcam_detector as d
    monkeypatch.setenv("DASHCAM_MODEL_PATH", "models/does-not-exist.pt")
    old = d._model
    try:
        assert d.load_model() is False and d._model is None
    finally:
        d._model = old


def test_min_confidence_is_the_real_floor(monkeypatch):
    """DASHCAM_MIN_CONFIDENCE is passed to the model (conf=...) and applied again to the results."""
    from app import dashcam_detector as d

    class Box:
        def __init__(self, c): self.cls = [3]; self.conf = [c]; self.xyxyn = np.array([[0.1, 0.1, 0.5, 0.5]])

    class Res:
        boxes = [Box(0.9), Box(0.4), Box(0.2)]
        orig_shape = (100, 100)

    seen = {}

    class FakeModel:
        def predict(self, frame, **kw):
            seen.update(kw); return [Res()]

    monkeypatch.setattr(d, "_model", FakeModel())
    monkeypatch.setenv("DASHCAM_MIN_CONFIDENCE", "0.5")
    out = d.run_inference(np.zeros((100, 100, 3), dtype=np.uint8))
    assert seen["conf"] == 0.5 and [round(x.confidence, 2) for x in out] == [0.9]
    monkeypatch.setenv("DASHCAM_MIN_CONFIDENCE", "0.1")
    out = d.run_inference(np.zeros((100, 100, 3), dtype=np.uint8))
    assert seen["conf"] == 0.1 and len(out) == 3          # lowering it really lowers the floor
    monkeypatch.delenv("DASHCAM_MIN_CONFIDENCE")
    d.run_inference(np.zeros((100, 100, 3), dtype=np.uint8))
    assert seen["conf"] == 0.35


# ---- public upload
def test_public_upload_503_without_model(client, monkeypatch):
    from app import dashcam_detector as d
    monkeypatch.setattr(d, "_model", None)
    assert _public(client).status_code == 503


def test_public_upload_can_be_switched_off(client, monkeypatch):
    monkeypatch.setenv("DASHCAM_PUBLIC_UPLOAD", "0")
    assert _public(client).status_code == 403


def test_public_upload_rejects_wrong_types_and_spoofed_content(client, monkeypatch):
    from app import dashcam_detector as d
    monkeypatch.setattr(d, "_model", object())
    monkeypatch.setenv("DASHCAM_UPLOAD_RATE_PER_MIN", "1000")
    assert _public(client, video=("clip.exe", FAKE_MP4)).status_code == 400
    assert _public(client, track=("t.txt", GPX)).status_code == 400
    assert _public(client, video=("clip.mp4", b"MZ\x90\x00 this is a program, not a video")).status_code == 400   # spoofed extension
    assert _public(client, track=("t.gpx", b"just some text")).status_code == 400


def test_public_upload_size_limit(client, monkeypatch):
    from app import dashcam_detector as d
    monkeypatch.setattr(d, "_model", object())
    monkeypatch.setenv("DASHCAM_MAX_VIDEO_MB", "1")
    r = _public(client, video=("clip.mp4", FAKE_MP4 + b"\x00" * (2 * 1024 * 1024)))
    assert r.status_code == 413, r.text


def test_public_upload_rate_limit(client, monkeypatch):
    from app import dashcam_detector as d
    monkeypatch.setattr(d, "_model", object())
    monkeypatch.setenv("DASHCAM_UPLOAD_RATE_PER_MIN", "2")
    import app.routers.public as pub
    monkeypatch.setattr(pub, "run_pipeline", lambda *a, **k: None, raising=False)
    monkeypatch.setattr("app.dashcam_pipeline.run_pipeline", lambda *a, **k: None)
    monkeypatch.setenv("DASHCAM_MAX_PENDING_CITIZEN", "1000")
    codes = [_public(client).status_code for _ in range(4)]
    assert codes[:2] == [202, 202] and codes[2:] == [429, 429], codes


def test_public_upload_is_stored_as_unverified_citizen_session(client, monkeypatch):
    from app import dashcam_detector as d, models as m
    from app.db import SessionLocal
    monkeypatch.setattr(d, "_model", object())
    monkeypatch.setattr("app.dashcam_pipeline.run_pipeline", lambda *a, **k: None)
    monkeypatch.setenv("DASHCAM_MAX_PENDING_CITIZEN", "1000")
    r = _public(client, video=("../../evil name.mp4", FAKE_MP4))
    assert r.status_code == 202, r.text
    db = SessionLocal()
    try:
        s = db.get(m.DashcamSession, r.json()["session_id"])
        assert s.origin == "citizen" and s.uploaded_by is None and s.is_demo is False
        assert s.video_filename == "video.mp4" and "evil" not in s.stored_path    # the sender's file name is never used
        assert (Path(s.stored_path) / "video.mp4").exists() and (Path(s.stored_path) / "track.gpx").exists()
    finally:
        db.close()


def test_public_upload_pending_cap(client, monkeypatch):
    from app import dashcam_detector as d
    monkeypatch.setattr(d, "_model", object())
    monkeypatch.setattr("app.dashcam_pipeline.run_pipeline", lambda *a, **k: None)
    monkeypatch.setenv("DASHCAM_UPLOAD_RATE_PER_MIN", "1000")
    from app.db import SessionLocal
    from app import models as m
    db = SessionLocal()
    try:
        db.query(m.DashcamSession).filter(m.DashcamSession.origin == "citizen").update({"status": "failed"})
        db.commit()
    finally:
        db.close()
    monkeypatch.setenv("DASHCAM_MAX_PENDING_CITIZEN", "2")
    codes = [_public(client).status_code for _ in range(4)]
    assert codes == [202, 202, 429, 429], codes   # the pipeline is stubbed, so sessions stay queued


def test_unverified_citizen_detections_are_not_public(client, officer):
    from app import models as m
    from app.db import SessionLocal
    from datetime import datetime
    db = SessionLocal()
    try:
        s = m.DashcamSession(uploaded_by=None, origin="citizen", status="done", is_demo=False, track_format="gpx")
        db.add(s); db.flush()
        d = m.DashcamDetection(source_id=s.id, frame_timestamp=datetime(2026, 1, 1), lat=12.9, lon=77.5, damage_class="D40",
                               confidence=0.8, bbox=[0.1, 0.1, 0.2, 0.2], model_version="t", status="unverified")
        db.add(d); db.commit(); did = d.id
    finally:
        db.close()
    pub = client.get("/api/public/dashcam").json()["detections"]
    assert not any(abs(x["lat"] - 12.9) < 1e-6 for x in pub)
    r = client.get("/api/gov/dashcam/detections", headers=officer)
    mine = [x for x in r.json()["items"] if x["id"] == did][0]
    assert mine["origin"] == "citizen"
    assert client.patch(f"/api/gov/dashcam/detections/{did}/review", headers=officer, json={"action": "confirm"}).status_code == 200
    assert any(abs(x["lat"] - 12.9) < 1e-6 for x in client.get("/api/public/dashcam").json()["detections"])


# ---- officer upload hardening
def test_officer_upload_rejects_spoofed_video_and_oversize(client, officer, monkeypatch):
    from app import dashcam_detector as d
    monkeypatch.setattr(d, "_model", object())
    r = client.post("/api/gov/dashcam/sessions", headers=officer, data={"is_demo": "true"},
                    files={"video": ("a.mp4", b"MZ not a video", "video/mp4"), "track_file": ("t.gpx", GPX, "x")})
    assert r.status_code == 400
    monkeypatch.setenv("DASHCAM_MAX_VIDEO_MB", "1")
    r = client.post("/api/gov/dashcam/sessions", headers=officer, data={"is_demo": "true"},
                    files={"video": ("a.mp4", FAKE_MP4 + b"\0" * (2 << 20), "video/mp4"), "track_file": ("t.gpx", GPX, "x")})
    assert r.status_code == 413
    r = client.post("/api/gov/dashcam/sessions", headers=officer, data={"is_demo": "true"},
                    files=[("images", ("a.jpg", b"not a jpeg", "image/jpeg")), ("track_file", ("t.gpx", GPX, "x"))])
    assert r.status_code == 400
