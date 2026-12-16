"""Route alternatives with a road-issue comparison.

    plan(db, start, end)  ->  2-3 distinct routes, each with time, distance and the
    citizen-reported road problems along it, plus turn-by-turn instructions.

Where candidate routes come from (``provider``):

* ``osrm``  : an OSRM server.  Default: public demo server (car profile, fair-use only).
              Set OSRM_URL to your own server for anything beyond a demo.
              Set OSRM_WALK_URL / OSRM_BIKE_URL for walk/bike profiles.
              Without those, walk/bike fall back to the local graph so times
              are based on realistic walk/bike speeds rather than car speeds.
* ``local`` : a graph built from the road segments in the database (no internet needed).
              Only as good as the loaded road data.
* ``auto``  : OSRM first, local graph if OSRM cannot be reached.

Travel modes
------------
``mode`` ∈ {"car", "walk", "bike"}.  Affects:
  * which OSRM profile URL is chosen
  * assumed speeds used by the local graph
  * which problem categories are weighted heavily (potholes matter more for bikes/walk)

Issue scoring
-------------
Every route is scored the same way (``issues_along``): clusters and single citizen reports
within ROUTE_BUFFER_M metres of the route line, weighted by category, cluster size *and*
recency (reports older than ISSUE_DECAY_DAYS days count for progressively less).

Turn-by-turn
------------
OSRM steps are requested and converted to plain English instructions.  The local graph
produces approximate "continue / turn" instructions from bearing changes at each node.

Rate limiting
-------------
The in-process rate limiter is replaced by a shared counter stored in a module-level dict
keyed on client hash + a 60-second bucket (integer timestamp // 60).  This is still
single-process only but correctly handles multiple requests within the same minute.
"""

import heapq
import logging
import json
import math
import os
import ssl
import time
import threading
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from functools import lru_cache

import httpx
import numpy as np
from scipy.spatial import cKDTree
from shapely.geometry import LineString, Point, shape
from shapely.prepared import prep
from shapely.strtree import STRtree
from sqlalchemy.orm import Session

from . import models as m
from . import spatial

# ------------------------------------------------------------------ configuration
ROUTE_BUFFER_M = float(os.getenv("ROUTE_BUFFER_M", 30))
ISSUE_PENALTY_S = float(os.getenv("ROUTE_ISSUE_PENALTY_S", 120))
MAX_DETOUR_FACTOR = float(os.getenv("ROUTE_MAX_DETOUR", 1.5))
LOCAL_SNAP_M = float(os.getenv("ROUTE_LOCAL_SNAP_M", 1500))
MAX_OSRM_VIA_CALLS = 6
SAME_ROUTE_OVERLAP = 0.80
ISSUE_DECAY_DAYS = float(os.getenv("ROUTE_ISSUE_DECAY_DAYS", 180))
OSRM_CACHE_MAX = int(os.getenv("ROUTE_OSRM_CACHE_MAX", 300))
OSRM_CACHE_TTL_S = float(os.getenv("ROUTE_OSRM_CACHE_TTL", 600))
HERE_API_KEY = os.getenv("HERE_API_KEY", "").strip()
HERE_TIMEOUT_S = float(os.getenv("HERE_TIMEOUT_S", 6))
GOOGLE_ROUTES_API_KEY = os.getenv("GOOGLE_ROUTES_API_KEY", "").strip()
GOOGLE_TIMEOUT_S = float(os.getenv("GOOGLE_TIMEOUT_S", 8))
TRAFFIC_ESTIMATE = os.getenv("ROUTE_TRAFFIC_ESTIMATE", "0") == "1"  # hour-of-day allowance, not measured

# Geographic bounding box — read from env so the app is not hard-wired to Bengaluru.
# Format: "lat_min,lat_max,lon_min,lon_max"
_raw_bbox = os.getenv("ROUTING_BBOX", "12.73,13.27,77.33,77.85")
try:
    _bbox_parts = [float(x) for x in _raw_bbox.split(",")]
    ROUTING_BBOX = tuple(_bbox_parts)  # (lat_min, lat_max, lon_min, lon_max)
    ROUTING_CITY = os.getenv("ROUTING_CITY", "Bengaluru")
except Exception:
    ROUTING_BBOX = (12.73, 13.27, 77.33, 77.85)
    ROUTING_CITY = "Bengaluru"

MIN_TRIP_M = 150
MAX_TRIP_M = 70_000

# Category weights per travel mode.  Higher = this problem matters more to this user.
_BASE_WEIGHT = {
    "pothole": 3.0,
    "damaged_road": 3.0,
    "waterlogging": 3.0,
    "incomplete_work": 3.0,
    "recurring": 3.0,
    "cracks": 1.5,
    "other": 1.0,
    "footpath": 0.5,
    "service_lane": 0.5,
}
_MODE_MULTIPLIER = {
    # potholes/cracks hurt bikes and pedestrians much more than cars
    "car": {"pothole": 1.0, "cracks": 1.0, "footpath": 0.3, "service_lane": 0.3},
    "bike": {
        "pothole": 2.0,
        "cracks": 2.0,
        "damaged_road": 1.5,
        "waterlogging": 1.5,
        "footpath": 1.5,
    },
    "walk": {
        "pothole": 1.5,
        "cracks": 1.5,
        "footpath": 2.5,
        "service_lane": 2.0,
        "waterlogging": 2.0,
    },
}

SPEED_KMH = {
    "car": {
        "motorway": 50,
        "trunk": 40,
        "primary": 32,
        "secondary": 26,
        "tertiary": 22,
    },
    "bike": {
        "motorway": 20,
        "trunk": 18,
        "primary": 16,
        "secondary": 14,
        "tertiary": 12,
    },
    "walk": {"motorway": 5, "trunk": 5, "primary": 5, "secondary": 5, "tertiary": 5},
}
DEFAULT_SPEED_KMH = {"car": 18, "bike": 12, "walk": 5}

log = logging.getLogger("infrasignal.routing")


# ------------------------------------------------------------------ errors
class RoutingError(Exception):
    pass


class RoutingUnavailable(RoutingError):
    pass


class NoRoute(RoutingError):
    pass


# ------------------------------------------------------------------ geometry helpers
_KY = 110540.0


def _kx(lat0):
    return 111320.0 * math.cos(math.radians(lat0))


def _to_m(coords, lat0, lon0):
    kx = _kx(lat0)
    return [((x - lon0) * kx, (y - lat0) * _KY) for x, y in coords]


def _from_m(x, y, lat0, lon0):
    return lon0 + x / _kx(lat0), lat0 + y / _KY


def _overlap(a_m: LineString, b_m: LineString, tol=50.0):
    return a_m.intersection(b_m.buffer(tol)).length / a_m.length if a_m.length else 1.0


def _bearing(ax, ay, bx, by):
    """Compass bearing in degrees (0 = north, clockwise) in local-metre space."""
    dx, dy = bx - ax, by - ay
    return (math.degrees(math.atan2(dx, dy)) + 360) % 360


def _turn_word(delta):
    """Human-readable turn from a bearing change in degrees."""
    d = ((delta + 180) % 360) - 180  # -180 … +180
    if abs(d) < 20:
        return "continue straight"
    if abs(d) < 60:
        return "bear right" if d > 0 else "bear left"
    if abs(d) < 120:
        return "turn right" if d > 0 else "turn left"
    return "turn sharply right" if d > 0 else "turn sharply left"


