"""Route alternatives with a road-issue comparison.

    plan(db, start, end)  ->  2-3 distinct routes, each with time, distance and the citizen-reported road problems along it.

Where the candidate routes come from (``provider``):

* ``osrm``  : an OSRM server (default: the public demo server, car profile, fair-use only; set OSRM_URL to your own
              server for anything beyond a demo). OSRM returns up to 3 alternatives; when it returns fewer than wanted,
              extra routes are requested *via* a point pushed sideways from the worst problem spot (or the middle of the
              route) and kept only if they are genuinely different and not absurdly long.
* ``local`` : a graph built from the road segments in the database (no internet needed). Routes come from Dijkstra with three
              different edge costs: fastest, fastest-but-avoiding-reported-problems, and a route that avoids the roads the
              first two used. Only as good as the loaded road data (named OSM main roads, or the 22 SAMPLE roads in the demo).
* ``auto``  : OSRM first, local graph if OSRM cannot be reached.

Whatever the source, every route is scored the same way (``issues_along``): clusters and single citizen reports within
ROUTE_BUFFER_M metres of the route line, weighted by category and by how many reports a cluster holds. The scoring
is deliberately simple and explainable; the numbers are citizen reports, not confirmed faults, and "no reports" does not mean
"smooth road". Travel times are estimates without live traffic.
"""
import heapq
import logging
import json
import math
import os
import ssl
import time
from collections import defaultdict

import httpx
import numpy as np
from scipy.spatial import cKDTree
from shapely.geometry import LineString, Point, shape
from shapely.prepared import prep
from shapely.strtree import STRtree
from sqlalchemy.orm import Session

from . import models as m
from . import spatial

ROUTE_BUFFER_M = float(os.getenv("ROUTE_BUFFER_M", 30))          # a report counts as "on the route" within this distance
ISSUE_PENALTY_S = float(os.getenv("ROUTE_ISSUE_PENALTY_S", 120))  # seconds a driver is assumed to give up to avoid 1 weight point
MAX_DETOUR_FACTOR = float(os.getenv("ROUTE_MAX_DETOUR", 1.5))     # an alternative may take at most 1.5x (+5 min) the fastest time
LOCAL_SNAP_M = float(os.getenv("ROUTE_LOCAL_SNAP_M", 1500))       # how far the local graph may snap a pin to a mapped road
MAX_OSRM_VIA_CALLS = 6                                            # extra requests per plan (be polite to the public server)
SAME_ROUTE_OVERLAP = 0.80                                         # two routes sharing >= 80% of their length are "the same"

# How much one reported problem matters to someone driving or riding along the road.
CAT_WEIGHT = {"pothole": 3.0, "damaged_road": 3.0, "waterlogging": 3.0, "incomplete_work": 3.0, "recurring": 3.0,
              "cracks": 1.5, "other": 1.0, "footpath": 0.5, "service_lane": 0.5}
# Assumed average speeds (km/h) per road class for the local graph (urban Bengaluru, not free-flow limits).
SPEED_KMH = {"motorway": 50, "trunk": 40, "primary": 32, "secondary": 26, "tertiary": 22}
DEFAULT_SPEED_KMH = 18


log = logging.getLogger("infrasignal.routing")


class RoutingError(Exception):
    pass


class RoutingUnavailable(RoutingError):
    """The provider could not be reached or gave an unusable answer."""


class NoRoute(RoutingError):
    """The provider answered, but there is no route between the two points."""


# ------------------------------------------------------------------ geometry in local metres
_KY = 110540.0


def _kx(lat0):
    return 111320.0 * math.cos(math.radians(lat0))


def _to_m(coords, lat0, lon0):
    kx = _kx(lat0)
    return [((x - lon0) * kx, (y - lat0) * _KY) for x, y in coords]


def _from_m(x, y, lat0, lon0):
    return lon0 + x / _kx(lat0), lat0 + y / _KY  # lon, lat


def _overlap(a_m: LineString, b_m: LineString, tol=50.0):
    """Share of a's length that lies within tol metres of b."""
    return a_m.intersection(b_m.buffer(tol)).length / a_m.length if a_m.length else 1.0


def issue_weight(category, count=1):
    """Category weight x cluster size factor (1.00 for a single report, 1.25 for 2, ... capped at 3.0)."""
    return CAT_WEIGHT.get(category, 1.0) * min(1.0 + 0.25 * (max(count, 1) - 1), 3.0)


