"""Smart Route Planner. Everything runs on a synthetic grid city and mocked HTTP; no routing or geocoding server is contacted.
These tests show the logic is right on the data given to it. They do not show how OSRM or Nominatim behave live."""
import json
import httpx, pytest
from routing_helpers import *   # noqa
import routing_helpers as H
from app.db import SessionLocal
from app.routing import geo, geocode as gc, issues as iss, planner
from app.routing.engines import EngineError, GraphEngine, OsrmEngine

O, D = H.pt(2, 0), H.pt(2, 5)       # west end -> east end of the primary road


@pytest.fixture()
def db(client):
    """A fresh grid city for every test, removed afterwards (with any issues the test added)."""
    H.clear_grid(); H.load_grid()
    s = SessionLocal()
    yield s
    s.close()
    H.clear_grid()


def clusters_on_main(sev="high", cat="road_blockage", count=9, j=2.5):
    lat, lon = H.mid_on_row(2, j)
    return H.add_cluster(lat, lon, cat, sev, count)


# ---------------------------------------------------------------- geometry
def test_point_to_route_distance_and_order():
    line = [H.pt(2, j) for j in range(6)]
    near = H.mid_on_row(2, 1.0); off = (H.mid_on_row(2, 3.0)[0] + 0.0009, H.mid_on_row(2, 3.0)[1])   # ~100 m north of the line
    (d1, a1), (d2, a2) = geo.point_to_route(line, [near, off])
    assert d1 < 1 and d2 == pytest.approx(100, abs=4) and a2 > a1


def test_backtrack_and_shared_fraction():
    out = [H.pt(2, j) for j in range(6)]
    assert geo.shared_fraction(out, out) == 1.0
    assert geo.shared_fraction(out, [H.pt(4, j) for j in range(6)]) == 0.0
    assert geo.backtrack_ratio(out) == 0.0
    assert 0.4 < geo.backtrack_ratio(out + out[::-1]) <= 0.55   # there and back: the return half retraces the first


# ---------------------------------------------------------------- offline graph engine
def test_graph_fastest_uses_the_primary_road(db):
    r = GraphEngine(db).alternatives(O, D)[0]
    assert r.distance_m == pytest.approx(geo.haversine_m(O, D), rel=0.02)           # a straight run along row 2
    assert r.duration_s == pytest.approx(r.distance_m / (30 / 3.6), rel=0.05)       # primary = 30 km/h in the engine's table
    assert all(abs(c[0] - O[0]) < 1e-4 for c in r.coords)


def test_graph_without_roads_nearby_says_so(db):
    with pytest.raises(EngineError, match="no mapped road|There is no mapped"):
        GraphEngine(db).alternatives((13.05, 77.40), (13.06, 77.41))


def test_graph_disconnected_network_is_reported_not_faked(client):
    H.clear_grid()
    H.load_grid(H.grid_features(rows=[2], cols=[]), "test-grid-line")                  # one east-west road only
    s = SessionLocal()
    try:
        far_north = H.pt(2, 0)[0] + 0.02
        with pytest.raises(EngineError):
            GraphEngine(s).alternatives((far_north, H.LON0), D)
    finally:
        s.close(); H.clear_grid()


# ---------------------------------------------------------------- issues on the route
def test_issue_matching_distance(db):
    near = H.mid_on_row(2, 1.5); far = (H.mid_on_row(2, 3.5)[0] + 0.0007, H.mid_on_row(2, 3.5)[1])      # ~78 m off
    H.add_cluster(*near, "pothole", "medium", 4)
    H.add_cluster(*far, "pothole", "medium", 4)
    res = planner.plan(db, O, D, engines=[GraphEngine(db)])
    assert [i["category"] for i in res["fastest"]["issues"]] == ["pothole"] and res["fastest"]["issues"][0]["offset_m"] < 5


