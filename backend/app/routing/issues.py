"""Reported road issues, their severity, and how much they are assumed to slow a vehicle.

SEVERITY
  A reported cluster keeps the severity the clustering step already gave it (low / medium / high, from how many people
  reported it). A single unclustered report is "low". A road blockage is raised one level, because it stops traffic
  rather than slowing it. This is the platform's existing severity, not a measurement of the damage.

DELAY (the numbers in DELAY_S)
  These are ASSUMPTIONS written by the developers to make the comparison readable. They are not measured, and no
  traffic data was used. Change them with the environment variable ROUTE_DELAY_JSON if you have better numbers.
  Example: a high-severity pothole cluster costs a vehicle an assumed 45 s of slowing and swerving.
"""
import json, os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from sqlalchemy.orm import Session
from .. import models as m
from ..deps import CATEGORIES
from . import geo

SEV_ORDER = ["low", "medium", "high"]
SEV_POINTS = {"low": 1, "medium": 3, "high": 8}          # used to rank how much issue a route passes through
INACTIVE_REPORT = {"closed", "rejected", "repair_reported"}
INACTIVE_CLUSTER_PUBLIC = {"closed", "repair_reported"}

# assumed seconds lost per issue, by category and severity
DELAY_S = {
    "pothole":               {"low": 10, "medium": 25, "high": 45},
    "damaged_road":          {"low": 15, "medium": 30, "high": 60},
    "cracks":                {"low": 5, "medium": 15, "high": 30},
    "waterlogging":          {"low": 60, "medium": 180, "high": 420},
    "road_blockage":         {"low": 120, "medium": 300, "high": 900},
    "construction_roadwork": {"low": 45, "medium": 120, "high": 300},
    "incomplete_work":       {"low": 45, "medium": 120, "high": 300},
    "recurring":             {"low": 10, "medium": 25, "high": 45},
    "footpath":              {"low": 0, "medium": 5, "high": 10},
    "service_lane":          {"low": 10, "medium": 20, "high": 40},
    "other":                 {"low": 10, "medium": 20, "high": 40},
}


def delay_table():
    t = {k: dict(v) for k, v in DELAY_S.items()}
    raw = os.getenv("ROUTE_DELAY_JSON")
    if raw:
        for k, v in json.loads(raw).items():
            t.setdefault(k, {}).update(v)
    return t


@dataclass
class Issue:
    key: str                 # "cluster:12" / "report:40"
    kind: str                # cluster | report
    category: str
    severity: str
    count: int
    lat: float
    lon: float
    status: str
    last_seen: datetime | None
    road: str | None = None
    ref: str | None = None
    sample: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def label(self):
        return CATEGORIES.get(self.category, self.category.replace("_", " ").capitalize())

    @property
    def points(self):
        return SEV_POINTS[self.severity]

    def delay_s(self, table=None):
        t = (table or delay_table()).get(self.category) or (table or delay_table())["other"]
        return t.get(self.severity, 0)


def _bump(sev):
    return SEV_ORDER[min(SEV_ORDER.index(sev) + 1, 2)]


def severity_of(category, cluster_severity=None):
    sev = cluster_severity if cluster_severity in SEV_ORDER else "low"
    return _bump(sev) if category == "road_blockage" else sev


def max_age_days():
    return int(os.getenv("ROUTE_ISSUE_MAX_AGE_DAYS", 180))


def load_active(db: Session, lat_min, lat_max, lon_min, lon_max, now=None):
    """Open clusters and unclustered reports inside the box, newest activity within ROUTE_ISSUE_MAX_AGE_DAYS."""
    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=max_age_days())
    roads = {}
    def road_name(rid):
        if rid is None: return None
        if rid not in roads:
            r = db.get(m.Road, rid); roads[rid] = (r.name or "Unnamed road") if r else None
        return roads[rid]
    out = []
    cl = db.query(m.Cluster).filter(m.Cluster.status.notin_(["rejected", "dissolved"]), m.Cluster.lat.between(lat_min, lat_max),
                                    m.Cluster.lon.between(lon_min, lon_max), m.Cluster.last_at >= cutoff).all()
    rejected = {c.id for c in db.query(m.Cluster).filter_by(status="rejected")}
    for c in cl:
        if (c.public_status or "received") in INACTIVE_CLUSTER_PUBLIC:
            continue
        sample = bool(db.query(m.Report.id).filter(m.Report.cluster_id == c.id, m.Report.is_demo.is_(True)).first())
        out.append(Issue(f"cluster:{c.id}", "cluster", c.category or "other", severity_of(c.category, c.severity), c.report_count or 1, c.lat, c.lon,
                         c.public_status or "received", c.last_at, road_name(c.road_id), None, sample))
    singles = db.query(m.Report).filter(m.Report.is_duplicate.is_(False), m.Report.lat.between(lat_min, lat_max), m.Report.lon.between(lon_min, lon_max),
                                        m.Report.created_at >= cutoff, m.Report.status.notin_(list(INACTIVE_REPORT))).all()
    for r in singles:
        if r.cluster_id is not None and r.cluster_id not in rejected:
            continue
        out.append(Issue(f"report:{r.id}", "report", r.category or "other", severity_of(r.category, "low"), 1, r.lat, r.lon, r.status, r.created_at,
                         road_name(r.road_id), r.public_ref, bool(r.is_demo)))
    return out


def along_route(route_coords, issues, match_m):
    """Issues within match_m of the route line, nearest-first along the route.
    Returns [(Issue, offset_m, along_m)]."""
    if not issues:
        return []
    pos = geo.point_to_route(route_coords, [(i.lat, i.lon) for i in issues])
    hits = [(i, d, a) for i, (d, a) in zip(issues, pos) if d <= match_m]
    return sorted(hits, key=lambda h: h[2])


def exposure(hits):
    return sum(i.points for i, _, _ in hits)


def delay_total_s(hits, table=None):
    t = table or delay_table()
    return sum(i.delay_s(t) for i, _, _ in hits)