def issue_weight(category, count=1, age_days=0, mode="car"):
    """Category weight × cluster size factor × recency decay."""
    base = _BASE_WEIGHT.get(category, 1.0)
    mode_mult = _MODE_MULTIPLIER.get(mode, {}).get(category, 1.0)
    size_mult = min(1.0 + 0.25 * max(count - 1, 0), 3.0)
    decay = math.exp(-0.693 * age_days / max(ISSUE_DECAY_DAYS, 1))  # half-life
    return base * mode_mult * size_mult * decay


# ------------------------------------------------------------------ geocoding
_nominatim_lock = threading.Lock()
_nominatim_last = 0.0


def _nominatim_wait():
    """Nominatim's usage policy allows one request a second."""
    global _nominatim_last
    with _nominatim_lock:
        time.sleep(max(0.0, _nominatim_last + 1.0 - time.monotonic()))
        _nominatim_last = time.monotonic()


def geocode(query: str, lat_hint: float = None, lon_hint: float = None) -> list[dict]:
    """
    Lightweight geocoder using the Nominatim public API.
    Returns up to 5 results as {"name", "lat", "lon", "type"}.
    Falls back to an empty list on any error (never raises).

    Strategy:
    1. Try the query as-is (with bbox bias toward the city).
    2. If fewer than 2 results, retry with common abbreviation expansions
       (RV → R.V., RVCE → R.V. College of Engineering, etc.) and without
       the city bbox so we catch nearby-city results too.
    """
    if not query or len(query.strip()) < 2:
        return []

    # Expand common abbreviations for Bengaluru landmarks
    _EXPAND = {
        r"\brvce\b": "RV College of Engineering",
        r"\brv college\b": "R.V. College of Engineering",
        r"\bbmsce\b": "BMS College of Engineering",
        r"\bbmscoe\b": "BMS College of Engineering",
        r"\bmsrit\b": "M.S. Ramaiah Institute of Technology",
        r"\bpesit\b": "PES Institute of Technology",
        r"\bnimhans\b": "NIMHANS",
        r"\bbbmp\b": "BBMP",
        r"\bkia\b": "Kempegowda International Airport",
        r"\bblr airport\b": "Kempegowda International Airport",
        r"\bkoramangala\b": "Koramangala Bengaluru",
        r"\bhsr\b": "HSR Layout Bengaluru",
        r"\bindiranagar\b": "Indiranagar Bengaluru",
        r"\bwhitefield\b": "Whitefield Bengaluru",
        r"\belecity\b": "Electronic City Bengaluru",
        r"\bec\b": "Electronic City Bengaluru",
        r"\bjp nagar\b": "JP Nagar Bengaluru",
        r"\bbtm\b": "BTM Layout Bengaluru",
    }

    import re as _re

    q_lower = query.strip().lower()
    expanded = query.strip()
    for pattern, replacement in _EXPAND.items():
        if _re.search(pattern, q_lower):
            expanded = replacement
            break

    def _fetch(q, bounded=True):
        params: dict = {
            "q": q,
            "format": "jsonv2",
            "limit": 7,
            "addressdetails": 0,
            "accept-language": "en",
        }
        if lat_hint is not None and lon_hint is not None and bounded:
            bbox = ROUTING_BBOX  # (lat_min, lat_max, lon_min, lon_max)
            params["viewbox"] = f"{bbox[2]},{bbox[1]},{bbox[3]},{bbox[0]}"
            params["bounded"] = 1
        key = tuple(sorted(params.items()))
        cached = _geocode_cache.get(key)
        if cached is not None:
            return cached
        try:
            _nominatim_wait()
            r = httpx.get(
                "https://nominatim.openstreetmap.org/search",
                params=params,
                timeout=5.0,
                verify=_verify(),
                headers={"User-Agent": "InfraSignal-student-project/1.0 (geocoding)"},
            )
            if r.status_code != 200:
                return []
            data = r.json()
        except Exception:
            return []
        _geocode_cache.set(key, data)
        return data

    def _parse(items):
        return [
            {
                "name": item.get("display_name", "")[:120],
                "lat": float(item["lat"]),
                "lon": float(item["lon"]),
                "type": item.get("type", ""),
            }
            for item in items
            if "lat" in item and "lon" in item
        ]

    # First attempt: original query, bbox-bounded
    results = _parse(_fetch(query.strip(), bounded=True))

    # If expanded form differs, try it too and merge
    if expanded.lower() != query.strip().lower():
        extra = _parse(_fetch(expanded, bounded=True))
        seen = {r["name"] for r in results}
        for r in extra:
            if r["name"] not in seen:
                results.append(r)
                seen.add(r["name"])

    # If still few results, retry without bbox (unbounded but add city name)
    if len(results) < 2:
        city_query = query.strip()
        if (
            "bengaluru" not in city_query.lower()
            and "bangalore" not in city_query.lower()
        ):
            city_query = city_query + " Bengaluru"
        unbounded = _parse(_fetch(city_query, bounded=False))
        seen = {r["name"] for r in results}
        for r in unbounded:
            if r["name"] not in seen:
                results.append(r)
                seen.add(r["name"])

    lat_min, lat_max, lon_min, lon_max = ROUTING_BBOX  # a place outside the city cannot be routed to
    return [r for r in results if lat_min <= r["lat"] <= lat_max and lon_min <= r["lon"] <= lon_max][:7]


# ------------------------------------------------------------------ shared rate limiter
_rate_lock = threading.Lock()
_rate_counts: dict[str, int] = {}  # key = client_hash + ":" + (unix_time // 60)