# ------------------------------------------------------------------ issues from the database
def load_issues(db: Session, west, south, east, north):
    """Active clusters and single (unclustered) non-duplicate reports inside the box. Same visibility rules as the public map."""
    R = m.Report
    reps = db.query(R.id, R.lat, R.lon, R.category, R.cluster_id, R.is_demo, R.road_id, R.segment_id) \
        .filter(R.is_duplicate.is_(False), R.lat.between(south, north), R.lon.between(west, east)).all()
    rejected = {cid for (cid,) in db.query(m.Cluster.id).filter(m.Cluster.status == "rejected")}
    demo_clusters = {r.cluster_id for r in reps if r.is_demo and r.cluster_id}
    out = []
    for r in reps:
        if r.cluster_id is None or r.cluster_id in rejected:
            out.append({"kind": "report", "id": r.id, "lat": r.lat, "lon": r.lon, "category": r.category, "count": 1,
                        "weight": issue_weight(r.category), "sample": bool(r.is_demo), "road_id": r.road_id, "segment_id": r.segment_id})
    C = m.Cluster
    for c in db.query(C).filter(C.status.notin_(["rejected", "dissolved"]), C.lat.between(south, north), C.lon.between(west, east)):
        n = c.report_count or 1
        out.append({"kind": "cluster", "id": c.id, "lat": c.lat, "lon": c.lon, "category": c.category, "count": n,
                    "weight": issue_weight(c.category, n), "sample": c.id in demo_clusters, "road_id": c.road_id, "segment_id": c.segment_id})
    return out


class IssueIndex:
    """Matches a route line against a list of issues (all maths in local metres around the start point)."""

    def __init__(self, issues, lat0, lon0):
        self.issues, self.lat0, self.lon0 = issues, lat0, lon0
        self.pts = [Point(*_to_m([(i["lon"], i["lat"])], lat0, lon0)[0]) for i in issues]

    def along(self, coords, buffer_m=ROUTE_BUFFER_M):
        """-> issues within buffer_m of the route, in driving order, each with distance_m and along_m."""
        if not self.issues or len(coords) < 2:
            return []
        line = LineString(_to_m(coords, self.lat0, self.lon0))
        zone = prep(line.buffer(buffer_m))
        hits = [{**it, "distance_m": round(line.distance(p), 1), "along_m": line.project(p)}
                for it, p in zip(self.issues, self.pts) if zone.intersects(p)]
        return sorted(hits, key=lambda h: h["along_m"])


# ------------------------------------------------------------------ OSRM provider
_ssl_ctx = None


def _verify():
    """Use the operating system's certificate store when `truststore` is installed (needed on some Windows set-ups)."""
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
    _cache: dict = {}  # url -> (time, parsed routes). Only the (slow, external) geometry is cached, never the issue scores.
    CACHE_TTL_S = 600

    def __init__(self, base=None, timeout=None):
        self.base = (base or os.getenv("OSRM_URL") or "https://router.project-osrm.org").rstrip("/")
        self.timeout = float(timeout or os.getenv("OSRM_TIMEOUT_S", 10))

    def _get(self, points, alternatives):
        loc = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)
        url = f"{self.base}/route/v1/driving/{loc}"
        params = {"overview": "full", "geometries": "geojson", "steps": "false", "alternatives": str(alternatives) if alternatives else "false"}
        key = url + "?" + "&".join(f"{k}={v}" for k, v in params.items())
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < self.CACHE_TTL_S:
            return hit[1]
        try:
            r = httpx.get(url, params=params, timeout=self.timeout, verify=_verify(), headers={"User-Agent": "InfraSignal-student-project/1.0"})
            data = r.json()
        except Exception as e:
            raise RoutingUnavailable(f"OSRM routing server not reachable ({type(e).__name__})") from e
        if data.get("code") == "NoRoute":
            raise NoRoute("No driving route found between these two points")
        if r.status_code != 200 or data.get("code") != "Ok":
            raise RoutingUnavailable(f"OSRM answered {r.status_code} {data.get('code')}: {data.get('message', '')}".strip())
        routes = []
        for rt in data.get("routes", []):
            try:
                coords = [[float(c[0]), float(c[1])] for c in rt["geometry"]["coordinates"]]
                if len(coords) >= 2 and float(rt["distance"]) > 0:
                    routes.append({"coords": coords, "distance_m": float(rt["distance"]), "duration_s": float(rt["duration"]), "source": "osrm"})
            except (KeyError, TypeError, ValueError, IndexError):
                continue  # a malformed route is skipped, not fatal
        if not routes:
            raise RoutingUnavailable("OSRM returned no usable route geometry")
        if len(self._cache) > 200:
            self._cache.clear()
        self._cache[key] = (time.time(), routes)
        return routes

    def alternatives(self, start, end, n=3):
        return self._get([start, end], n)

    def via(self, start, via, end):
        r = self._get([start, via, end], 0)
        return r[0] if r else None


