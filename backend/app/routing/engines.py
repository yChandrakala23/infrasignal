"""Routing engines.

Two interchangeable engines return candidate routes between two points:

OsrmEngine   Asks an OSRM server (the open-source routing engine behind many map sites) for the quickest drive and its
             own alternatives. To look for a way round reported issues it also asks for routes that go through a point
             placed 400-800 m to the side of an issue. OSRM knows one-way streets and turn restrictions from OpenStreetMap
             and its travel times come from OSM speed rules: there is NO live traffic.
             Set OSRM_URL to your own server for real use. The default is the free public demo server, which has no
             uptime promise and a fair-use policy.

GraphEngine  Works offline from the road segments stored in this database, with Dijkstra's algorithm. Useful when no
             OSRM server can be reached and for tests. It does NOT know one-way streets, turn restrictions or signals,
             and joins roads that pass within a few metres of each other. Its speeds are fixed guesses per road class.
             Treat its routes as a demonstration, not as navigation.

Neither engine knows about traffic. The planner says so in every answer.
"""
import math, os
from dataclasses import dataclass, field
import httpx
import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra
from scipy.spatial import cKDTree
from shapely.geometry import Point
import json
from .. import models as m, spatial
from . import geo


class EngineError(Exception):
    """The engine could not give a route. The message is safe to show to a citizen."""


@dataclass
class Route:
    coords: list                 # [(lat, lon)]
    distance_m: float
    duration_s: float
    engine: str
    kind: str = "base"           # base | alternative | detour
    meta: dict = field(default_factory=dict)


# ----------------------------------------------------------------------------- OSRM
class OsrmEngine:
    name = "osrm"
    MAX_VIA_REQUESTS = int(os.getenv("OSRM_MAX_VIA_REQUESTS", 6))

    def __init__(self, base_url=None, client: httpx.Client | None = None, timeout=None, profile="driving"):
        self.base = (base_url or os.getenv("OSRM_URL") or "https://router.project-osrm.org").rstrip("/")
        self.profile = profile
        self.client = client or httpx.Client(timeout=timeout or float(os.getenv("OSRM_TIMEOUT_S", 8)),
                                             headers={"User-Agent": os.getenv("ROUTING_USER_AGENT", "InfraSignal-student-project/0.7")})

    @property
    def is_public_demo(self):
        return "router.project-osrm.org" in self.base

    def info(self):
        return {"engine": "osrm", "url": self.base, "public_demo_server": self.is_public_demo,
                "knows_one_way_and_turns": True, "uses_live_traffic": False,
                "note": "Travel times come from OpenStreetMap speed rules, not live traffic." + (" The free public OSRM demo server is used; set OSRM_URL to your own server for real use." if self.is_public_demo else "")}

    def _get(self, points, alternatives):
        coords = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)
        try:
            r = self.client.get(f"{self.base}/route/v1/{self.profile}/{coords}",
                                params={"overview": "full", "geometries": "geojson", "alternatives": "true" if alternatives else "false", "steps": "false"})
        except httpx.HTTPError as e:
            raise EngineError(f"The routing server could not be reached ({type(e).__name__}).") from e
        if r.status_code == 429:
            raise EngineError("The routing server is busy. Please try again in a minute.")
        try:
            data = r.json()
        except ValueError:
            raise EngineError(f"The routing server sent an unreadable answer (HTTP {r.status_code}).")
        code = data.get("code")
        if code == "NoRoute":
            raise EngineError("No drivable route was found between these two places.")
        if code != "Ok" or not data.get("routes"):
            raise EngineError(f"The routing server could not route this trip ({code or 'HTTP ' + str(r.status_code)}).")
        out = []
        for rt in data["routes"]:
            cs = [(lat, lon) for lon, lat in rt["geometry"]["coordinates"]]
            if len(cs) >= 2:
                out.append(Route(cs, float(rt["distance"]), float(rt["duration"]), "osrm"))
        if not out:
            raise EngineError("The routing server returned an empty route.")
        return out

    def alternatives(self, o, d):
        rs = self._get([o, d], True)
        for i, r in enumerate(rs):
            r.kind = "base" if i == 0 else "alternative"
        return rs

    def avoiding(self, o, d, issues, fastest: Route):
        """Routes forced through a point beside the worst issues. Returns (routes, warnings)."""
        loc = geo.Local(*geo.centre(fastest.coords))
        line = loc.line(fastest.coords)
        cands = []
        for dist in (400.0, 800.0):
            for iss in sorted(issues, key=lambda i: -i.points)[:3]:
                x, y = loc.xy(iss.lat, iss.lon)
                s = line.project(Point(x, y))
                a = line.interpolate(max(s - 60, 0)); b = line.interpolate(min(s + 60, line.length))
                tx, ty = b.x - a.x, b.y - a.y
                n = math.hypot(tx, ty) or 1.0
                px, py = -ty / n, tx / n
                for side in (1, -1):
                    cands.append(loc.latlon(x + side * px * dist, y + side * py * dist))
        routes, warns, last_err = [], [], None
        for via in cands[: self.MAX_VIA_REQUESTS]:
            try:
                for r in self._get([o, via, d], False):
                    r.kind = "detour"; r.meta["via"] = via
                    routes.append(r)
            except EngineError as e:
                last_err = str(e)
        if not routes and last_err:
            warns.append("Could not look for routes around the issues: " + last_err)
        return routes, warns