def check_rate(client_hash: str, limit: int) -> bool:
    """Return True if the request is allowed, False if the limit is exceeded."""
    bucket = str(int(time.time()) // 60)
    key = client_hash + ":" + bucket
    with _rate_lock:
        # expire keys from previous minutes
        old = [k for k in _rate_counts if not k.endswith(":" + bucket)]
        for k in old:
            del _rate_counts[k]
        _rate_counts[key] = _rate_counts.get(key, 0) + 1
        return _rate_counts[key] <= limit


# ------------------------------------------------------------------ issues from the database
def load_issues(db: Session, west, south, east, north):
    """Active clusters and single non-duplicate reports inside the box, with age in days."""
    R = m.Report
    now_dt = datetime.now(timezone.utc).replace(tzinfo=None)
    reps = (
        db.query(
            R.id,
            R.lat,
            R.lon,
            R.category,
            R.cluster_id,
            R.is_demo,
            R.road_id,
            R.segment_id,
            R.created_at,
        )
        .filter(
            R.is_duplicate.is_(False),
            R.lat.between(south, north),
            R.lon.between(west, east),
        )
        .all()
    )
    rejected = {
        cid for (cid,) in db.query(m.Cluster.id).filter(m.Cluster.status == "rejected")
    }
    out = []
    for r in reps:
        if r.cluster_id is None or r.cluster_id in rejected:
            age = (now_dt - r.created_at).days if r.created_at else 0
            out.append(
                {
                    "kind": "report",
                    "id": r.id,
                    "lat": r.lat,
                    "lon": r.lon,
                    "category": r.category,
                    "count": 1,
                    "age_days": max(age, 0),
                    "sample": bool(r.is_demo),
                    "road_id": r.road_id,
                    "segment_id": r.segment_id,
                }
            )
    C = m.Cluster
    demo_clusters = {r.cluster_id for r in reps if r.is_demo and r.cluster_id}
    for c in db.query(C).filter(
        C.status.notin_(["rejected", "dissolved"]),
        C.lat.between(south, north),
        C.lon.between(west, east),
    ):
        age = (
            (now_dt - c.last_report_at).days
            if hasattr(c, "last_report_at") and c.last_report_at
            else 0
        )
        out.append(
            {
                "kind": "cluster",
                "id": c.id,
                "lat": c.lat,
                "lon": c.lon,
                "category": c.category,
                "count": c.report_count or 1,
                "age_days": max(age, 0),
                "sample": c.id in demo_clusters,
                "road_id": c.road_id,
                "segment_id": c.segment_id,
            }
        )
    return out


class IssueIndex:
    """Matches a route line against issues using local-metre projection."""

    def __init__(self, issues, lat0, lon0, mode="car"):
        self.issues = issues
        self.lat0 = lat0
        self.lon0 = lon0
        self.mode = mode
        self.pts = [
            Point(*_to_m([(i["lon"], i["lat"])], lat0, lon0)[0]) for i in issues
        ]
        # pre-compute weights with recency decay
        for i, issue in enumerate(issues):
            issue["weight"] = issue_weight(
                issue["category"],
                issue.get("count", 1),
                issue.get("age_days", 0),
                mode,
            )

    def along(self, coords, buffer_m=ROUTE_BUFFER_M):
        if not self.issues or len(coords) < 2:
            return []
        line = LineString(_to_m(coords, self.lat0, self.lon0))
        zone = prep(line.buffer(buffer_m))
        hits = [
            {**it, "distance_m": round(line.distance(p), 1), "along_m": line.project(p)}
            for it, p in zip(self.issues, self.pts)
            if zone.intersects(p)
        ]
        return sorted(hits, key=lambda h: h["along_m"])


# ------------------------------------------------------------------ turn-by-turn (local graph)
def _local_steps(path_edges, xy, start_ll, end_ll, road_names):
    """
    Convert a list of (from_node, edge) pairs into plain-English step instructions.
    Returns a list of {"instruction", "distance_m", "bearing"}.
    """
    if not path_edges:
        return []
    pts_m = [(0.0, 0.0)]  # local metres; first point is start projected to 0,0
    lat0, lon0 = start_ll
    kx = _kx(lat0)
    raw_xy = [(xy[path_edges[0][0]][0], xy[path_edges[0][0]][1])]
    for _, e in path_edges:
        raw_xy.append((xy[e[0]][0], xy[e[0]][1]))
    # convert to local metres
    pts_m = _to_m(raw_xy, lat0, lon0)

    steps = []
    prev_bear = (
        _bearing(pts_m[0][0], pts_m[0][1], pts_m[1][0], pts_m[1][1])
        if len(pts_m) > 1
        else 0
    )
    seg_dist = 0.0
    seg_road = None

    for i in range(len(path_edges)):
        _, e = path_edges[i]
        node_id = e[0]
        road_id = e[3] if len(e) > 3 else None
        road_name = road_names.get(road_id, "") if road_id else ""

        ax, ay = pts_m[i]
        bx, by = pts_m[i + 1] if i + 1 < len(pts_m) else pts_m[i]
        bear = _bearing(ax, ay, bx, by)
        edge_dist = (
            spatial.haversine_m(
                raw_xy[i][1], raw_xy[i][0], raw_xy[i + 1][1], raw_xy[i + 1][0]
            )
            if i + 1 < len(raw_xy)
            else 0
        )

        if seg_road is None:
            seg_road = road_name
            seg_dist = edge_dist
            prev_bear = bear
            continue

        delta = bear - prev_bear
        turn = _turn_word(delta)
        if turn != "continue straight" or road_name != seg_road:
            dist_text = (
                f"{int(seg_dist)} m" if seg_dist < 1000 else f"{seg_dist / 1000:.1f} km"
            )
            on = f" on {seg_road}" if seg_road else ""
            steps.append(
                {
                    "instruction": f"{turn.capitalize()}{on} — {dist_text}",
                    "road": seg_road,
                    "distance_m": round(seg_dist),
                    "bearing": round(prev_bear),
                }
            )
            seg_dist = edge_dist
            seg_road = road_name
            prev_bear = bear
        else:
            seg_dist += edge_dist

    # final step
    dist_text = f"{int(seg_dist)} m" if seg_dist < 1000 else f"{seg_dist / 1000:.1f} km"
    on = f" on {seg_road}" if seg_road else ""
    steps.append(
        {
            "instruction": f"Continue{on} — {dist_text}",
            "road": seg_road,
            "distance_m": round(seg_dist),
            "bearing": round(prev_bear),
        }
    )
    steps.append(
        {
            "instruction": "Arrive at your destination",
            "distance_m": 0,
            "bearing": round(prev_bear),
        }
    )
    return steps


# ------------------------------------------------------------------ turn-by-turn (OSRM steps)
def _osrm_steps(route_data: dict) -> list[dict]:
    """
    Extract plain-English steps from an OSRM route that was requested with steps=true.
    Returns a list of {"instruction", "distance_m", "bearing"}.
    """
    steps = []
    for leg in route_data.get("legs", []):
        for step in leg.get("steps", []):
            maneuver = step.get("maneuver", {})
            m_type = maneuver.get("type", "")
            m_mod = maneuver.get("modifier", "")
            name = step.get("name", "") or step.get("ref", "") or ""
            dist_m = step.get("distance", 0)

            if m_type == "depart":
                direction = m_mod if m_mod else "north"
                instr = f"Head {direction}" + (f" on {name}" if name else "")
            elif m_type == "arrive":
                instr = "Arrive at your destination"
            elif m_type in ("turn", "new name"):
                word = {
                    "left": "Turn left",
                    "right": "Turn right",
                    "sharp left": "Turn sharply left",
                    "sharp right": "Turn sharply right",
                    "slight left": "Bear left",
                    "slight right": "Bear right",
                    "straight": "Continue straight",
                    "uturn": "Make a U-turn",
                }.get(m_mod, f"Turn {m_mod}" if m_mod else "Continue")
                instr = word + (f" onto {name}" if name else "")
            elif m_type == "roundabout":
                exit_n = maneuver.get("exit", "")
                instr = f"At the roundabout, take exit {exit_n}" + (
                    f" onto {name}" if name else ""
                )
            elif m_type == "merge":
                instr = f"Merge" + (f" onto {name}" if name else "")
            elif m_type == "fork":
                instr = ("Keep left" if "left" in m_mod else "Keep right") + (
                    f" onto {name}" if name else ""
                )
            else:
                instr = m_type.replace("_", " ").capitalize() + (
                    f" onto {name}" if name else ""
                )

            dist_text = (
                f" — {int(dist_m)} m"
                if dist_m and dist_m < 1000
                else (f" — {dist_m / 1000:.1f} km" if dist_m else "")
            )
            bear = maneuver.get("bearing_after", 0)
            steps.append(
                {
                    "instruction": instr + dist_text,
                    "road": name,
                    "distance_m": round(dist_m),
                    "bearing": bear,
                    **({"lon": maneuver["location"][0], "lat": maneuver["location"][1]} if maneuver.get("location") else {}),
                }
            )
    return steps


# ------------------------------------------------------------------ LRU cache for OSRM responses
class _LRUCache:
    """Thread-safe LRU cache with TTL."""

    def __init__(self, maxsize=OSRM_CACHE_MAX, ttl=OSRM_CACHE_TTL_S):
        self._store: dict = {}  # key -> (timestamp, value)
        self._order: list = []  # keys in insertion order (approximate LRU)
        self._maxsize = maxsize
        self._ttl = ttl
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            item = self._store.get(key)
            if item is None:
                return None
            ts, val = item
            if time.time() - ts > self._ttl:
                del self._store[key]
                return None
            return val

    def clear(self):
        with self._lock:
            self._store.clear()
            self._order.clear()

    def set(self, key, value):
        with self._lock:
            self._store[key] = (time.time(), value)
            if key in self._order:
                self._order.remove(key)
            self._order.append(key)
            if len(self._order) > self._maxsize:
                oldest = self._order.pop(0)
                self._store.pop(oldest, None)


_osrm_cache = _LRUCache()
_geocode_cache = _LRUCache(maxsize=500, ttl=3600)


# ------------------------------------------------------------------ OSRM provider
_ssl_ctx = None


def _verify():
    global _ssl_ctx
    if _ssl_ctx is None:
        try:
            import truststore

            _ssl_ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        except Exception:
            _ssl_ctx = True
    return _ssl_ctx


class OsrmProvider:
    name = "osrm"
    _cache = _osrm_cache

    # OSRM base URLs per travel mode
    _BASE_URLS = {
        "car": os.getenv("OSRM_URL", "https://router.project-osrm.org"),
        "bike": os.getenv("OSRM_BIKE_URL", ""),  # empty = no OSRM for bike
        "walk": os.getenv("OSRM_WALK_URL", ""),  # empty = no OSRM for walk
    }
    _PROFILES = {"car": "driving", "bike": "cycling", "walk": "foot"}

    def __init__(self, timeout=None, mode="car"):
        self.mode = mode
        base = self._BASE_URLS.get(mode, "").strip()
        if not base:
            # No dedicated OSRM server for this mode — raise so caller falls
            # back to the local graph rather than silently using car speeds.
            raise RoutingUnavailable(
                f"No OSRM server configured for mode '{mode}'. "
                f"Set OSRM_{mode.upper()}_URL in .env to enable it, "
                f"or use the local graph (provider=local)."
            )
        self.base = base.rstrip("/")
        self.profile = self._PROFILES.get(mode, "driving")
        self.timeout = float(timeout or os.getenv("OSRM_TIMEOUT_S", 10))

    def _get(self, points, alternatives, with_steps=True):
        loc = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)
        url = f"{self.base}/route/v1/{self.profile}/{loc}"
        params = {
            "overview": "full",
            "geometries": "geojson",
            "steps": "true" if with_steps else "false",
            "alternatives": str(alternatives) if alternatives else "false",
        }
        key = url + "?" + "&".join(f"{k}={v}" for k, v in sorted(params.items()))
        cached = _osrm_cache.get(key)
        if cached is not None:
            return cached
        try:
            r = httpx.get(
                url,
                params=params,
                timeout=self.timeout,
                verify=_verify(),
                headers={"User-Agent": "InfraSignal-student-project/1.0"},
            )
            data = r.json()
        except Exception as e:
            raise RoutingUnavailable(
                f"OSRM routing server not reachable ({type(e).__name__})"
            ) from e
        if data.get("code") == "NoRoute":
            raise NoRoute("No driving route found between these two points")
        if r.status_code != 200 or data.get("code") != "Ok":
            raise RoutingUnavailable(
                f"OSRM answered {r.status_code} {data.get('code')}: {data.get('message', '')}".strip()
            )
        routes = []
        for rt in data.get("routes", []):
            try:
                coords = [
                    [float(c[0]), float(c[1])] for c in rt["geometry"]["coordinates"]
                ]
                if len(coords) >= 2 and float(rt["distance"]) > 0:
                    routes.append(
                        {
                            "coords": coords,
                            "distance_m": float(rt["distance"]),
                            "duration_s": float(rt["duration"]),
                            "source": "osrm",
                            "steps": _osrm_steps(rt) if with_steps else [],
                        }
                    )
            except (KeyError, TypeError, ValueError, IndexError):
                continue
        if not routes:
            raise RoutingUnavailable("OSRM returned no usable route geometry")
        _osrm_cache.set(key, routes)
        return routes

    def alternatives(self, start, end, n=3):
        return self._get([start, end], n)

    def via(self, start, via, end):
        r = self._get([start, via, end], 0)
        return r[0] if r else None


