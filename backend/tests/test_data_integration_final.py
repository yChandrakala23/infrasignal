"""Tests for the final data integration: per-regime ward assignment, KGIS loading, ward summaries, older work-order verification,
and that real complaint text is never served publicly."""
import csv, gzip, io, json, os
from datetime import datetime
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND = os.path.dirname(os.path.dirname(__file__))


def _poly(x0, y0, x1, y1):
    return json.dumps({"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]})


@pytest.fixture()
def iso_db():
    """A private empty database (does not touch the shared test database)."""
    from app import models as m, spatial
    from app.db import Base
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    spatial._regimes_cache.clear(); spatial._ward_cache.clear()
    yield db, m
    db.close(); spatial._regimes_cache.clear(); spatial._ward_cache.clear()


def _seg(m, db, road, seq, x0, y0, x1, y1, mid=None):
    g = {"type": "LineString", "coordinates": [[x0, y0], [x1, y1]]}
    s = m.RoadSegment(road_id=road.id, seq=seq, length_m=100, geojson=json.dumps(g), mid_lat=mid[1] if mid else (y0 + y1) / 2, mid_lon=mid[0] if mid else (x0 + x1) / 2,
                      minx=min(x0, x1), miny=min(y0, y1), maxx=max(x0, x1), maxy=max(y0, y1))
    db.add(s); db.flush(); return s


def test_segment_gets_a_ward_under_every_map_and_numbers_differ(iso_db):
    db, m = iso_db
    from app.ward_assign import assign_segment_wards
    # 198-map: ward "7" is the left half; 243-map: the same ground is ward "31". Third map covers only the far east.
    for reg, num, box in (("198", "7", (77.0, 12.0, 77.1, 12.1)), ("198", "8", (77.1, 12.0, 77.2, 12.1)),
                          ("243", "31", (77.0, 12.0, 77.2, 12.1)), ("225", "5", (77.15, 12.0, 77.2, 12.1))):
        db.add(m.Ward(regime=reg, number=num, name=f"W{num}", geojson=_poly(*box)))
    road = m.Road(name="Test Road", name_norm="test road", source="t"); db.add(road); db.flush()
    s = _seg(m, db, road, 1, 77.02, 12.05, 77.04, 12.05)
    far = _seg(m, db, road, 2, 77.5, 12.5, 77.52, 12.5)          # outside every ward
    db.commit()
    res = assign_segment_wards(db)
    got = {(r.segment_id, r.regime): r.number for r in db.query(m.SegmentWard)}
    assert got[(s.id, "198")] == "7" and got[(s.id, "243")] == "31" and got[(s.id, "225")] is None
    assert got[(far.id, "198")] is None and got[(far.id, "243")] is None
    assert res["198"]["none"] == 1 and res["243"]["midpoint"] == 1
    # re-running changes nothing (idempotent) and does not invent a ward for the far segment
    assign_segment_wards(db)
    assert db.query(m.SegmentWard).count() == 6      # 2 segments x 3 maps


def test_segment_on_a_gap_is_decided_by_sampling_only_if_mostly_inside(iso_db):
    db, m = iso_db
    from app.ward_assign import assign_segment_wards
    db.add(m.Ward(regime="198", number="1", name="A", geojson=_poly(77.0, 12.0, 77.1, 12.1)))
    road = m.Road(name="R", name_norm="r", source="t"); db.add(road); db.flush()
    # the stored midpoint lies in a gap of the published map, but the line itself runs inside ward A -> decided by sampling
    mostly = _seg(m, db, road, 1, 77.0950, 12.05, 77.1000, 12.05, mid=(77.1005, 12.05))
    # same gap midpoint, but only a sliver of the line touches ward A -> must stay unassigned
    barely = _seg(m, db, road, 2, 77.0999, 12.06, 77.1200, 12.06, mid=(77.1100, 12.06))
    db.commit()
    assign_segment_wards(db, regimes=["198"])
    rows = {r.segment_id: r for r in db.query(m.SegmentWard)}
    assert rows[mostly.id].number == "1" and rows[mostly.id].method == "sampled"
    assert rows[barely.id].number is None


def test_primary_ward_is_filled_only_when_missing(iso_db):
    db, m = iso_db
    from app.ward_assign import assign_segment_wards
    db.add(m.Ward(regime="243", number="31", name="X", geojson=_poly(77.0, 12.0, 77.2, 12.1)))
    road = m.Road(name="R", name_norm="r", source="t"); db.add(road); db.flush()
    s = _seg(m, db, road, 1, 77.02, 12.05, 77.04, 12.05); db.commit()
    assert s.ward_number is None
    assign_segment_wards(db)
    db.refresh(s)
    assert (s.ward_regime, s.ward_number) == ("243", "31")


def test_kgis_file_is_shipped_complete():
    p = os.path.join(BACKEND, "data", "external", "kgis_centrelines.geojson.gz")
    feats = json.load(gzip.open(p, "rt", encoding="utf-8"))["features"]
    assert len(feats) == 101092
    assert sum(1 for f in feats if f["properties"].get("name")) == 1043
    assert all(f["geometry"]["type"] == "LineString" for f in feats[:2000])


def test_kgis_loader_skips_lines_already_covered(iso_db):
    db, m = iso_db
    from shapely.geometry import LineString
    from scripts import load_kgis
    geoms = [LineString([(77.0, 12.0), (77.01, 12.0)])]
    from shapely.strtree import STRtree
    tree = STRtree(geoms); tol = 20 / 111000.0
    on_top = LineString([(77.001, 12.00005), (77.009, 12.00005)])      # ~5 m away: covered
    apart = LineString([(77.001, 12.002), (77.009, 12.002)])           # ~220 m away: new road
    assert load_kgis.covered_fraction(on_top, geoms, tree, tol) > 0.95
    assert load_kgis.covered_fraction(apart, geoms, tree, tol) == 0.0
    assert load_kgis.covered_fraction(apart, [], None, tol) == 0.0


def test_ward_summaries_reconcile_to_source_totals(iso_db):
    db, m = iso_db
    from scripts import import_ward_summaries as iws
    for n in range(1, 199):
        db.add(m.Ward(regime="198", number=str(n), name=f"Ward {n}", geojson=None))
    db.commit()
    rep = iws.import_all(db)
    chk = rep["_checks_against_source_grand_total_row"]
    assert set(chk) == {"bbmp_ward_category_spend_A.csv", "bbmp_ward_category_spend_B.csv", "bbmp_ward_category_spend_C.csv"}
    for name, c in chk.items():
        assert abs(c["difference_pct"]) < 0.01, (name, c)                 # stored values add up to the file's own Grand Total row
    assert rep["fix_my_street_ward_summary.csv"]["sum_of_values"] == 16545   # = the Fix My Street rows loaded
    # the constituency file and ward file A describe the same money
    assert round(rep["bbmp_constituency_category_spend_A.csv"]["sum_of_values"]) == round(rep["bbmp_ward_category_spend_A.csv"]["sum_of_values"])
    # no stored row is a "Grand Total" ward
    assert not db.query(m.WardSummary).filter(m.WardSummary.ward_name.ilike("%grand%")).count()
    # untagged rows are flagged and carry no ward number
    u = db.query(m.WardSummary).filter_by(untagged=True).first()
    assert u is not None and u.ward_number is None


def test_ward_summary_endpoint(client):
    from app.db import SessionLocal
    from app import models as m
    db = SessionLocal()
    try:
        db.query(m.WardSummary).filter(m.WardSummary.dataset == "test_ds").delete()
        db.add(m.WardSummary(dataset="test_ds", level="ward", regime="198", ward_number="1", ward_name="X", category="Roads", metric="spend",
                             value=5.0, unit="INR", period_label="period not stated in the source file", source_file="t.csv", untagged=False))
        db.commit()
    finally:
        db.close()
    r = client.get("/api/public/wards/summaries", params={"dataset": "test_ds"})
    assert r.status_code == 200
    j = r.json()
    assert j["rows"][0]["value"] == 5.0 and "not stated" in j["rows"][0]["period"] and "totals" in j["note"].lower()


def test_older_file_regime_is_proven_not_assumed(iso_db):
    db, m = iso_db
    from scripts import import_older_work_orders as ow
    db.add(m.Ward(regime="198", number="112", name="Varthur", geojson=None))
    db.add(m.Ward(regime="243", number="112", name="Hebbal Kempapura", geojson=None))
    rows = [{"Ward": "112", "wodetails": "112-22-000001</a>Road work at Varthur main road", "brnumber": "BR - 1 / 05-May-2022CBR - / Rtgs - 2 / 10-Jun-2022"}
            for _ in range(10)]
    db.commit()
    v = ow.verify(db, rows)
    assert v["regime"] == "198" and v["fiscal_year"] == "2022-23"
    # description names a place that belongs to neither polygon: nothing is proven, so nothing would be imported
    blank = [{"Ward": "112", "wodetails": "112-22-000001</a>Some work", "brnumber": ""} for _ in range(10)]
    assert ow.verify(db, blank)["regime"] is None


def test_real_complaint_text_is_never_served_publicly(client):
    from app.db import SessionLocal
    from app import models as m
    secret = "UNIQUE-REAL-COMPLAINT-TEXT-7731"
    db = SessionLocal()
    try:
        db.add(m.ExternalIssue(source="sahaaya", external_id="PII-TEST-1", category="Road Maintenance(Engg)", subcategory="Potholes",
                               occurred_at=datetime(2024, 1, 2), ward_name="PII Ward", status="Closed", description=secret,
                               source_url="https://smartoneblr.com/NicApplicationStatus.htm"))
        db.add(m.ExternalIssue(source="fix_my_street", external_id="PII-TEST-2", category="Pothole", occurred_at=datetime(2022, 5, 5), ward_name="PII Ward",
                               status="Open", description=secret, lat=12.97, lon=77.59, source_url="https://data.opencity.in/"))
        db.commit()
    finally:
        db.close()
    for path in ("/api/public/external-issues/summary", "/api/public/external-issues/wards", "/api/public/external-issues/map",
                 "/api/public/stats", "/api/public/map", "/api/public/dashcam"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert secret not in r.text, path