# ----------------------------------------------------------------------------- offline graph
SPEED_KMH = {"motorway": 60, "trunk": 40, "primary": 30, "secondary": 25, "tertiary": 22, "unclassified": 20, "residential": 18,
             "living_street": 10, "service": 12, "road": 20}
DEFAULT_KMH = 20
JUNCTION_KMH = 18


def speed_ms(road_class):
    c = (road_class or "").replace("_link", "")
    kmh = SPEED_KMH.get(c, DEFAULT_KMH) * (0.7 if (road_class or "").endswith("_link") else 1.0)
    return kmh / 3.6


class _Graph:
    pass


class GraphEngine:
    name = "graph"
    MAX_SEGMENTS = int(os.getenv("GRAPH_MAX_SEGMENTS", 60000))
    SNAP_M = float(os.getenv("GRAPH_SNAP_M", 300))
    JUNCTION_M = float(os.getenv("GRAPH_JUNCTION_M", 8))

    def __init__(self, db):
        self.db = db

    def info(self):
        n = self.db.query(m.RoadSegment).count()
        return {"engine": "graph", "road_segments": n, "knows_one_way_and_turns": False, "uses_live_traffic": False,
                "note": "Offline demonstration router built from the road segments in this database. It ignores one-way streets, turn restrictions and signals, "
                        "and its speeds are fixed guesses per road class (for example 30 km/h on primary roads)."}

    def available(self):
        return self.db.query(m.RoadSegment.id).first() is not None

    # -- build
    def _build(self, o, d):
        db = self.db
        pad = max(2500.0, 0.6 * geo.haversine_m(o, d))
        lat0, lat1, lon0, lon1 = geo.bbox([o, d], pad)
        segs = spatial.segments_in_bbox(db, lon0, lat0, lon1, lat1, limit=self.MAX_SEGMENTS)
        if not segs:
            raise EngineError("There are no mapped roads in the database around this trip.")
        classes = dict(db.query(m.Road.id, m.Road.road_class).filter(m.Road.id.in_({s.road_id for s in segs})))
        index, lats, lons, edges = {}, [], [], {}
        def node(lon, lat):
            k = (round(lon, 5), round(lat, 5))
            i = index.get(k)
            if i is None:
                i = index[k] = len(lats); lats.append(lat); lons.append(lon)
            return i
        for s in segs:
            cs = json.loads(s.geojson)["coordinates"]
            v = speed_ms(classes.get(s.road_id))
            prev = node(*cs[0])
            for c in cs[1:]:
                cur = node(*c)
                if cur != prev:
                    ln = geo.haversine_m((lats[prev], lons[prev]), (lats[cur], lons[cur]))
                    key = (min(prev, cur), max(prev, cur))
                    t = ln / v
                    if key not in edges or t < edges[key][1]:
                        edges[key] = (ln, t)
                prev = cur
        g = _Graph()
        g.lat, g.lon = np.array(lats), np.array(lons)
        g.loc = geo.Local(float(g.lat.mean()), float(g.lon.mean()))
        g.x = (g.lon - g.loc.lon0) * g.loc.kx; g.y = (g.lat - g.loc.lat0) * g.loc.ky
        tree = cKDTree(np.column_stack([g.x, g.y]))
        for i, j in tree.query_pairs(self.JUNCTION_M):     # roads that pass within a few metres are treated as joined
            key = (min(i, j), max(i, j))
            if key not in edges:
                ln = float(math.hypot(g.x[i] - g.x[j], g.y[i] - g.y[j]))
                edges[key] = (ln, ln / (JUNCTION_KMH / 3.6))
        keys = list(edges)
        g.eu = np.array([k[0] for k in keys]); g.ev = np.array([k[1] for k in keys])
        g.elen = np.array([edges[k][0] for k in keys]); g.etime = np.array([edges[k][1] for k in keys])
        g.edge_index = {k: n for n, k in enumerate(keys)}
        g.n = len(lats); g.tree = tree
        return g

    def _csr(self, g, weights):
        u = np.concatenate([g.eu, g.ev]); v = np.concatenate([g.ev, g.eu]); w = np.concatenate([weights, weights])
        return csr_matrix((w, (u, v)), shape=(g.n, g.n))

    def _snap(self, g, p, label):
        x, y = g.loc.xy(*p)
        dist, i = g.tree.query([x, y])
        if dist > self.SNAP_M:
            raise EngineError(f"There is no mapped road within {int(self.SNAP_M)} m of the {label}. The road data loaded here does not cover that place.")
        return int(i), float(dist)

    def _path(self, g, pred, src, dst):
        path = [dst]
        while path[-1] != src:
            p = pred[path[-1]]
            if p < 0:
                return None
            path.append(int(p))
        return path[::-1]

    def _route(self, g, path, o, d, d_o, d_d, kind):
        coords = [o] + [(float(g.lat[i]), float(g.lon[i])) for i in path] + [d]
        t = d_o / 5.0 + d_d / 5.0       # short access legs at walking-pace-in-a-vehicle (5 m/s)
        ln = d_o + d_d
        for a, b in zip(path, path[1:]):
            e = g.edge_index[(min(a, b), max(a, b))]
            t += g.etime[e]; ln += g.elen[e]
        return Route(coords, float(ln), float(t), "graph", kind)

    def _prepare(self, o, d):
        key = (round(o[0], 5), round(o[1], 5), round(d[0], 5), round(d[1], 5))
        if getattr(self, "_g", None) is None or self._key != key:
            g = self._build(o, d)
            self._g, self._key = g, key
            g.src, g.d_o = self._snap(g, o, "start")
            g.dst, g.d_d = self._snap(g, d, "destination")
        return self._g

    def alternatives(self, o, d):
        g = self._prepare(o, d)
        if g.src == g.dst:
            raise EngineError("The start and destination are on the same spot of the road network.")
        dist, pred = dijkstra(self._csr(g, g.etime), indices=g.src, return_predecessors=True)
        if not np.isfinite(dist[g.dst]):
            raise EngineError("No connected route exists in the road data loaded here. The offline road graph has gaps; a routing server (OSRM) is needed for this trip.")
        return [self._route(g, self._path(g, pred, g.src, g.dst), o, d, g.d_o, g.d_d, "base")]

    def avoiding(self, o, d, issues, fastest: Route, radius_m=50.0):
        g = self._prepare(o, d)
        ax, ay, bx, by = g.x[g.eu], g.y[g.eu], g.x[g.ev], g.y[g.ev]
        abx, aby = bx - ax, by - ay
        ab2 = np.maximum(abx * abx + aby * aby, 1e-9)
        pen = np.zeros(len(g.eu))
        for iss in issues:
            px, py = g.loc.xy(iss.lat, iss.lon)
            t = np.clip(((px - ax) * abx + (py - ay) * aby) / ab2, 0, 1)
            dist = np.hypot(px - (ax + t * abx), py - (ay + t * aby))
            near = dist <= radius_m
            pen[near] += iss.points
        if not pen.any():
            return [], []
        routes = []
        for per_point in (60.0, 200.0, 800.0):
            w = g.etime + pen * per_point
            dist, pred = dijkstra(self._csr(g, w), indices=g.src, return_predecessors=True)
            if not np.isfinite(dist[g.dst]):
                continue
            r = self._route(g, self._path(g, pred, g.src, g.dst), o, d, g.d_o, g.d_d, "detour")
            r.meta["penalty_s_per_point"] = per_point
            routes.append(r)
        return routes, []


# ----------------------------------------------------------------------------- selection
def configured(db, choice=None):
    """Engines to try, in order. ROUTING_ENGINE = auto (OSRM then offline graph) | osrm | graph."""
    choice = (choice or os.getenv("ROUTING_ENGINE", "auto")).lower()
    if choice == "graph":
        return [GraphEngine(db)]
    if choice == "osrm":
        return [OsrmEngine()]
    return [OsrmEngine(), GraphEngine(db)]