OSRM_FACTORY = OsrmProvider


# ------------------------------------------------------------------ local graph provider
class LocalGraph:
    """Routing graph from the road_segments table."""

    def __init__(self, db: Session):
        segs = db.query(
            m.RoadSegment.id,
            m.RoadSegment.road_id,
            m.RoadSegment.geojson,
            m.RoadSegment.length_m,
        ).all()
        if not segs:
            raise RoutingUnavailable("No roads are loaded in the database")
        roads = {
            rid: (name, cls)
            for rid, name, cls in db.query(m.Road.id, m.Road.name, m.Road.road_class)
        }
        lines = [shape(json.loads(s.geojson)) for s in segs]
        extra = defaultdict(list)
        tree = STRtree(lines)
        for i, ln in enumerate(lines):
            for j in tree.query(ln):
                j = int(j)
                if j <= i:
                    continue
                for p in _points_of(ln.intersection(lines[j])):
                    extra[i].append(p)
                    extra[j].append(p)
        self.xy, self.adj, self.seg_len, self.seg_road = [], [], {}, {}
        self.road_names = {rid: name for rid, (name, _) in roads.items()}
        self._seg_cls = {s.id: roads.get(s.road_id, (None, None))[1] for s in segs}
        index = {}

        def node(x, y):
            k = (round(x, 6), round(y, 6))
            if k not in index:
                index[k] = len(self.xy)
                self.xy.append((x, y))
                self.adj.append([])
            return index[k]

        for i, (s, ln) in enumerate(zip(segs, lines)):
            cls = roads.get(s.road_id, (None, None))[1]
            self._add_seg(s, ln, cls, extra.get(i, []), node)

        self.lat0 = 13.0
        kx = _kx(self.lat0)
        self.tree = cKDTree(
            np.array([((x - 77.6) * kx, (y - self.lat0) * _KY) for x, y in self.xy])
        )
        self.kx = kx

    def _add_seg(self, s, ln, cls, extra_pts, node_fn):
        chain = [(ln.project(Point(c)), c[:2]) for c in ln.coords]
        chain += [(ln.project(p), (p.x, p.y)) for p in extra_pts]
        chain.sort(key=lambda t: t[0])
        ids = []
        for _, (x, y) in chain:
            n = node_fn(x, y)
            if not ids or ids[-1] != n:
                ids.append(n)
        self.seg_len[s.id] = max(s.length_m or 1.0, 1.0)
        self.seg_road[s.id] = s.road_id
        for a, b in zip(ids, ids[1:]):
            d = spatial.haversine_m(
                self.xy[a][1], self.xy[a][0], self.xy[b][1], self.xy[b][0]
            )
            if d <= 0:
                continue
            self.adj[a].append((b, d, 0, s.id))  # speed filled in routes()
            self.adj[b].append((a, d, 0, s.id))

    def snap(self, lat, lon, what, mode="car"):
        d, i = self.tree.query([(lon - 77.6) * self.kx, (lat - self.lat0) * _KY])
        if d > LOCAL_SNAP_M:
            raise NoRoute(
                f"No mapped road within {LOCAL_SNAP_M:.0f} m of the {what} "
                f"(nearest mapped road is {d:.0f} m away — try choosing a point closer to a road)"
            )
        return int(i), float(d)

    def routes(self, start, end, seg_issue, n=3, mode="car"):
        s, ds = self.snap(*start, "start", mode)
        t, dt_ = self.snap(*end, "destination", mode)
        if s == t:
            raise NoRoute("Start and destination are on the same point of the road map")
        speeds = SPEED_KMH.get(mode, SPEED_KMH["car"])
        default_spd = DEFAULT_SPEED_KMH.get(mode, 18)

        # rebuild adj with correct speeds for this mode
        def travel_time(seg_id, dist_m):
            cls = self._seg_cls.get(seg_id)
            spd = speeds.get(cls, default_spd) if cls else default_spd
            return dist_m / (spd / 3.6)

        used = set()

        def iw(e):
            return seg_issue.get(e[3], 0.0) * e[1] / self.seg_len[e[3]]

        strategies = [
            lambda u, e: travel_time(e[3], e[1]),
            lambda u, e: travel_time(e[3], e[1]) + ISSUE_PENALTY_S * iw(e),
            lambda u, e: (
                (travel_time(e[3], e[1]) + 0.5 * ISSUE_PENALTY_S * iw(e))
                * (1.8 if (min(u, e[0]), max(u, e[0])) in used else 1.0)
            ),
        ]
        out = []
        for cost in strategies:
            path = self._dijkstra(s, t, cost)
            if path is None:
                if not out:
                    raise NoRoute(
                        "The mapped roads near the start and destination are not connected to each other. "
                        "This usually means road data for this area hasn't been loaded yet."
                    )
                continue
            coords = (
                [[start[1], start[0]]]
                + [list(self.xy[path[0][0]])]
                + [list(self.xy[e[0]]) for _, e in path]
                + [[end[1], end[0]]]
            )
            dist_m = sum(e[1] for _, e in path) + ds + dt_
            secs = sum(travel_time(e[3], e[1]) for _, e in path) + (ds + dt_) / (
                default_spd / 3.6
            )
            steps = _local_steps(path, self.xy, start, end, self.road_names)
            out.append(
                {
                    "coords": coords,
                    "distance_m": dist_m,
                    "duration_s": secs,
                    "source": "local",
                    "roads": sorted({self.seg_road[e[3]] for _, e in path}),
                    "steps": steps,
                }
            )
            used |= {(min(u, e[0]), max(u, e[0])) for u, e in path}
            if len(out) >= n:
                break
        return out

    def _dijkstra(self, s, t, cost):
        dist, prev, pq = {s: 0.0}, {}, [(0.0, s)]
        while pq:
            d, u = heapq.heappop(pq)
            if u == t:
                break
            if d > dist.get(u, math.inf):
                continue
            for e in self.adj[u]:
                nd = d + cost(u, e)
                if nd < dist.get(e[0], math.inf):
                    dist[e[0]] = nd
                    prev[e[0]] = (u, e)
                    heapq.heappush(pq, (nd, e[0]))
        if t not in dist:
            return None
        path, u = [], t
        while u != s:
            p, e = prev[u]
            path.append((p, e))
            u = p
        return path[::-1]