OSRM_FACTORY = OsrmProvider  # replaced in tests


# ------------------------------------------------------------------ local graph provider
class LocalGraph:
    """Routing graph from the road_segments table. Lines are split where they cross (OSM ways usually share a vertex at
    junctions; the hand-placed SAMPLE roads only cross), every roads vertex becomes a node, every piece between two vertices an
    undirected edge. One-way streets, turn restrictions and flyovers are NOT modelled."""

    def __init__(self, db: Session):
        segs = db.query(m.RoadSegment.id, m.RoadSegment.road_id, m.RoadSegment.geojson, m.RoadSegment.length_m).all()
        if not segs:
            raise RoutingUnavailable("No roads are loaded in the database, so the local route graph is empty")
        roads = {rid: (name, cls) for rid, name, cls in db.query(m.Road.id, m.Road.name, m.Road.road_class)}
        lines = [shape(json.loads(s.geojson)) for s in segs]
        extra = defaultdict(list)
        tree = STRtree(lines)
        for i, ln in enumerate(lines):
            for j in tree.query(ln):
                j = int(j)
                if j <= i:
                    continue
                for p in _points_of(ln.intersection(lines[j])):
                    extra[i].append(p); extra[j].append(p)
        self.xy, self.adj, self.seg_len, self.seg_road = [], [], {}, {}
        index = {}

        def node(x, y):
            k = (round(x, 6), round(y, 6))
            if k not in index:
                index[k] = len(self.xy); self.xy.append((x, y)); self.adj.append([])
            return index[k]

        for i, (s, ln) in enumerate(zip(segs, lines)):
            cls = roads.get(s.road_id, (None, None))[1]
            speed = SPEED_KMH.get(cls, DEFAULT_SPEED_KMH) / 3.6
            chain = [(ln.project(Point(c)), c[:2]) for c in ln.coords]
            chain += [(ln.project(p), (p.x, p.y)) for p in extra.get(i, [])]
            chain.sort(key=lambda t: t[0])
            ids = []
            for _, (x, y) in chain:
                n = node(x, y)
                if not ids or ids[-1] != n:
                    ids.append(n)
            self.seg_len[s.id] = max(s.length_m or 1.0, 1.0)
            self.seg_road[s.id] = s.road_id
            for a, b in zip(ids, ids[1:]):
                d = spatial.haversine_m(self.xy[a][1], self.xy[a][0], self.xy[b][1], self.xy[b][0])
                if d <= 0:
                    continue
                self.adj[a].append((b, d, d / speed, s.id)); self.adj[b].append((a, d, d / speed, s.id))
        self.lat0 = 13.0
        kx = _kx(self.lat0)
        self.tree = cKDTree(np.array([((x - 77.6) * kx, (y - self.lat0) * _KY) for x, y in self.xy]))
        self.kx = kx

    def snap(self, lat, lon, what):
        d, i = self.tree.query([(lon - 77.6) * self.kx, (lat - self.lat0) * _KY])
        if d > LOCAL_SNAP_M:
            raise NoRoute(f"No mapped road within {LOCAL_SNAP_M:.0f} m of the {what} (nearest is {d:.0f} m away)")
        return int(i), float(d)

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
                    dist[e[0]] = nd; prev[e[0]] = (u, e); heapq.heappush(pq, (nd, e[0]))
        if t not in dist:
            return None
        path, u = [], t
        while u != s:
            p, e = prev[u]; path.append((p, e)); u = p
        return path[::-1]

    def routes(self, start, end, seg_issue, n=3):
        s, ds = self.snap(*start, "start")
        t, dt_ = self.snap(*end, "destination")
        if s == t:
            raise NoRoute("Start and destination snap to the same point on the road map")
        used = set()

        def iw(e):  # issue weight carried by one edge: its segment's weight spread by length
            return seg_issue.get(e[3], 0.0) * e[1] / self.seg_len[e[3]]

        strategies = [lambda u, e: e[2],
                      lambda u, e: e[2] + ISSUE_PENALTY_S * iw(e),
                      lambda u, e: (e[2] + 0.5 * ISSUE_PENALTY_S * iw(e)) * (1.8 if (min(u, e[0]), max(u, e[0])) in used else 1.0)]
        out = []
        for cost in strategies:
            path = self._dijkstra(s, t, cost)
            if path is None:
                if not out:
                    raise NoRoute("The mapped roads near the start and the destination are not connected to each other")
                continue
            coords = [[start[1], start[0]]] + [list(self.xy[path[0][0]])] + [list(self.xy[e[0]]) for _, e in path] + [[end[1], end[0]]]
            dist_m = sum(e[1] for _, e in path) + ds + dt_
            secs = sum(e[2] for _, e in path) + (ds + dt_) / (DEFAULT_SPEED_KMH / 3.6)
            out.append({"coords": coords, "distance_m": dist_m, "duration_s": secs, "source": "local",
                        "roads": sorted({self.seg_road[e[3]] for _, e in path})})
            used |= {(min(u, e[0]), max(u, e[0])) for u, e in path}
            if len(out) >= n:
                break
        return out


