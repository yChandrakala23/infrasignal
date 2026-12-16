"""Tests for the dashcam API endpoints.

Task 17.1 — authentication and authorisation tests
Task 17.2 — upload validation and model-missing tests
Task 17.3 — review endpoint and status-transition tests
"""
from datetime import datetime

import pytest


# ---------------------------------------------------------------------------
# Minimal synthetic GPX helper
# ---------------------------------------------------------------------------

# A minimal MP4 signature (ftyp box). The upload checks the file content, not only its name.
FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64


def _make_gpx(points=None) -> bytes:
    """Return a valid GPX 1.1 document as bytes.

    points: list of (iso_timestamp, lat, lon).  Defaults to two points.
    """
    if points is None:
        points = [
            ("2024-01-01T10:00:00Z", 12.9716, 77.5946),
            ("2024-01-01T10:00:10Z", 12.9720, 77.5950),
        ]
    trkpts = "\n".join(
        f'      <trkpt lat="{lat}" lon="{lon}">'
        f'<time>{ts}</time></trkpt>'
        for ts, lat, lon in points
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">'
        "  <trk><trkseg>"
        f"{trkpts}"
        "  </trkseg></trk>"
        "</gpx>"
    ).encode()


# ---------------------------------------------------------------------------
# Task 17.1 — Authentication and authorisation
# ---------------------------------------------------------------------------

class TestAuthAndAuthorisation:
    """POST /sessions and PATCH /detections/{id}/review enforce officer role."""

    def test_sessions_no_token_is_401(self, client):
        r = client.post("/api/gov/dashcam/sessions")
        assert r.status_code == 401

    def test_sessions_authority_role_is_403(self, client, authority):
        # authority role is not officer — should be forbidden
        r = client.post(
            "/api/gov/dashcam/sessions",
            headers=authority,
            files={"video": ("v.mp4", b"bytes", "video/mp4")},
        )
        assert r.status_code == 403

    def test_review_no_token_is_401(self, client):
        r = client.patch("/api/gov/dashcam/detections/1/review", json={"action": "confirm"})
        assert r.status_code == 401

    def test_review_authority_role_is_403(self, client, authority):
        r = client.patch(
            "/api/gov/dashcam/detections/1/review",
            headers=authority,
            json={"action": "confirm"},
        )
        assert r.status_code == 403

    def test_list_detections_no_token_is_401(self, client):
        r = client.get("/api/gov/dashcam/detections")
        assert r.status_code == 401

    def test_list_detections_officer_token_is_200(self, client, officer):
        r = client.get("/api/gov/dashcam/detections", headers=officer)
        assert r.status_code == 200

    def test_stats_no_token_is_401(self, client):
        r = client.get("/api/gov/dashcam/stats")
        assert r.status_code == 401

    def test_stats_officer_token_is_200(self, client, officer):
        r = client.get("/api/gov/dashcam/stats", headers=officer)
        assert r.status_code == 200


# ---------------------------------------------------------------------------
# Task 17.2 — Upload validation and model-missing tests
# ---------------------------------------------------------------------------

class TestUploadValidation:
    """POST /api/gov/dashcam/sessions input-validation and degradation behaviour."""

    def test_model_not_loaded_returns_503(self, client, officer, monkeypatch):
        """When the model is not loaded, _model is None → 503. (Forced here so the test also passes on a machine whose
        .env points DASHCAM_MODEL_PATH at the real weights.)"""
        from app import dashcam_detector
        monkeypatch.setattr(dashcam_detector, "_model", None)

        gpx = _make_gpx()
        r = client.post(
            "/api/gov/dashcam/sessions",
            headers=officer,
            files={
                "video": ("test.mp4", FAKE_MP4, "video/mp4"),
                "track_file": ("track.gpx", gpx, "application/gpx+xml"),
            },
            data={"is_demo": "true"},
        )
        assert r.status_code == 503, r.text
        assert r.json()["detail"] == "Detection unavailable: model weights not loaded"

    def test_no_gps_data_returns_400(self, client, officer, monkeypatch):
        """Video uploaded without any track file → 400 no GPS.

        The model guard runs before the GPS guard, so we patch _model to a
        sentinel value to let that check pass and reach the GPS validation.
        """
        from app import dashcam_detector
        monkeypatch.setattr(dashcam_detector, "_model", object())
        r = client.post(
            "/api/gov/dashcam/sessions",
            headers=officer,
            files={
                "video": ("test.mp4", FAKE_MP4, "video/mp4"),
            },
        )
        assert r.status_code == 400, r.text
        assert r.json()["detail"] == "No usable GPS data found"

    def test_no_footage_returns_400(self, client, officer):
        """Request with neither video nor images → 400."""
        r = client.post(
            "/api/gov/dashcam/sessions",
            headers=officer,
            data={"is_demo": "false"},
        )
        assert r.status_code == 400, r.text


# ---------------------------------------------------------------------------
# Task 17.3 — Review endpoint and status-transition tests
# ---------------------------------------------------------------------------

class TestReviewTransitions:
    """PATCH /detections/{id}/review status lifecycle."""

    @pytest.fixture(autouse=True)
    def _seed_detection(self, client, officer):
        """Insert a minimal DashcamDetection row via the DB directly so tests
        are independent of the upload pipeline."""
        from app.db import SessionLocal
        from app import models as m

        db = SessionLocal()
        try:
            # Create a DashcamSession the detection can belong to
            session = m.DashcamSession(
                uploaded_by=1,
                status="done",
                is_demo=False,
                track_format="gpx",
            )
            db.add(session)
            db.flush()

            det = m.DashcamDetection(
                source_id=session.id,
                frame_timestamp=datetime(2024, 1, 1, 10, 0, 0),
                lat=12.97,
                lon=77.59,
                damage_class="D00",
                confidence=0.75,
                bbox=[0.1, 0.1, 0.5, 0.5],
                model_version="test",
                is_demo=False,
                status="unverified",
            )
            db.add(det)
            db.commit()
            db.refresh(det)
            self._det_id = det.id
        finally:
            db.close()

    def test_confirm_sets_status_and_audit_fields(self, client, officer):
        r = client.patch(
            f"/api/gov/dashcam/detections/{self._det_id}/review",
            headers=officer,
            json={"action": "confirm"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "confirmed"
        assert body["reviewed_by"] is not None
        assert body["reviewed_at"] is not None

    def test_reject_sets_status(self, client, officer):
        r = client.patch(
            f"/api/gov/dashcam/detections/{self._det_id}/review",
            headers=officer,
            json={"action": "reject"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "rejected"

    def test_confirm_already_confirmed_returns_409(self, client, officer):
        # First confirm
        client.patch(
            f"/api/gov/dashcam/detections/{self._det_id}/review",
            headers=officer,
            json={"action": "confirm"},
        )
        # Second confirm on the same detection → 409
        r = client.patch(
            f"/api/gov/dashcam/detections/{self._det_id}/review",
            headers=officer,
            json={"action": "confirm"},
        )
        assert r.status_code == 409, r.text


def test_public_map_shows_only_confirmed_findings_without_images(client):
    """The public endpoint needs no login, and never carries images, confidence or reviewer details."""
    r = client.get("/api/public/dashcam")
    assert r.status_code == 200
    from app.db import SessionLocal
    from app import models as m
    db = SessionLocal()
    try:
        confirmed = db.query(m.DashcamDetection).filter_by(status="confirmed").count()
    finally:
        db.close()
    rows = r.json()["detections"]
    assert len(rows) == confirmed
    assert all(set(x) == {"lat", "lon", "damage_class", "date", "sample"} for x in rows)