def _points_of(g):
    if g.is_empty:
        return []
    if g.geom_type == "Point":
        return [g]
    if g.geom_type == "LineString":
        return [Point(g.coords[0]), Point(g.coords[-1])]
    return [p for part in getattr(g, "geoms", []) for p in _points_of(part)]


_graph = {"key": None, "graph": None}


def local_graph(db):
    key = (
        str(db.get_bind().url),
        db.query(m.RoadSegment).count(),
        db.query(m.RoadSegment.id).order_by(m.RoadSegment.id.desc()).limit(1).scalar(),
    )
    if _graph["key"] != key:
        _graph["graph"], _graph["key"] = LocalGraph(db), key
    return _graph["graph"]


# ------------------------------------------------------------------ planning helpers
def _distinct_add(cands, new, lat0, lon0):
    nm = LineString(_to_m(new["coords"], lat0, lon0))
    for c in cands:
        cm = LineString(_to_m(c["coords"], lat0, lon0))
        if max(_overlap(nm, cm), _overlap(cm, nm)) >= SAME_ROUTE_OVERLAP:
            return False
    cands.append(new)
    return True


def _acceptable(c, fastest):
    return (
        c["duration_s"] <= fastest["duration_s"] * MAX_DETOUR_FACTOR + 300
        and c["distance_m"] <= fastest["distance_m"] * 1.6 + 500
    )


def _detour_via(coords, along_m, side, lat0, lon0, offset_m=450.0):
    line = LineString(_to_m(coords, lat0, lon0))
    a = line.interpolate(max(along_m - 120, 0))
    b = line.interpolate(min(along_m + 120, line.length))
    dx, dy = b.x - a.x, b.y - a.y
    n = math.hypot(dx, dy) or 1.0
    p = line.interpolate(along_m)
    lon, lat = _from_m(
        p.x - side * dy / n * offset_m, p.y + side * dx / n * offset_m, lat0, lon0
    )
    return lat, lon


def _osrm_candidates(osrm, index, start, end, want):
    lat0, lon0 = start
    base = osrm.alternatives(start, end, 3)
    if not base:
        raise NoRoute("No route found between these two points")
    cands = []
    for r in sorted(base, key=lambda r: r["duration_s"]):
        _distinct_add(cands, r, lat0, lon0)
    fastest = cands[0]
    if len(cands) < want:
        hits = sorted(index.along(fastest["coords"]), key=lambda h: -h["weight"])
        total = LineString(_to_m(fastest["coords"], lat0, lon0)).length
        spots = [hits[0]["along_m"]] if hits else []
        spots.append(total / 2)
        base_off = min(max(total * 0.08, 450.0), 2500.0)
        attempts = [
            (a, s, o)
            for o in (base_off, base_off * 2.2)
            for a in spots
            for s in (1, -1)
        ]
        for calls, (along, side, off) in enumerate(attempts):
            if len(cands) >= want or calls >= MAX_OSRM_VIA_CALLS:
                break
            via = _detour_via(fastest["coords"], along, side, lat0, lon0, off)
            try:
                r = osrm.via(start, via, end)
            except NoRoute:
                continue
            if not r or not _acceptable(r, fastest):
                continue
            r["via"] = [round(via[0], 5), round(via[1], 5)]
            _distinct_add(cands, r, lat0, lon0)
    return cands[:want]