def test_closed_rejected_and_old_issues_are_ignored(db):
    H.add_cluster(*H.mid_on_row(2, 1.0), "pothole", "high", 9, status="closed")
    H.add_cluster(*H.mid_on_row(2, 2.0), "pothole", "high", 9, days_ago=400)
    H.add_report(*H.mid_on_row(2, 3.0), "pothole", status="repair_reported", ref="TRa")
    H.add_report(*H.mid_on_row(2, 4.0), "pothole", status="rejected", ref="TRb")
    res = planner.plan(db, O, D, engines=[GraphEngine(db)])
    assert res["fastest"]["issues"] == [] and res["alternative"] is None and res["comparison"]["has_issues"] is False
    assert "does not mean the road is in good condition" in res["comparison"]["headline"]


def test_severity_rules():
    assert iss.severity_of("pothole", "high") == "high"
    assert iss.severity_of("pothole", None) == "low"
    assert iss.severity_of("road_blockage", "low") == "medium" and iss.severity_of("road_blockage", "high") == "high"


# ---------------------------------------------------------------- the comparison
def test_alternative_avoids_a_severe_blockage_and_reports_times(db):
    clusters_on_main("high", "road_blockage", 9)
    res = planner.plan(db, O, D, engines=[GraphEngine(db)])
    f, a, c = res["fastest"], res["alternative"], res["comparison"]
    assert f["issue_count"] == 1 and f["issues"][0]["severity"] == "high" and f["issues"][0]["type"].startswith("Road blockage")
    assert a is not None and a["issue_count"] == 0
    assert c["issues_avoided"] == 1 and c["issues_on_alternative"] == 0 and c["recommended"] == "alternative"
    # arithmetic of the comparison is internally consistent
    assert c["travel_time_difference_s"] == a["travel_s"] - f["travel_s"] and c["travel_time_difference_s"] > 0       # slower on the road...
    assert f["assumed_issue_delay_s"] == 900                                                                          # high road blockage = 900 s (documented assumption)
    assert c["time_saved_s"] == f["adjusted_s"] - a["adjusted_s"] > 0                                                  # ...but quicker once the blockage is counted
    assert c["adjusted_time_difference_s"] == -c["time_saved_s"]
    assert "avoids 1 of the 1" in c["headline"] and "saves about" in c["headline"]
    # the alternative really stays clear of the issue
    ix = f["issues"][0]
    assert min(geo.point_to_route([tuple(p) for p in a["geometry"]], [(ix["lat"], ix["lon"])])[0][0], 9999) > 100


def test_minor_issue_does_not_justify_a_long_detour(db):
    H.add_cluster(*H.mid_on_row(2, 2.5), "pothole", "low", 1)
    res = planner.plan(db, O, D, engines=[GraphEngine(db)])
    c = res["comparison"]
    assert res["fastest"]["issue_count"] == 1
    if res["alternative"]:                       # a detour may be listed, but it must not be recommended for one small pothole
        assert c["recommended"] == "fastest" and c["time_saved_s"] < 0 and "more" in c["headline"]


def test_no_alternative_when_there_is_no_other_road(client):
    H.clear_grid()
    H.load_grid(H.grid_features(rows=[2], cols=[]), "test-grid-line")
    s = SessionLocal()
    try:
        H.add_cluster(*H.mid_on_row(2, 2.5), "waterlogging", "high", 9)
        res = planner.plan(s, O, D, engines=[GraphEngine(s)])
        assert res["alternative"] is None and res["comparison"]["alternative_found"] is False
        assert "No better alternative" in res["comparison"]["headline"]
        assert res["fastest"]["issue_count"] == 1
    finally:
        s.close(); H.clear_grid()


def test_inputs_validated(db):
    with pytest.raises(planner.PlanError, match="same place"):
        planner.plan(db, O, O, engines=[GraphEngine(db)])
    with pytest.raises(planner.PlanError, match="km"):
        planner.plan(db, (12.8, 77.4), (13.2, 77.8), engines=[GraphEngine(db)])


