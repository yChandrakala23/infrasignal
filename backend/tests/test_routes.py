"""Route alternatives: scoring, OSRM handling, local graph fallback and the public endpoint.

Uses its own throw-away SQLite database (a three-road "ladder" network) so it never changes the data other tests rely on.
OSRM is replaced by a fake: the live service is not reachable from the build environment, so the real
server has to be tried once by hand (see docs/ROUTE_PLANNING.md).
"""
import math, tempfile
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import models as m, routing, spatial
from app.db import Base, get_db
from app.roads import import_roads

START, END = (13.10, 77.50), (13.10, 77.56)  # west and east ends of the middle road


def line(lon1, lat1, lon2, lat2, name, cls="secondary"):
    return {"type": "Feature", "properties": {"name": name, "road_class": cls, "source_ref": name},
            "geometry": {"type": "LineString", "coordinates": [[lon1, lat1], [lon2, lat2]]}}


LADDER = [line(77.50, 13.10, 77.56, 13.10, "Middle Road"), line(77.50, 13.105, 77.56, 13.105, "North Road"),
          line(77.50, 13.095, 77.56, 13.095, "South Road"),
          line(77.50, 13.095, 77.50, 13.105, "West Link"),  # crosses Middle Road in the middle of the line: needs noding
          line(77.56, 13.095, 77.56, 13.105, "East Link")]


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///" + tempfile.mktemp(suffix=".db"), connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine, autoflush=False)()
    import_roads(s, LADDER, "TEST_LADDER", is_demo=True, regime=None)
    yield s
    s.close()


def add_cluster(db, lat, lon, n=5, category="pothole", status="auto", demo=False):
    hit = spatial.nearest_segment(db, lat, lon, 60)
    seg = hit[0] if hit else None
    c = m.Cluster(category=category, lat=lat, lon=lon, report_count=n, status=status, public_status="received",
                  road_id=seg.road_id if seg else None, segment_id=seg.id if seg else None)
    db.add(c); db.flush()
    for i in range(n):
        db.add(m.Report(public_ref=f"T{c.id}-{i}", category=category, lat=lat, lon=lon, cluster_id=c.id, is_demo=demo, road_id=c.road_id, segment_id=c.segment_id))
    db.commit()
    return c


def add_report(db, lat, lon, category="pothole", duplicate=False):
    r = m.Report(public_ref=f"S{lat}{lon}{duplicate}", category=category, lat=lat, lon=lon, is_duplicate=duplicate)
    db.add(r); db.commit()
    return r


# ---------------------------------------------------------------- scoring
def test_issue_weight_grows_with_cluster_size_and_is_capped():
    assert routing.issue_weight("pothole") == 3.0
    assert routing.issue_weight("pothole", 5) == 6.0
    assert routing.issue_weight("pothole", 50) == 9.0
    assert routing.issue_weight("footpath") < routing.issue_weight("pothole")


def test_only_issues_near_the_route_line_are_counted(db):
    add_cluster(db, 13.10, 77.53)                    # on the road
    add_report(db, 13.1018, 77.53)                   # ~200 m off the road: outside the 30 m buffer
    add_report(db, 13.10, 77.54, duplicate=True)     # duplicates are never shown or counted
    rej = add_cluster(db, 13.10, 77.52, n=2, status="rejected")  # authority rejected this grouping: its reports show as singles
    issues = routing.load_issues(db, 77.4, 13.0, 77.6, 13.2)
    idx = routing.IssueIndex(issues, *START)
    hits = idx.along([[77.50, 13.10], [77.56, 13.10]])
    assert [(h["kind"], h["count"]) for h in hits if h["kind"] == "cluster"] == [("cluster", 5)]  # the rejected cluster itself is gone
    singles = [h for h in hits if h["kind"] == "report"]
    assert len(singles) == 2 and all(abs(h["lon"] - 77.52) < 1e-9 for h in singles)  # same rule as the public map; 200 m-off and duplicate ones are not here
    cl = next(h for h in hits if h["kind"] == "cluster")
    assert cl["distance_m"] < 5 and 3000 < cl["along_m"] < 3500                      # 77.53 is about half-way along the 6.5 km road
    assert hits == sorted(hits, key=lambda h: h["along_m"])                          # driving order