def _local_candidates(db, index, start, end, want, mode="car"):
    seg_issue = defaultdict(float)
    for it in index.issues:
        if it.get("segment_id"):
            seg_issue[it["segment_id"]] += it["weight"]
    graph = local_graph(db)
    cands = []
    for r in sorted(
        graph.routes(start, end, seg_issue, 3, mode), key=lambda r: r["duration_s"]
    ):
        _distinct_add(cands, r, *start)
    return cands[:want]


# ------------------------------------------------------------------ Bengaluru traffic multiplier
# Used as fallback when HERE_API_KEY is not set.
# Based on typical Bengaluru peak/off-peak patterns (India Standard Time = UTC+5:30).
# Source: anecdotal + public TomTom Traffic Index data for Bengaluru.
_TRAFFIC_HOURS = {
    # (weekday 0=Mon..6=Sun, hour_IST): multiplier
    # peak morning: Mon-Fri 8-10am
    **{(d, h): 3.5 for d in range(5) for h in range(8, 10)},
    # peak evening: Mon-Fri 5-8pm
    **{(d, h): 4.0 for d in range(5) for h in range(17, 20)},
    # moderate: Mon-Fri 10am-5pm
    **{(d, h): 2.0 for d in range(5) for h in range(10, 17)},
    # moderate evening late: Mon-Fri 8-10pm
    **{(d, h): 1.8 for d in range(5) for h in range(20, 22)},
    # Saturday moderate
    **{(5, h): 2.5 for h in range(10, 20)},
    # Sunday lighter
    **{(6, h): 1.5 for h in range(10, 20)},
}
_TRAFFIC_DEFAULT = 1.2  # late night / early morning


def _traffic_multiplier() -> tuple[float, str]:
    """Return (multiplier, label) for the current time in Bengaluru (IST = UTC+5:30)."""
    from datetime import timezone, timedelta

    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime.now(ist)
    key = (now.weekday(), now.hour)
    mult = _TRAFFIC_HOURS.get(key, _TRAFFIC_DEFAULT)
    hour12 = now.strftime("%I:%M %p")
    if mult >= 3.5:
        label = f"heavy peak traffic ({hour12} IST)"
    elif mult >= 2.5:
        label = f"moderate-heavy traffic ({hour12} IST)"
    elif mult >= 1.8:
        label = f"moderate traffic ({hour12} IST)"
    else:
        label = f"light traffic ({hour12} IST)"
    return mult, label


# ------------------------------------------------------------------ HERE traffic durations
_here_cache = _LRUCache(maxsize=500, ttl=120)  # 2-min TTL — traffic changes fast
_google_cache = _LRUCache(maxsize=500, ttl=120)  # 2-min TTL


def _google_durations(coords_list: list[list], mode: str = "car") -> list[dict] | None:
    """
    For each route (list of [lon, lat] coords), call Google Routes API v2
    for traffic-aware durations.

    Returns list of {"duration_s", "static_s"} in the same order,
    or None if the key is missing or all requests fail.

    Google Routes API v2 — POST https://routes.googleapis.com/directions/v2:computeRoutes
    Uses TRAFFIC_AWARE_OPTIMAL routing preference for best Bengaluru accuracy.
    """
    if not GOOGLE_ROUTES_API_KEY:
        return None

    travelmode = {
        "car": "DRIVE",
        "bike": "BICYCLE",
        "walk": "WALK",
    }.get(mode, "DRIVE")

    results = []
    for coords in coords_list:
        if len(coords) < 2:
            results.append(None)
            continue

        origin = coords[0]  # [lon, lat]
        dest = coords[-1]  # [lon, lat]
        # Sample up to 23 intermediate waypoints evenly (Google max = 25 total)
        middle = coords[1:-1]
        if len(middle) > 23:
            step = len(middle) / 23
            middle = [middle[int(i * step)] for i in range(23)]
        cache_key = f"google:{travelmode}:{origin[1]:.5f},{origin[0]:.5f}:{dest[1]:.5f},{dest[0]:.5f}:{len(middle)}"
        cached = _google_cache.get(cache_key)
        if cached is not None:
            results.append(cached)
            continue

        payload = {
            "origin": {
                "location": {"latLng": {"latitude": origin[1], "longitude": origin[0]}}
            },
            "destination": {
                "location": {"latLng": {"latitude": dest[1], "longitude": dest[0]}}
            },
            "travelMode": travelmode,
            "routingPreference": "TRAFFIC_AWARE_OPTIMAL"
            if travelmode == "DRIVE"
            else "ROUTING_PREFERENCE_UNSPECIFIED",
            "computeAlternativeRoutes": False,
            "units": "METRIC",
        }
        # Force Google to follow the OSRM path via intermediate waypoints
        if middle:
            payload["intermediates"] = [
                {
                    "location": {"latLng": {"latitude": pt[1], "longitude": pt[0]}},
                    "via": True,
                }
                for pt in middle
            ]
        try:
            resp = httpx.post(
                "https://routes.googleapis.com/directions/v2:computeRoutes",
                json=payload,
                headers={
                    "X-Goog-Api-Key": GOOGLE_ROUTES_API_KEY,
                    "X-Goog-FieldMask": "routes.duration,routes.staticDuration,routes.distanceMeters",
                    "Content-Type": "application/json",
                    "User-Agent": "InfraSignal-student-project/1.0",
                },
                timeout=GOOGLE_TIMEOUT_S,
                verify=_verify(),
            )

            if resp.status_code != 200:
                log.warning(
                    "Google Routes API %d: %s", resp.status_code, resp.text[:300]
                )
                results.append(None)
                continue

            data = resp.json()
            routes = data.get("routes", [])
            if not routes:
                results.append(None)
                continue

            route = routes[0]
            # duration = traffic-aware (e.g. "3240s")
            # staticDuration = free-flow (e.g. "1680s")
            duration_str = route.get("duration", "")
            static_str = route.get("staticDuration", "")

            def _parse_seconds(s):
                return int(s.rstrip("s")) if s and s.endswith("s") else None

            duration_s = _parse_seconds(duration_str)
            static_s = _parse_seconds(static_str)

            if duration_s is None:
                results.append(None)
                continue

            entry = {
                "duration_s": duration_s,
                "static_s": static_s or duration_s,
            }
            _google_cache.set(cache_key, entry)
            results.append(entry)

        except Exception as exc:
            log.debug("Google Routes request failed: %s", exc)
            results.append(None)

    return results if any(r is not None for r in results) else None
    """
    For each route (a list of [lon, lat] coords), ask HERE for traffic-aware durations.
    Returns a list of {"duration_s", "typical_s", "base_s"} in the same order,
    or None if HERE is unavailable / not configured.

    Uses the HERE Router v8 API (router.hereapi.com).
    Two waypoints per request (origin + destination from the OSRM route ends).
    Runs sequentially — caller should run in a thread or asyncio.gather.
    """
    if not HERE_API_KEY:
        return None

    profile = {
        "car": "car",
        "bike": "bicycle",
        "walk": "pedestrian",
    }.get(mode, "car")

    results = []
    for coords in coords_list:
        if len(coords) < 2:
            results.append(None)
            continue

        origin = coords[0]  # [lon, lat]
        dest = coords[-1]  # [lon, lat]
        cache_key = f"here:{profile}:{origin[1]:.5f},{origin[0]:.5f}:{dest[1]:.5f},{dest[0]:.5f}"
        cached = _here_cache.get(cache_key)
        if cached is not None:
            results.append(cached)
            continue

        try:
            resp = httpx.get(
                "https://router.hereapi.com/v8/routes",
                params={
                    "apikey": HERE_API_KEY,
                    "transportMode": profile,
                    "origin": f"{origin[1]},{origin[0]}",  # lat,lon
                    "destination": f"{dest[1]},{dest[0]}",
                    "return": "summary,typicalDuration",
                    "departureTime": "now",
                },
                timeout=HERE_TIMEOUT_S,
                verify=_verify(),
                headers={"User-Agent": "InfraSignal-student-project/1.0"},
            )
            if resp.status_code != 200:
                log.warning(
                    "HERE API returned %d: %s", resp.status_code, resp.text[:200]
                )
                results.append(None)
                continue

            data = resp.json()
            route = (data.get("routes") or [{}])[0]
            section = (route.get("sections") or [{}])[0]
            summary = section.get("summary", {})

            duration_s = summary.get("duration")  # traffic-adjusted now
            base_s = summary.get("baseDuration")  # free-flow
            typical_s = summary.get("typicalDuration")  # historical average

            if duration_s is None:
                results.append(None)
                continue

            entry = {
                "duration_s": int(duration_s),
                "typical_s": int(typical_s)
                if typical_s is not None
                else int(duration_s),
                "base_s": int(base_s) if base_s is not None else int(duration_s),
            }
            _here_cache.set(cache_key, entry)
            results.append(entry)

        except Exception as exc:
            log.debug("HERE request failed: %s", exc)
            results.append(None)

    return results if any(r is not None for r in results) else None


