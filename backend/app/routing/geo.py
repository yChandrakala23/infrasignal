"""Small geometry helpers for routes. Routes are lists of (lat, lon); all distances are metres on the ground."""
import math
from shapely.geometry import LineString, Point

EARTH_R = 6371008.8


def haversine_m(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(h))


def path_length_m(coords):
    return sum(haversine_m(a, b) for a, b in zip(coords, coords[1:]))


class Local:
    """Equirectangular projection around a reference point: good to well under a metre over a city."""
    def __init__(self, lat0, lon0):
        self.lat0, self.lon0 = lat0, lon0
        self.kx = 111320.0 * math.cos(math.radians(lat0))
        self.ky = 110540.0

    def xy(self, lat, lon):
        return ((lon - self.lon0) * self.kx, (lat - self.lat0) * self.ky)

    def latlon(self, x, y):
        return (self.lat0 + y / self.ky, self.lon0 + x / self.kx)

    def line(self, coords):
        pts = [self.xy(a, b) for a, b in coords]
        return LineString(pts if len(pts) > 1 else pts * 2)


def centre(coords):
    return (sum(c[0] for c in coords) / len(coords), sum(c[1] for c in coords) / len(coords))


def bbox(coords, pad_m=0.0):
    lats, lons = [c[0] for c in coords], [c[1] for c in coords]
    lat0 = (min(lats) + max(lats)) / 2
    dlat = pad_m / 110540.0
    dlon = pad_m / (111320.0 * math.cos(math.radians(lat0)))
    return min(lats) - dlat, max(lats) + dlat, min(lons) - dlon, max(lons) + dlon


def point_to_route(route_coords, points):
    """For each (lat, lon) point -> (distance_m to the route line, metres along the route to the nearest point)."""
    if not points:
        return []
    loc = Local(*centre(route_coords))
    line = loc.line(route_coords)
    out = []
    for lat, lon in points:
        p = Point(*loc.xy(lat, lon))
        out.append((line.distance(p), line.project(p)))
    return out


def simplify(coords, tol_m=2.0, max_points=2500):
    """Drop points closer than tol_m to the line through their neighbours (Douglas-Peucker). Keeps the endpoints."""
    if len(coords) <= 2:
        return list(coords)
    loc = Local(*centre(coords))
    line = loc.line(coords)
    tol = tol_m
    while True:
        s = line.simplify(tol, preserve_topology=False)
        if len(s.coords) <= max_points:
            break
        tol *= 2
    return [loc.latlon(x, y) for x, y in s.coords]


def shared_fraction(a_coords, b_coords, within_m=25.0, step_m=40.0):
    """Share of route A (by length) that lies within within_m of route B."""
    loc = Local(*centre(a_coords + b_coords))
    la, lb = loc.line(a_coords), loc.line(b_coords)
    n = max(2, int(la.length // step_m))
    close = sum(1 for i in range(n + 1) if la.interpolate(la.length * i / n).distance(lb) <= within_m)
    return close / (n + 1)


def backtrack_ratio(coords, step_m=50.0, near_m=15.0, min_gap_m=500.0):
    """How much of a route doubles back over itself (a via-point detour that goes there and returns the same way)."""
    loc = Local(*centre(coords))
    line = loc.line(coords)
    if line.length < 2 * min_gap_m:
        return 0.0
    n = int(line.length // step_m)
    pts = [line.interpolate(i * step_m) for i in range(n + 1)]
    gap = int(min_gap_m // step_m)
    bad = 0
    for i, p in enumerate(pts):
        for j in range(0, i - gap):
            if p.distance(pts[j]) <= near_m:
                bad += 1; break
    return bad / len(pts)