def _points_of(g):
    if g.is_empty:
        return []
    if g.geom_type == "Point":
        return [g]
    if g.geom_type == "LineString":  # collinear overlap: connect at both ends
        return [Point(g.coords[0]), Point(g.coords[-1])]
    return [p for part in getattr(g, "geoms", []) for p in _points_of(part)]


_graph = {"key": None, "graph": None}


def local_graph(db):
    key = (str(db.get_bind().url), db.query(m.RoadSegment).count(), db.query(m.RoadSegment.id).order_by(m.RoadSegment.id.desc()).limit(1).scalar())
    if _graph["key"] != key:
        _graph["graph"], _graph["key"] = LocalGraph(db), key
    return _graph["graph"]


# ------------------------------------------------------------------ planning
def _distinct_add(cands, new, lat0, lon0):
    """Add `new` unless it is (almost) the same road as one already kept."""
    nm = LineString(_to_m(new["coords"], lat0, lon0))
    for c in cands:
        cm = LineString(_to_m(c["coords"], lat0, lon0))
        if max(_overlap(nm, cm), _overlap(cm, nm)) >= SAME_ROUTE_OVERLAP:
            return False
    cands.append(new)
    return True


def _acceptable(c, fastest):
    return c["duration_s"] <= fastest["duration_s"] * MAX_DETOUR_FACTOR + 300 and c["distance_m"] <= fastest["distance_m"] * 1.6 + 500


def _detour_via(coords, along_m, side, lat0, lon0, offset_m=450.0):
    """A point `offset_m` to the left (side=1) or right (side=-1) of the route at distance along_m from its start."""
    line = LineString(_to_m(coords, lat0, lon0))
    a, b = line.interpolate(max(along_m - 120, 0)), line.interpolate(min(along_m + 120, line.length))
    dx, dy = b.x - a.x, b.y - a.y
    n = math.hypot(dx, dy) or 1.0
    p = line.interpolate(along_m)
    lon, lat = _from_m(p.x - side * dy / n * offset_m, p.y + side * dx / n * offset_m, lat0, lon0)
    return lat, lon