def _spot(h, names):
    return {
        "kind": h["kind"],
        "id": h["id"],
        "category": h["category"],
        "reports": h["count"],
        "lat": round(h["lat"], 5),
        "lon": round(h["lon"], 5),
        "distance_from_route_m": h["distance_m"],
        "km_from_start": round(h["along_m"] / 1000, 2),
        "road": names.get(h["road_id"]),
        "sample": h["sample"],
        "age_days": h.get("age_days", 0),
    }


def _summarise(hits, length_m, names):
    by_cat = defaultdict(int)
    for h in hits:
        by_cat[h["category"]] += h["count"]
    worst = [_spot(h, names) for h in sorted(hits, key=lambda h: -h["weight"])[:5]]
    score = sum(h["weight"] for h in hits)
    km = max(length_m / 1000, 0.1)
    return {
        "problem_spots": len(hits),
        "reports": sum(h["count"] for h in hits),
        "issue_score": round(score, 1),
        "issue_score_per_km": round(score / km, 2),
        "by_category": dict(sorted(by_cat.items(), key=lambda kv: -kv[1])),
        "worst": worst,
        "spots": [_spot(h, names) for h in hits[:100]],  # all of them, in driving order, for the map and timeline
        "includes_sample_data": any(h["sample"] for h in hits),
    }


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def _compare_text(r, fastest):
    if r is fastest:
        return "Quickest of the routes found."
    dm = r["duration_min"] - fastest["duration_min"]
    dk = r["distance_km"] - fastest["distance_km"]
    ds = fastest["issues"]["problem_spots"] - r["issues"]["problem_spots"]
    tm = (
        "about the same time"
        if abs(dm) < 1
        else f"{abs(dm):.0f} min {'longer' if dm > 0 else 'shorter'}"
    )
    td = (
        "about the same distance"
        if abs(dk) < 0.1
        else f"{abs(dk):.1f} km {'longer' if dk > 0 else 'shorter'}"
    )
    t = f"{tm[0].upper() + tm[1:]}, {td}" if "about" not in tm else f"{tm}, {td}"
    if ds > 0:
        return f"{t}, {_plural(ds, 'problem spot')} fewer than the quickest route."
    if ds < 0:
        return f"{t}, {_plural(-ds, 'problem spot')} more than the quickest route."
    return f"{t}, same number of problem spots as the quickest route."