# ---------------------------------------------------------------- OSRM (mocked transport)
def osrm_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _geojson(coords, dur):
    return {"geometry": {"type": "LineString", "coordinates": [[lon, lat] for lat, lon in coords]}, "distance": geo.path_length_m(coords), "duration": dur}


def osrm_handler(calls):
    row2 = [H.pt(2, j) for j in range(6)]
    row3 = [H.pt(2, 0), H.pt(3, 0)] + [H.pt(3, j) for j in range(1, 6)] + [H.pt(2, 5)]
    detour = [H.pt(2, 0), H.pt(1, 0)] + [H.pt(1, j) for j in range(1, 6)] + [H.pt(2, 5)]
    def handler(req: httpx.Request):
        calls.append(str(req.url))
        n = len(req.url.path.split("/")[-1].split(";"))
        if n == 2 and req.url.params["alternatives"] == "true":
            return httpx.Response(200, json={"code": "Ok", "routes": [_geojson(row2, 330), _geojson(row3, 420)]})
        return httpx.Response(200, json={"code": "Ok", "routes": [_geojson(detour, 400)]})
    return handler


def test_osrm_parses_routes_and_planner_picks_alternative(db):
    calls = []
    eng = OsrmEngine("http://osrm.test", osrm_client(osrm_handler(calls)))
    clusters_on_main("high", "construction_roadwork", 8)
    res = planner.plan(db, O, D, engines=[eng])
    assert res["engine"]["used"] == "osrm" and res["fastest"]["travel_s"] == 330
    assert res["alternative"]["travel_s"] in (420, 400) and res["alternative"]["issue_count"] == 0
    assert res["comparison"]["travel_time_difference_s"] > 0
    first = calls[0]
    assert "/route/v1/driving/" in first and "geometries=geojson" in first and "alternatives=true" in first
    assert any(len(c.split("/driving/")[1].split("?")[0].split(";")) == 3 for c in calls), "a via-point request was expected"


def test_osrm_errors_become_clear_messages():
    for resp, text in [(httpx.Response(200, json={"code": "NoRoute", "routes": []}), "No drivable route"),
                       (httpx.Response(429, json={}), "busy"), (httpx.Response(500, text="oops"), "unreadable")]:
        eng = OsrmEngine("http://osrm.test", osrm_client(lambda req, r=resp: r))
        with pytest.raises(EngineError, match=text):
            eng.alternatives(O, D)
    def boom(req): raise httpx.ConnectError("no network")
    with pytest.raises(EngineError, match="could not be reached"):
        OsrmEngine("http://osrm.test", osrm_client(boom)).alternatives(O, D)


def test_auto_falls_back_to_graph_when_osrm_is_down(db):
    def boom(req): raise httpx.ConnectError("no network")
    res = planner.plan(db, O, D, engines=[OsrmEngine("http://osrm.test", osrm_client(boom)), GraphEngine(db)])
    assert res["engine"]["used"] == "graph" and res["engine"]["fallbacks"] and "osrm" in res["engine"]["fallbacks"][0]
    assert res["engine"]["knows_one_way_and_turns"] is False


def test_all_engines_failing_gives_503_message(db):
    def boom(req): raise httpx.ConnectError("no network")
    with pytest.raises(planner.PlanError) as e:
        planner.plan(db, O, D, engines=[OsrmEngine("http://osrm.test", osrm_client(boom))])
    assert e.value.status == 503


# ---------------------------------------------------------------- geocoding
def test_geocode_coordinates_and_local_roads(db):
    assert gc.parse_latlon("12.9716, 77.5946").lat == 12.9716
    assert gc.parse_latlon("40.7, -74.0") is None            # outside Bengaluru
    r = gc.search(db, "ring main road")
    assert r["places"] and r["places"][0]["kind"] == "road" and r["places"][0]["source"] == "database"
    assert gc.search(db, "no such place anywhere")["places"] == []


