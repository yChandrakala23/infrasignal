import json
import math

from app.db import SessionLocal
from app.models import RoadSegment
from app.spatial import ward_for_point

REGIME = "243"
SAMPLE_DISTANCE_M = 25

def distance_m(a, b):
    lat1, lon1 = a[1], a[0]
    lat2, lon2 = b[1], b[0]
    avg_lat = math.radians((lat1 + lat2) / 2)
    dx = (lon2 - lon1) * 111320 * math.cos(avg_lat)
    dy = (lat2 - lat1) * 111320
    return math.hypot(dx, dy)

def sample_line(coords):
    points = [coords[0]]

    for start, end in zip(coords, coords[1:]):
        length = distance_m(start, end)
        steps = max(1, math.ceil(length / SAMPLE_DISTANCE_M))

        for i in range(1, steps + 1):
            t = i / steps
            lon = start[0] + (end[0] - start[0]) * t
            lat = start[1] + (end[1] - start[1]) * t
            points.append((lon, lat))

    return points

db = SessionLocal()

try:
    rows = db.query(RoadSegment).filter(
        RoadSegment.ward_id.is_(None)
    ).all()

    assigned = 0
    ambiguous = 0
    outside = 0

    print("Checking", len(rows), "unassigned segments...")

    for index, segment in enumerate(rows, 1):
        geometry = json.loads(segment.geojson)

        if geometry["type"] == "LineString":
            coordinates = geometry["coordinates"]
        elif geometry["type"] == "MultiLineString":
            coordinates = [
                point
                for line in geometry["coordinates"]
                for point in line
            ]
        else:
            ambiguous += 1
            continue

        points = sample_line(coordinates)
        matched_ward = None
        valid = True

        for lon, lat in points:
            ward = ward_for_point(
                db, lat, lon, regime=REGIME
            )

            if ward is None:
                valid = False
                outside += 1
                break

            if matched_ward is None:
                matched_ward = ward
            elif ward.id != matched_ward.id:
                valid = False
                ambiguous += 1
                break

        if valid and matched_ward:
            segment.ward_id = matched_ward.id
            segment.ward_regime = REGIME
            segment.ward_number = getattr(
                matched_ward, "number", None
            )
            segment.ward_name = matched_ward.name
            assigned += 1

        if index % 1000 == 0:
            print("Checked:", index, "| Assigned:", assigned)

    db.commit()

    remaining = db.query(RoadSegment).filter(
        RoadSegment.ward_id.is_(None)
    ).count()

    print("\nREPAIR COMPLETE")
    print("Newly assigned:", assigned)
    print("Ambiguous:", ambiguous)
    print("Outside ward boundaries:", outside)
    print("Still unassigned:", remaining)

except Exception:
    db.rollback()
    raise

finally:
    db.close()