# ------------------------------------------------------------------ public entry point
def plan(db: Session, start, end, max_routes=3, provider="auto", mode="car"):
    """
    start / end: (lat, lon).
    mode: "car" | "walk" | "bike"
    Returns dict with `routes`, `notes`, `provider`, `steps` per route.
    """
    lat0, lon0 = start
    pad = 0.08
    issues = load_issues(
        db,
        min(start[1], end[1]) - pad,
        min(start[0], end[0]) - pad,
        max(start[1], end[1]) + pad,
        max(start[0], end[0]) + pad,
    )
    index = IssueIndex(issues, lat0, lon0, mode)
    order = ["osrm", "local"] if provider == "auto" else [provider]
    cands, used, problems = None, None, []

    for p in order:
        try:
            if p == "osrm":
                cands = _osrm_candidates(
                    OSRM_FACTORY(mode=mode), index, start, end, max_routes
                )
            else:
                cands = _local_candidates(db, index, start, end, max_routes, mode)
            used = p
            break
        except NoRoute as e:
            if len(order) == 1:
                raise
            problems.append(f"{p}: {e}")
        except RoutingUnavailable as e:
            problems.append(f"{p}: {e}")

    if not cands:
        raise RoutingUnavailable(
            "No route could be planned between these points. " + "; ".join(problems)
        )

    ids = {i["road_id"] for i in issues if i.get("road_id")}
    names = (
        dict(db.query(m.Road.id, m.Road.name).filter(m.Road.id.in_(ids))) if ids else {}
    )

    D = m.DashcamDetection
    cams = [{"id": d.id, "lat": d.lat, "lon": d.lon, "category": d.damage_class, "sample": bool(d.is_demo)}
            for d in db.query(D).filter(D.status == "confirmed", D.lat.between(min(start[0], end[0]) - pad, max(start[0], end[0]) + pad),
                                        D.lon.between(min(start[1], end[1]) - pad, max(start[1], end[1]) + pad))]
    cam_index = IssueIndex(cams, lat0, lon0)

    # ── Traffic-aware durations: Google Routes → HERE → time-of-day multiplier ──
    # Google gives the most accurate Bengaluru traffic data.
    # HERE is fallback if Google key not set.
    # Time-of-day multiplier is last resort.
    sorted_cands = sorted(cands, key=lambda c: c["duration_s"])
    here_times = None
    if used == "osrm":
        if GOOGLE_ROUTES_API_KEY:
            try:
                here_times = _google_durations(
                    [c["coords"] for c in sorted_cands], mode
                )
                if here_times:
                    log.debug("Using Google Routes API for traffic durations")
            except Exception as exc:
                log.debug("Google durations failed: %s", exc)
        if not here_times and HERE_API_KEY:
            try:
                here_times = _here_durations([c["coords"] for c in sorted_cands], mode)
                if here_times:
                    log.debug("Using HERE API for traffic durations")
            except Exception as exc:
                log.debug("HERE durations failed: %s", exc)

    routes = []
    for idx, c in enumerate(sorted_cands):
        issues_here = _summarise(index.along(c["coords"]), c["distance_m"], names)
        simple = LineString(c["coords"]).simplify(0.00002)

        # Traffic duration: Google → HERE → time-of-day multiplier
        # Strategy: get real Google time for Route A, then apply the same
        # traffic ratio (google_time / osrm_time) to routes B and C.
        # This gives different times per route because each has different
        # OSRM free-flow times, while the traffic severity is consistent.
        here = here_times[idx] if (here_times and idx < len(here_times)) else None
        ref_here = here_times[0] if here_times else None
        ref_osrm_s = sorted_cands[0]["duration_s"] if sorted_cands else c["duration_s"]

        if ref_here and ref_here.get("duration_s") and ref_osrm_s > 0:
            # Compute traffic ratio from Route A's Google/HERE time
            traffic_ratio = ref_here["duration_s"] / ref_osrm_s
            duration_s = c["duration_s"] * traffic_ratio
            base_s = c["duration_s"]
            typical_s = None
            traffic_source = (
                "google" if ref_here.get("static_s") is not None else "here"
            )
        else:
            # Fallback: Bengaluru time-of-day multiplier
            mult = _traffic_multiplier()[0] if TRAFFIC_ESTIMATE else 1.0
            duration_s = c["duration_s"] * mult
            typical_s = None
            base_s = c["duration_s"]
            traffic_source = "estimated" if TRAFFIC_ESTIMATE else "free_flow"

        routes.append(
            {
                "duration_min": round(duration_s / 60, 1),
                "duration_typical_min": round(typical_s / 60, 1) if typical_s else None,
                "duration_base_min": round(base_s / 60, 1),
                "traffic_source": traffic_source,
                "distance_km": round(c["distance_m"] / 1000, 2),
                "issues": issues_here,
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [round(x, 5), round(y, 5)] for x, y in simple.coords
                    ],
                },
                "source": c["source"],
                "via": c.get("via"),
                "steps": c.get("steps", []),
                "dashcam": [{"lat": round(h["lat"], 5), "lon": round(h["lon"], 5), "damage_class": h["category"],
                             "km_from_start": round(h["along_m"] / 1000, 2), "sample": h["sample"]} for h in cam_index.along(c["coords"])],
            }
        )

    for i, r in enumerate(routes):
        r["id"] = "ABC"[i]

    fastest = routes[0]
    fewest = min(routes, key=lambda r: (r["issues"]["issue_score"], r["duration_min"]))
    ok = [r for r in routes if r["duration_min"] <= fastest["duration_min"] * 1.3 + 3]
    best = min(
        ok,
        key=lambda r: (
            r["duration_min"] * 60 + ISSUE_PENALTY_S * r["issues"]["issue_score"]
        ),
    )

    worse_exists = any(
        r["issues"]["issue_score"] > fewest["issues"]["issue_score"] for r in routes
    )
    for r in routes:
        r["tags"] = [
            t
            for t, cond in (
                ("quickest", r is fastest),
                ("fewest_problems", r is fewest and worse_exists),
                ("recommended", r is best),
            )
            if cond
        ]
        r["vs_quickest"] = _compare_text(r, fastest)

    if best is fastest:
        why = (
            f"Route {best['id']} is recommended: quickest and fewest reported problems."
            if fewest is fastest
            else f"Route {best['id']} is recommended: no alternative saves enough reported problems to be worth the extra time."
        )
    else:
        why = f"Route {best['id']} is recommended. {_compare_text(best, fastest)}"

    mode_label = {"car": "driving", "bike": "cycling", "walk": "walking"}.get(
        mode, mode
    )
    traffic_live = here_times and any(
        h and h.get("traffic_source") != "osrm_estimate" for h in (here_times or [])
    )
    notes = [
        "Problem spots are citizen reports, not confirmed faults. A route with no reports is not guaranteed smooth.",
    ]
    if here_times and any(h for h in here_times):
        src = "Google Maps" if GOOGLE_ROUTES_API_KEY else "HERE"
        notes.append(
            "⚡ Times include live traffic data — updated in real time. "
            "Without-traffic time shown below each route for comparison."
        )
    elif TRAFFIC_ESTIMATE:
        mult, traffic_label = _traffic_multiplier()
        notes.append(
            f"Times are a rough allowance for {traffic_label} (x{mult:.1f}), estimated without live traffic."
        )
    else:
        notes.append("Times are estimated without live traffic. Allow extra at peak hours.")
    if used == "local" and provider == "auto":
        notes.append(
            "The online routing service could not be reached; these routes use the approximate local road map. "
            + "; ".join(problems)
        )
    if any(r["issues"]["includes_sample_data"] for r in routes):
        notes.append("Some problem spots are SAMPLE (synthetic demonstration) data.")
    if len(routes) < max_routes:
        notes.append(
            f"Only {_plural(len(routes), 'clearly different route')} could be found between these points."
        )
    if ISSUE_DECAY_DAYS < 365:
        notes.append(
            f"Problem reports older than {int(ISSUE_DECAY_DAYS)} days are down-weighted; "
            "roads that have been repaired are penalised less."
        )

    return {
        "provider": used,
        "traffic": (
            "google"
            if (
                here_times
                and any(h and h.get("static_s") is not None for h in here_times)
            )
            else "here"
            if (here_times and any(h for h in here_times))
            else "estimated" if TRAFFIC_ESTIMATE else "free_flow"
        ),
        "mode": mode,
        "start": {"lat": start[0], "lon": start[1]},
        "end": {"lat": end[0], "lon": end[1]},
        "buffer_m": ROUTE_BUFFER_M,
        "recommended": best["id"],
        "recommendation": why,
        "routes": routes,
        "notes": notes,
    }


def reverse_geocode(lat: float, lon: float) -> dict | None:
    """
    Reverse-geocode a lat/lon to a human-readable place name using Nominatim.
    Returns {"name", "road", "neighbourhood", "suburb", "lat", "lon"} or None on failure.
    """
    try:
        r = httpx.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={"lat": lat, "lon": lon, "format": "jsonv2", "addressdetails": 1},
            timeout=5.0,
            headers={"User-Agent": "InfraSignal-student-project/1.0 (reverse-geocode)"},
        )
        if r.status_code != 200:
            return None
        data = r.json()
        addr = data.get("address", {})
        # Build a short human-readable label: road/amenity + neighbourhood/suburb
        parts = []
        road = addr.get("road") or addr.get("pedestrian") or addr.get("footway") or ""
        amenity = addr.get("amenity") or addr.get("building") or addr.get("shop") or ""
        neighbourhood = (
            addr.get("neighbourhood") or addr.get("suburb") or addr.get("quarter") or ""
        )
        if amenity:
            parts.append(amenity)
        if road and road != amenity:
            parts.append(road)
        if neighbourhood and neighbourhood not in parts:
            parts.append(neighbourhood)
        name = ", ".join(p for p in parts if p) or data.get("display_name", "")[:80]
        return {
            "name": name,
            "road": road,
            "neighbourhood": neighbourhood,
            "display_name": data.get("display_name", "")[:120],
            "lat": float(data.get("lat", lat)),
            "lon": float(data.get("lon", lon)),
        }
    except Exception as exc:
        log.debug("reverse_geocode failed: %s", exc)
        return None
