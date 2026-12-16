"""Assign every road segment to its ward under every loaded ward map.

A road segment is at most ~400 m long. Its ward under a map is the polygon that contains its midpoint ("midpoint"). A
midpoint that lies in no polygon (a gap or a boundary sliver in the published map) is decided by sampling the segment every
~20 m and taking the polygon that holds most samples, but only when at least half of the samples fall inside one polygon
("sampled"). Anything else stays unassigned: a segment is never forced into a ward.

Ward numbers are only comparable inside one map, which is why the result is stored per regime (table segment_wards).
"""
import json, math
from collections import Counter
import numpy as np
import shapely
from shapely.geometry import shape, Point
from shapely.strtree import STRtree
from . import models as m


def _sample_points(geojson: str, step_m=20.0):
    g = json.loads(geojson)
    lines = [g["coordinates"]] if g["type"] == "LineString" else g.get("coordinates", [])
    pts = []
    for coords in lines:
        for (x1, y1), (x2, y2) in zip(coords, coords[1:]):
            n = max(1, math.ceil(math.hypot((x2 - x1) * 111320 * math.cos(math.radians(y1)), (y2 - y1) * 111320) / step_m))
            pts += [(x1 + (x2 - x1) * i / n, y1 + (y2 - y1) * i / n) for i in range(n + 1)]
    return pts


def assign_segment_wards(db, regimes=None, only_missing=True, batch=20000, update_primary=True, progress=None):
    """Fill segment_wards. Returns {regime: {"midpoint": n, "sampled": n, "none": n}}.
    only_missing: skip segments that already have a row for that regime (re-running is safe and cheap).
    update_primary: also fill RoadSegment.ward_* where the segment had no ward at import (using the primary map)."""
    from . import spatial
    have = [r for (r,) in db.query(m.Ward.regime).distinct()]
    regimes = [r for r in (regimes or have) if r in have]
    result = {}
    primary = spatial.primary_regime(db)
    for regime in regimes:
        wards = db.query(m.Ward).filter(m.Ward.regime == regime, m.Ward.geojson.isnot(None)).all()
        if not wards:
            continue
        geoms = [shape(json.loads(w.geojson)) for w in wards]
        shapely.prepare(geoms)
        tree = STRtree(geoms)
        counts = Counter()
        done_ids = set()
        if only_missing:
            done_ids = {sid for (sid,) in db.query(m.SegmentWard.segment_id).filter(m.SegmentWard.regime == regime)}
        last = 0
        while True:
            segs = db.query(m.RoadSegment).filter(m.RoadSegment.id > last).order_by(m.RoadSegment.id).limit(batch).all()
            if not segs:
                break
            last = segs[-1].id
            segs = [s for s in segs if s.id not in done_ids]
            if not segs:
                continue
            pts = shapely.points([(s.mid_lon, s.mid_lat) for s in segs])
            qi, ti = tree.query(pts, predicate="intersects")
            first = {}
            for a, b in zip(qi.tolist(), ti.tolist()):
                first.setdefault(a, b)           # a point on a shared boundary belongs to several: take the first, deterministically
            rows = []
            for i, s in enumerate(segs):
                w, method = None, None
                if i in first:
                    w, method = wards[first[i]], "midpoint"
                else:
                    sp = _sample_points(s.geojson)
                    if sp:
                        sq, st = tree.query(shapely.points(sp), predicate="intersects")
                        votes = Counter(st.tolist())
                        if votes:
                            k, n = votes.most_common(1)[0]
                            if n >= max(1, len(sp) / 2):
                                w, method = wards[k], "sampled"
                counts[method or "none"] += 1
                rows.append(m.SegmentWard(segment_id=s.id, regime=regime, ward_id=w.id if w else None,
                                          number=w.number if w else None, name=w.name if w else None, method=method))
                if update_primary and regime == primary and w is not None and s.ward_id is None:
                    s.ward_id, s.ward_regime, s.ward_number, s.ward_name = w.id, w.regime, w.number, w.name
            db.bulk_save_objects(rows)
            db.commit()
            if progress:
                progress(regime, sum(counts.values()))
        result[regime] = {"midpoint": counts["midpoint"], "sampled": counts["sampled"], "none": counts["none"]}
    return result