# ---------------------------------------------------------------- local graph
def test_local_graph_connects_roads_that_cross_and_offers_alternatives(db):
    add_cluster(db, 13.10, 77.53, n=5)  # bad stretch in the middle of the quickest road
    out = routing.plan(db, START, END, 3, "local")
    r = out["routes"]
    assert out["provider"] == "local" and 2 <= len(r) <= 3
    assert [x["id"] for x in r] == list("ABC")[:len(r)]
    assert r[0]["duration_min"] <= r[1]["duration_min"]                         # sorted by time
    assert "quickest" in r[0]["tags"] and r[0]["issues"]["problem_spots"] == 1  # the direct road holds the cluster
    best = next(x for x in r if x["id"] == out["recommended"])
    assert best is not r[0] and best["issues"]["problem_spots"] == 0 and "recommended" in best["tags"]
    assert best["duration_min"] > r[0]["duration_min"] and "fewer" in best["vs_quickest"]
    assert r[0]["issues"]["by_category"] == {"pothole": 5} and r[0]["issues"]["worst"][0]["road"] == "Middle Road"
    assert any("not confirmed faults" in n for n in out["notes"])


def test_without_any_reports_quickest_is_recommended(db):
    out = routing.plan(db, START, END, 3, "local")
    assert out["recommended"] == "A" and all(x["issues"]["problem_spots"] == 0 for x in out["routes"])
    assert out["recommendation"].startswith("Route A is recommended")


def test_sample_data_is_flagged(db):
    add_cluster(db, 13.10, 77.53, demo=True)
    out = routing.plan(db, START, END, 3, "local")
    assert out["routes"][0]["issues"]["includes_sample_data"] and any("SAMPLE" in n for n in out["notes"])


def test_local_graph_refuses_points_far_from_any_road(db):
    with pytest.raises(routing.NoRoute):
        routing.plan(db, (13.20, 77.40), END, 3, "local")


# ---------------------------------------------------------------- OSRM (faked at the HTTP layer)
def _fake_response(url, coords):
    pts = [tuple(float(v) for v in p.split(",")) for p in url.split("/driving/")[1].split(";")]  # (lon, lat)
    d = sum(spatial.haversine_m(a[1], a[0], b[1], b[0]) for a, b in zip(pts, pts[1:]))
    route = {"distance": d, "duration": d / (30 / 3.6), "geometry": {"type": "LineString", "coordinates": [list(p) for p in pts]}}
    return httpx.Response(200, json={"code": "Ok", "routes": [route]}, request=httpx.Request("GET", url))


@pytest.fixture()
def fake_osrm(monkeypatch):
    routing.OsrmProvider._cache.clear()
    calls = []

    def get(url, params=None, **kw):
        calls.append(url)
        return _fake_response(url, params)
    monkeypatch.setattr(routing.httpx, "get", get)
    return calls


def test_osrm_with_one_route_gets_detours_around_the_worst_spot(db, fake_osrm):
    add_cluster(db, 13.10, 77.53, n=5)
    out = routing.plan(db, START, END, 3, "osrm")
    assert out["provider"] == "osrm" and len(out["routes"]) >= 2
    assert len(fake_osrm) <= 1 + routing.MAX_OSRM_VIA_CALLS
    direct, detour = out["routes"][0], out["routes"][1]
    assert direct["via"] is None and direct["issues"]["problem_spots"] == 1
    assert detour["via"] and detour["issues"]["problem_spots"] == 0            # pushed sideways, misses the cluster
    assert detour["duration_min"] > direct["duration_min"]
    assert any("without live traffic" in n for n in out["notes"])


def test_osrm_alternatives_that_are_the_same_road_are_merged(db, monkeypatch):
    routing.OsrmProvider._cache.clear()
    same = {"distance": 6500, "duration": 700, "geometry": {"type": "LineString", "coordinates": [[77.50, 13.10], [77.53, 13.1001], [77.56, 13.10]]}}
    twin = {**same, "duration": 710, "geometry": {"type": "LineString", "coordinates": [[77.50, 13.1002], [77.53, 13.1003], [77.56, 13.1002]]}}
    monkeypatch.setattr(routing.httpx, "get", lambda url, **kw: httpx.Response(200, json={"code": "Ok", "routes": [same, twin]}, request=httpx.Request("GET", url)))
    out = routing.plan(db, START, END, 2, "osrm")
    assert len(out["routes"]) == 1                                                  # the near-identical "alternative" is dropped
    assert any("Only 1 clearly different route" in n for n in out["notes"])


def test_osrm_down_falls_back_to_local_graph_in_auto_mode(db, monkeypatch):
    routing.OsrmProvider._cache.clear()

    def boom(*a, **k):
        raise httpx.ConnectError("no network")
    monkeypatch.setattr(routing.httpx, "get", boom)
    out = routing.plan(db, START, END, 3, "auto")
    assert out["provider"] == "local" and any("could not be reached" in n for n in out["notes"])
    with pytest.raises(routing.RoutingUnavailable):
        routing.plan(db, START, END, 3, "osrm")


