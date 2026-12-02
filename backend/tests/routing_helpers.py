"""A small synthetic city for route tests (no real roads, no network).

A 6 x 6 grid of streets about 500 m apart in the north of the Bengaluru bounding box, clear of the demo data.
Row 2 (the 'Ring Main Road') is a primary road: it is the fast way from the west end to the east end.
All other streets are residential (slower). Streets share vertices at every junction, as OpenStreetMap ways do.
"""
import json
from datetime import datetime
from app import models as m
from app.roads import import_roads
from app.db import SessionLocal

LAT0, LON0 = 13.200, 77.700
DLAT, DLON = 0.0045, 0.0046      # ~500 m
N = 6


def pt(i, j):
    """(lat, lon) of the junction in row i, column j."""
    return (LAT0 + i * DLAT, LON0 + j * DLON)


def mid_on_row(i, j_float):
    return (LAT0 + i * DLAT, LON0 + j_float * DLON)


def grid_features(rows=range(N), cols=range(N), primary_row=2):
    feats = []
    for i in rows:
        feats.append({"type": "Feature", "properties": {"name": "Ring Main Road" if i == primary_row else f"East West Street {i}", "road_class": "primary" if i == primary_row else "residential",
                                                        "source_ref": f"grid/row{i}"},
                      "geometry": {"type": "LineString", "coordinates": [[LON0 + j * DLON, LAT0 + i * DLAT] for j in range(N)]}})
    for j in cols:
        feats.append({"type": "Feature", "properties": {"name": f"North South Street {j}", "road_class": "residential", "source_ref": f"grid/col{j}"},
                      "geometry": {"type": "LineString", "coordinates": [[LON0 + j * DLON, LAT0 + i * DLAT] for i in range(N)]}})
    return feats


def load_grid(features=None, source="test-grid"):
    db = SessionLocal()
    try:
        return import_roads(db, features or grid_features(), source, is_demo=True)
    finally:
        db.close()


def clear_grid():
    db = SessionLocal()
    try:
        ids = [r.id for r in db.query(m.Road).filter(m.Road.source.like("test-grid%"))]
        if ids:
            db.query(m.Report).filter(m.Report.road_id.in_(ids)).delete(synchronize_session=False)
            db.query(m.RoadSegment).filter(m.RoadSegment.road_id.in_(ids)).delete(synchronize_session=False)
            db.query(m.Road).filter(m.Road.id.in_(ids)).delete(synchronize_session=False)
        db.query(m.Cluster).filter(m.Cluster.summary.like("TEST-ROUTE%")).delete(synchronize_session=False)
        db.query(m.Report).filter(m.Report.public_ref.like("TR%")).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


def add_cluster(lat, lon, category="pothole", severity="medium", count=4, status="received", days_ago=2):
    from datetime import timedelta
    db = SessionLocal()
    try:
        c = m.Cluster(category=category, lat=lat, lon=lon, report_count=count, first_at=datetime.utcnow() - timedelta(days=days_ago + 1),
                      last_at=datetime.utcnow() - timedelta(days=days_ago), status="auto", public_status=status, severity=severity, summary="TEST-ROUTE cluster")
        db.add(c); db.commit(); return c.id
    finally:
        db.close()


def add_report(lat, lon, category="pothole", status="received", ref="TR1", days_ago=1):
    from datetime import timedelta
    db = SessionLocal()
    try:
        r = m.Report(public_ref=ref, category=category, description="test", lat=lat, lon=lon, status=status, is_duplicate=False,
                     created_at=datetime.utcnow() - timedelta(days=days_ago))
        db.add(r); db.commit(); return r.id
    finally:
        db.close()
