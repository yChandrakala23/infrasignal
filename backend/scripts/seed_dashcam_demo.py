"""Add SYNTHETIC dashcam findings so the review screen and map layers can be shown without footage or a model.

    python -m scripts.seed_dashcam_demo

Every row is is_demo=True (shown as SAMPLE everywhere), has no image, and is placed next to reports already
in the database. Safe to run twice. Never present these as real detections.
"""
import random, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import models as m  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402

MODEL = "sample-data"


def seed(db, n=30):
    if db.query(m.DashcamDetection).filter_by(model_version=MODEL).first():
        return 0
    user = db.query(m.User).order_by(m.User.id).first()
    spots = db.query(m.Cluster.lat, m.Cluster.lon).order_by(m.Cluster.id).all() \
        or db.query(m.Report.lat, m.Report.lon).order_by(m.Report.id).all()
    if not user or not spots:
        return 0
    rnd = random.Random(7)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    session = m.DashcamSession(uploaded_by=user.id, status="done", is_demo=True, track_format="gpx",
                               video_filename="SAMPLE (synthetic, no footage)", frame_count=0, detection_count=n)
    db.add(session)
    db.flush()
    for i in range(n):
        lat, lon = spots[i % len(spots)]
        status = ("confirmed", "unverified", "unverified", "confirmed", "rejected")[i % 5]
        db.add(m.DashcamDetection(
            source_id=session.id, frame_timestamp=now - timedelta(days=rnd.randint(0, 20), minutes=i),
            lat=lat + rnd.uniform(-0.00012, 0.00012), lon=lon + rnd.uniform(-0.00012, 0.00012),
            damage_class=("D00", "D10", "D20", "D40")[rnd.randrange(4)], confidence=round(rnd.uniform(0.52, 0.93), 2),
            bbox=[0.3, 0.5, 0.6, 0.8], model_version=MODEL, is_demo=True, status=status))
    db.commit()
    return n


if __name__ == "__main__":
    init_db()
    session = SessionLocal()
    print(f"sample dashcam findings added: {seed(session)}")
    session.close()