def _osrm_candidates(osrm, index, start, end, want):
    lat0, lon0 = start
    base = osrm.alternatives(start, end, 3)
    if not base:
        raise NoRoute("No driving route found between these two points")
    cands = []
    for r in sorted(base, key=lambda r: r["duration_s"]):
        _distinct_add(cands, r, lat0, lon0)
    fastest = cands[0]
    if len(cands) < want:
        hits = sorted(index.along(fastest["coords"]), key=lambda h: -h["weight"])
        total = LineString(_to_m(fastest["coords"], lat0, lon0)).length
        spots = [hits[0]["along_m"]] if hits else []   # the worst problem spot, then the middle of the route
        spots.append(total / 2)
        # On a long single-corridor trip a small sideways push is snapped back onto the same road by OSRM, so the
        # offset grows with trip length (8%, 450 m - 2.5 km) and is retried once at about double the size.
        base = min(max(total * 0.08, 450.0), 2500.0)
        attempts = [(along, side, off) for off in (base, base * 2.2) for along in spots for side in (1, -1)]
        for calls, (along, side, off) in enumerate(attempts):
            if len(cands) >= want or calls >= MAX_OSRM_VIA_CALLS:
                break
            via = _detour_via(fastest["coords"], along, side, lat0, lon0, off)
            try:
                r = osrm.via(start, via, end)
            except NoRoute:
                continue
            if not r or not _acceptable(r, fastest):
                log.info("detour via %.5f,%.5f (offset %.0f m) rejected: too slow or too long", via[0], via[1], off)
                continue
            r["via"] = [round(via[0], 5), round(via[1], 5)]
            if not _distinct_add(cands, r, lat0, lon0):
                log.info("detour via %.5f,%.5f (offset %.0f m) rejected: same road as an existing route", via[0], via[1], off)
    return cands[:want]


def _local_candidates(db, index, start, end, want):
    seg_issue = defaultdict(float)
    for it in index.issues:
        if it.get("segment_id"):
            seg_issue[it["segment_id"]] += it["weight"]
    graph = local_graph(db)
    cands = []
    for r in sorted(graph.routes(start, end, seg_issue, 3), key=lambda r: r["duration_s"]):
        _distinct_add(cands, r, *start)
    return cands[:want]


def _summarise(hits, length_m, names):
    by_cat, worst = defaultdict(int), []
    for h in hits:
        by_cat[h["category"]] += h["count"]
    for h in sorted(hits, key=lambda h: -h["weight"])[:5]:
        worst.append({"kind": h["kind"], "id": h["id"], "category": h["category"], "reports": h["count"], "lat": round(h["lat"], 5),
                      "lon": round(h["lon"], 5), "distance_from_route_m": h["distance_m"], "km_from_start": round(h["along_m"] / 1000, 2),
                      "road": names.get(h["road_id"]), "sample": h["sample"]})
    score = sum(h["weight"] for h in hits)
    km = max(length_m / 1000, 0.1)
    return {"problem_spots": len(hits), "reports": sum(h["count"] for h in hits), "issue_score": round(score, 1),
            "issue_score_per_km": round(score / km, 2), "by_category": dict(sorted(by_cat.items(), key=lambda kv: -kv[1])),
            "worst": worst, "includes_sample_data": any(h["sample"] for h in hits)}


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def _compare_text(r, fastest):
    if r is fastest:
        return "Quickest of the routes found."
    dm, dk = (r["duration_min"] - fastest["duration_min"]), (r["distance_km"] - fastest["distance_km"])
    ds = fastest["issues"]["problem_spots"] - r["issues"]["problem_spots"]
    tm = "about the same time" if abs(dm) < 1 else f"{abs(dm):.0f} min {'longer' if dm > 0 else 'shorter'}"
    td = "about the same distance" if abs(dk) < 0.1 else f"{abs(dk):.1f} km {'longer' if dk > 0 else 'shorter'}"
    t = f"{tm[0].upper() + tm[1:]}, {td}" if "about" in tm else f"{tm}, {td}"
    if ds > 0:
        return f"{t}, {_plural(ds, 'problem spot')} fewer than the quickest route."
    if ds < 0:
        return f"{t}, {_plural(-ds, 'problem spot')} more than the quickest route."
    return f"{t}, the same number of problem spots as the quickest route."