def test_nominatim_mocked(db, monkeypatch):
    seen = {}
    def handler(req):
        seen["ua"] = req.headers["user-agent"]; seen["q"] = req.url.params["q"]; seen["viewbox"] = req.url.params["viewbox"]
        return httpx.Response(200, json=[{"lat": "12.9783", "lon": "77.6408", "display_name": "Indiranagar, Bengaluru, Karnataka, India"},
                                         {"lat": "28.61", "lon": "77.20", "display_name": "Elsewhere, Delhi"}])
    monkeypatch.setenv("ONLINE_GEOCODING", "1")
    nom = gc.Nominatim("http://nominatim.test", httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": "InfraSignal-test"}), min_interval=0)
    gc.Nominatim._cache.clear()
    r = gc.search(db, "Quokka Nagar", nominatim=nom)           # a name no local road or ward matches
    assert [p["source"] for p in r["places"]] == ["nominatim"] and "Indiranagar" in r["places"][0]["label"]     # Delhi result is dropped
    assert seen["ua"] == "InfraSignal-test" and seen["q"] == "Quokka Nagar" and seen["viewbox"].startswith("77.33")


def test_nominatim_failure_degrades_to_a_note(db, monkeypatch):
    monkeypatch.setenv("ONLINE_GEOCODING", "1")
    def boom(req): raise httpx.ConnectError("offline")
    nom = gc.Nominatim("http://nominatim.test", httpx.Client(transport=httpx.MockTransport(boom)), min_interval=0)
    gc.Nominatim._cache.clear()
    r = gc.search(db, "Somewhere Nice", nominatim=nom)
    assert r["places"] == [] and "not reachable" in r["notes"][0]


# ---------------------------------------------------------------- HTTP API
def ll(p): return f"{p[0]:.6f},{p[1]:.6f}"


def test_route_api_end_to_end(client, db):
    clusters_on_main("high", "road_blockage", 9)
    r = client.get("/api/public/route", params={"origin": ll(O), "destination": ll(D), "engine": "graph"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["engine"]["used"] == "graph" and j["fastest"]["issues"] and j["alternative"]["issue_count"] == 0
    assert j["origin"]["source"] == "typed" and j["assumptions"] and "live traffic" in j["assumptions"][0]
    assert {"travel_s", "adjusted_s", "assumed_issue_delay_s", "geometry"} <= set(j["fastest"])


def test_route_api_by_place_name(client, db):
    r = client.get("/api/public/route", params={"origin": "North South Street 0", "destination": "North South Street 5", "engine": "graph"})
    assert r.status_code == 200 and r.json()["origin"]["label"].startswith("North South Street 0")


def test_route_api_errors(client, db):
    assert client.get("/api/public/route", params={"origin": "zzzz nowhere", "destination": ll(D)}).status_code == 404
    assert client.get("/api/public/route", params={"origin": ll(O), "destination": ll(O)}).status_code == 422
    assert client.get("/api/public/route", params={"origin": ll(O), "destination": ll(D), "engine": "magic"}).status_code == 422
    assert client.get("/api/public/route", params={"origin": ll(O)}).status_code == 422


def test_route_rate_limit(client, db, monkeypatch):
    from app.ratelimit import route_limiter
    route_limiter.reset(); monkeypatch.setenv("ROUTE_RATE_PER_MINUTE", "2")
    codes = [client.get("/api/public/route", params={"origin": ll(O), "destination": ll(D), "engine": "graph"}).status_code for _ in range(4)]
    assert codes == [200, 200, 429, 429]
    route_limiter.reset()


def test_geocode_and_status_endpoints(client, db):
    j = client.get("/api/public/geocode", params={"q": "ring main"}).json()
    assert j["places"] and client.get("/api/public/geocode", params={"q": "x"}).status_code == 422
    s = client.get("/api/public/route/status").json()
    assert s["engines"][0]["engine"] == "graph" and s["online_place_search"] is False
    assert client.get("/route").status_code == 200
