"""Turning what a person types into a place.

Order of lookup for a typed place:
  1. "12.97, 77.59" style coordinates are used as given.
  2. Roads and wards already in this database (works offline, always private).
  3. Nominatim (OpenStreetMap search), only if ONLINE_GEOCODING is not "0". This sends the typed text, and nothing
     else, to the Nominatim server. The public server asks for at most 1 request per second and an identifying
     User-Agent; both are enforced here. Results outside the Bengaluru area are dropped.
"""
import json, os, re, threading, time
from dataclasses import dataclass, asdict
import httpx
from shapely.geometry import shape
from .. import models as m
from ..deps import BBOX
from ..textnorm import norm_road_name

_LATLON = re.compile(r"^\s*(-?\d{1,3}(?:\.\d+)?)\s*[, ]\s*(-?\d{1,3}(?:\.\d+)?)\s*$")


class GeocodeError(Exception):
    pass


@dataclass
class Place:
    label: str
    lat: float
    lon: float
    kind: str       # coordinates | road | ward | osm
    source: str     # typed | database | nominatim

    def dict(self):
        return asdict(self)


def inside(lat, lon):
    return BBOX[0] <= lat <= BBOX[1] and BBOX[2] <= lon <= BBOX[3]


def parse_latlon(q):
    mt = _LATLON.match(q or "")
    if not mt:
        return None
    a, b = float(mt.group(1)), float(mt.group(2))
    if not inside(a, b):
        return None
    return Place(f"{a:.5f}, {b:.5f}", a, b, "coordinates", "typed")


def local_search(db, q, limit=5):
    qn = norm_road_name(q)
    out = []
    if len(qn) >= 3:
        rows = db.query(m.Road).filter(m.Road.name_norm.isnot(None), m.Road.name_norm.like(f"%{qn}%")).limit(40).all()
        rows.sort(key=lambda r: (r.name_norm != qn, not r.name_norm.startswith(qn), len(r.name_norm)))
        for r in rows[:limit]:
            seg = (db.query(m.RoadSegment).filter_by(road_id=r.id).order_by(m.RoadSegment.seq).all() or [None])
            mid = seg[len(seg) // 2]
            lat, lon = (mid.mid_lat, mid.mid_lon) if mid else (r.centroid_lat, r.centroid_lon)
            if lat is not None and inside(lat, lon):
                out.append(Place(f"{r.name} (road)", lat, lon, "road", "database"))
        for w in db.query(m.Ward).filter(m.Ward.name.ilike(f"%{q.strip()}%"), m.Ward.geojson.isnot(None)).limit(3):
            try:
                c = shape(json.loads(w.geojson)).representative_point()
                out.append(Place(f"{w.name} (ward {w.number})", c.y, c.x, "ward", "database"))
            except Exception:
                pass
    return out[:limit]


class Nominatim:
    _lock = threading.Lock()
    _last = 0.0
    _cache: dict = {}

    def __init__(self, base_url=None, client: httpx.Client | None = None, user_agent=None, min_interval=None):
        self.base = (base_url or os.getenv("NOMINATIM_URL") or "https://nominatim.openstreetmap.org").rstrip("/")
        ua = user_agent or os.getenv("NOMINATIM_USER_AGENT") or "InfraSignal-student-project/0.7 (set NOMINATIM_USER_AGENT with a contact address)"
        self.client = client or httpx.Client(timeout=float(os.getenv("NOMINATIM_TIMEOUT_S", 6)), headers={"User-Agent": ua})
        self.min_interval = float(os.getenv("NOMINATIM_MIN_INTERVAL_S", 1.0)) if min_interval is None else min_interval

    def search(self, q, limit=5):
        key = q.strip().lower()
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < 3600:
            return hit[1]
        with self._lock:                      # one request per second, process wide
            wait = self.min_interval - (time.time() - Nominatim._last)
            if wait > 0:
                time.sleep(wait)
            Nominatim._last = time.time()
            try:
                r = self.client.get(f"{self.base}/search", params={"q": q, "format": "jsonv2", "limit": limit, "countrycodes": "in",
                                                                  "viewbox": f"{BBOX[2]},{BBOX[1]},{BBOX[3]},{BBOX[0]}", "bounded": 1})
                r.raise_for_status()
                rows = r.json()
            except (httpx.HTTPError, ValueError) as e:
                raise GeocodeError(f"The online place search is not reachable ({type(e).__name__}).") from e
        out = []
        for x in rows:
            try:
                lat, lon = float(x["lat"]), float(x["lon"])
            except (KeyError, ValueError, TypeError):
                continue
            if inside(lat, lon):
                label = ", ".join(str(x.get("display_name", "")).split(",")[:3]).strip() or q
                out.append(Place(label, lat, lon, "osm", "nominatim"))
        if len(self._cache) > 500:
            self._cache.clear()
        self._cache[key] = (time.time(), out)
        return out


def online_enabled():
    return os.getenv("ONLINE_GEOCODING", "1") != "0"


def search(db, q, nominatim: Nominatim | None = None, limit=6):
    """-> {"places": [Place dict], "notes": [str]}. Never raises for 'no match': the list is just empty."""
    q = (q or "").strip()
    if len(q) < 2:
        return {"places": [], "notes": []}
    p = parse_latlon(q)
    if p:
        return {"places": [p.dict()], "notes": []}
    places, notes = [x for x in local_search(db, q, limit)], []
    if online_enabled() and len(places) < 3:
        try:
            for x in (nominatim or Nominatim()).search(q, limit):
                if not any(abs(x.lat - y.lat) < 1e-4 and abs(x.lon - y.lon) < 1e-4 for y in places):
                    places.append(x)
        except GeocodeError as e:
            notes.append(str(e) + " Only roads and wards stored in InfraSignal could be searched. You can also tap the map to set the point.")
    return {"places": [x.dict() for x in places[:limit]], "notes": notes}