def plan(db: Session, start, end, max_routes=3, provider="auto"):
    """start / end: (lat, lon). -> dict with `routes` (sorted by time, A = quickest), `notes`, `provider`."""
    lat0, lon0 = start
    pad = 0.08  # degrees (~9 km) around the two pins: issues for the route and its detours are loaded once
    issues = load_issues(db, min(start[1], end[1]) - pad, min(start[0], end[0]) - pad, max(start[1], end[1]) + pad, max(start[0], end[0]) + pad)
    index = IssueIndex(issues, lat0, lon0)
    order = ["osrm", "local"] if provider == "auto" else [provider]
    cands, used, problems = None, None, []
    for p in order:
        try:
            cands = _osrm_candidates(OSRM_FACTORY(), index, start, end, max_routes) if p == "osrm" else _local_candidates(db, index, start, end, max_routes)
            used = p
            break
        except NoRoute as e:
            if len(order) == 1:
                raise
            problems.append(f"{p}: {e}")
        except RoutingUnavailable as e:
            problems.append(f"{p}: {e}")
    if not cands:
        raise RoutingUnavailable("No route could be planned. " + "; ".join(problems))

    ids = {i["road_id"] for i in issues if i.get("road_id")}
    names = dict(db.query(m.Road.id, m.Road.name).filter(m.Road.id.in_(ids))) if ids else {}
    D = m.DashcamDetection
    cams = [{"id": d.id, "lat": d.lat, "lon": d.lon, "category": d.damage_class, "sample": bool(d.is_demo)}
            for d in db.query(D).filter(D.status == "confirmed", D.lat.between(min(start[0], end[0]) - pad, max(start[0], end[0]) + pad),
                                        D.lon.between(min(start[1], end[1]) - pad, max(start[1], end[1]) + pad))]
    cam_index = IssueIndex(cams, lat0, lon0)
    routes = []
    for c in sorted(cands, key=lambda c: c["duration_s"]):
        issues_here = _summarise(index.along(c["coords"]), c["distance_m"], names)
        simple = LineString(c["coords"]).simplify(0.00002)  # ~2 m, keeps the response small; scoring used the full line
        routes.append({"duration_min": round(c["duration_s"] / 60, 1), "distance_km": round(c["distance_m"] / 1000, 2), "issues": issues_here,
                       "geometry": {"type": "LineString", "coordinates": [[round(x, 5), round(y, 5)] for x, y in simple.coords]},
                       "source": c["source"], "via": c.get("via"),
                       "dashcam": [{"lat": round(h["lat"], 5), "lon": round(h["lon"], 5), "damage_class": h["category"],
                                    "km_from_start": round(h["along_m"] / 1000, 2), "sample": h["sample"]} for h in cam_index.along(c["coords"])]})
    for i, r in enumerate(routes):
        r["id"] = "ABC"[i]
    fastest = routes[0]
    fewest = min(routes, key=lambda r: (r["issues"]["issue_score"], r["duration_min"]))
    # recommendation: lowest "time + penalty for problems" among routes that are not much slower than the quickest
    ok = [r for r in routes if r["duration_min"] <= fastest["duration_min"] * 1.3 + 3]
    best = min(ok, key=lambda r: r["duration_min"] * 60 + ISSUE_PENALTY_S * r["issues"]["issue_score"])
    worse_exists = any(r["issues"]["issue_score"] > fewest["issues"]["issue_score"] for r in routes)
    for r in routes:
        r["tags"] = [t for t, cond in (("quickest", r is fastest), ("fewest_problems", r is fewest and worse_exists), ("recommended", r is best)) if cond]
        r["vs_quickest"] = _compare_text(r, fastest)
    if best is fastest:
        why = (f"Route {best['id']} is recommended: it is the quickest and has the fewest reported problems." if fewest is fastest else
               f"Route {best['id']} is recommended: no alternative saves enough reported problems to be worth the extra time.")
    else:
        why = f"Route {best['id']} is recommended. {_compare_text(best, fastest)}"
    notes = ["Problem spots are citizen reports, some grouped as clusters. They are not confirmed faults, and a route with no reports is not guaranteed to be smooth.",
             "Times are estimates without live traffic." if used == "osrm" else
             "Times are rough estimates from assumed average speeds per road class, from the roads loaded in this system (one-way streets are not modelled)."]
    if used == "local" and provider == "auto":
        notes.append("The online routing service could not be reached, so these routes use the approximate local road map. " + "; ".join(problems))
    if any(r["issues"]["includes_sample_data"] for r in routes):
        notes.append("Some problem spots on these routes are SAMPLE (synthetic demonstration) reports.")
    if len(routes) < max_routes:
        notes.append(f"Only {_plural(len(routes), 'clearly different route')} could be found between these points.")
    return {"provider": used, "start": {"lat": start[0], "lon": start[1]}, "end": {"lat": end[0], "lon": end[1]},
            "buffer_m": ROUTE_BUFFER_M, "recommended": best["id"], "recommendation": why, "routes": routes, "notes": notes}