# ---------------------------------------------------------------- endpoint
@pytest.fixture()
def api(db, monkeypatch):
    from app.main import app
    app.dependency_overrides[get_db] = lambda: (yield db)
    routing_router = __import__("app.routers.routes", fromlist=["x"])
    routing_router._hits.clear()
    monkeypatch.setenv("ROUTE_RATE_PER_MIN", "3")
    yield TestClient(app)  # no `with`: startup (migrations, seeding) is not needed here
    app.dependency_overrides.pop(get_db, None)


def q(a=START, b=END, **kw):
    return {"from_lat": a[0], "from_lon": a[1], "to_lat": b[0], "to_lon": b[1], **kw}


def test_endpoint_returns_comparison_for_two_pins(api, db):
    add_cluster(db, 13.10, 77.53)
    r = api.get("/api/public/routes", params=q(provider="local"))
    assert r.status_code == 200
    j = r.json()
    assert {"provider", "recommended", "recommendation", "routes", "notes", "buffer_m"} <= set(j)
    for x in j["routes"]:
        assert {"id", "duration_min", "distance_km", "issues", "geometry", "tags", "vs_quickest"} <= set(x)
        assert x["geometry"]["type"] == "LineString" and len(x["geometry"]["coordinates"]) >= 2
        assert "contact" not in str(x)  # nothing private leaves through this endpoint


def test_endpoint_validation(api):
    assert api.get("/api/public/routes", params=q(a=(0, 0))).status_code == 422                        # outside Bengaluru
    assert api.get("/api/public/routes", params=q(b=(13.1001, 77.5001))).status_code == 422            # too close
    assert api.get("/api/public/routes", params=q(max_routes=9)).status_code == 422
    assert api.get("/api/public/routes", params=q(provider="google")).status_code == 422
    assert api.get("/api/public/routes", params={"from_lat": 13.1}).status_code == 422                 # missing parameters
    assert api.get("/api/public/routes", params=q(a=(13.25, 77.40), provider="local")).status_code == 404  # no road near the start


def test_endpoint_service_down_is_503_and_rate_limit_is_429(api, monkeypatch):
    routing.OsrmProvider._cache.clear()
    monkeypatch.setattr(routing.httpx, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")))
    assert api.get("/api/public/routes", params=q(provider="osrm")).status_code == 503
    assert api.get("/api/public/routes", params=q(provider="local")).status_code == 200
    assert api.get("/api/public/routes", params=q(provider="local")).status_code == 200
    assert api.get("/api/public/routes", params=q(provider="local")).status_code == 429


def test_osrm_garbage_geometry_is_a_clean_error_not_a_crash(db, monkeypatch):
    routing.OsrmProvider._cache.clear()
    bad = {"distance": 0.0, "duration": 0.0, "geometry": {"type": "LineString", "coordinates": [[77.59, 12.9]]}}
    monkeypatch.setattr(routing.httpx, "get", lambda url, **kw: httpx.Response(200, json={"code": "Ok", "routes": [bad, {"nope": 1}]}, request=httpx.Request("GET", url)))
    with pytest.raises(routing.RoutingUnavailable):
        routing.plan(db, START, END, 3, "osrm")


def test_osrm_detour_offset_grows_when_a_small_push_snaps_back_to_the_same_road(db, monkeypatch):
    """Real OSRM snaps a via point that is only a few hundred metres off the corridor back onto the same road."""
    routing.OsrmProvider._cache.clear()
    seen = []

    def get(url, params=None, **kw):
        pts = [tuple(float(v) for v in p.split(",")) for p in url.split("/driving/")[1].split(";")]  # (lon, lat)
        if len(pts) == 3:
            seen.append(abs(pts[1][1] - 13.10) * 110540)       # how far (m) the via point is from the direct road
            if seen[-1] < 800:
                pts = [pts[0], pts[2]]                        # snapped back: the same road again
        d = sum(spatial.haversine_m(a[1], a[0], b[1], b[0]) for a, b in zip(pts, pts[1:]))
        route = {"distance": d, "duration": d / (30 / 3.6), "geometry": {"type": "LineString", "coordinates": [list(p) for p in pts]}}
        return httpx.Response(200, json={"code": "Ok", "routes": [route]}, request=httpx.Request("GET", url))
    monkeypatch.setattr(routing.httpx, "get", get)
    out = routing.plan(db, START, END, 3, "osrm")
    assert len(out["routes"]) >= 2 and out["routes"][1]["via"]
    assert min(seen) < 800 <= max(seen)                       # first tries were too small, a wider one worked
    assert len(seen) <= routing.MAX_OSRM_VIA_CALLS
