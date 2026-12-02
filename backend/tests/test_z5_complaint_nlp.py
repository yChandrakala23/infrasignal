"""Complaint text classification: data hygiene, honest measured performance, API behaviour, staff correction, migration."""
import collections, pytest
from conftest import login
from app import complaint_nlp as nlp, complaint_eval as ev

JOURNEY = {"lat": 12.9716, "lon": 77.5946}


# ---------------------------------------------------------------- data
def test_labels_and_sizes():
    tx, ty = nlp.load_train(); sx, sy, _ = nlp.load_test()
    assert set(ty) == set(nlp.LABELS) and set(sy) == set(nlp.LABELS)
    for lab in nlp.ROAD_LABELS:
        assert collections.Counter(ty)[lab] >= 30, lab
        assert collections.Counter(sy)[lab] >= 20, lab
    assert len(sx) >= 120


def test_train_and_test_do_not_overlap():
    tx, _ = nlp.load_train(); sx, _, _ = nlp.load_test()
    lk = ev.leakage(tx, sx)
    assert lk["exact_duplicates"] == 0
    assert lk["near_duplicates_cosine_0_8"] == 0
    assert len({nlp.normalise(t) for t in tx}) == len(tx), "duplicate training examples"


# ---------------------------------------------------------------- measured performance (floors are set below the measured values)
@pytest.fixture(scope="module")
def result():
    return ev.evaluate()


def test_beats_baselines_on_held_out_set(result):
    t = result["test"]
    assert t["accuracy"] >= 0.85
    assert t["macro_f1"] >= 0.85
    assert t["accuracy"] > result["baselines"]["keyword_rules"]["accuracy"] + 0.05
    assert t["accuracy"] > result["baselines"]["majority_class"]["accuracy"] + 0.5


def test_every_category_works(result):
    for lab in nlp.LABELS:
        assert result["test"]["per_class"][lab]["recall"] >= 0.75, lab
        assert result["test"]["per_class"][lab]["precision"] >= 0.75, lab


def test_abstention_trades_coverage_for_accuracy(result):
    lv = result["live_behaviour"]
    assert lv["accuracy_on_accepted"] >= result["test"]["accuracy"] - 0.02
    assert 0.4 <= lv["coverage"] < 1.0, "the model must send some complaints to a person, otherwise it claims to know everything"


def test_refuses_what_it_cannot_read(result):
    p = result["refusal_probes"]
    assert p["empty"]["status"] == "empty"
    assert p["kannada_script"]["status"] == "unsupported_language" and p["kannada_script"]["category"] is None
    assert p["hindi_script"]["status"] == "unsupported_language"
    assert p["gibberish"]["category"] is None


def test_the_five_example_complaints():
    ex = {"There is a huge pothole near the college entrance.": "pothole", "The road is completely flooded after the rain.": "waterlogging",
          "Construction work is blocking two lanes.": "construction_roadwork", "Vehicles cannot pass because of fallen debris.": "road_blockage"}
    for text, want in ex.items():   # these four are in the training data on purpose (they are the brief's own examples); see test above for generalisation
        r = nlp.classify(text)
        assert r["category"] == want, (text, r)


def test_training_is_deterministic():
    a = nlp.classify("Deep hole in the road near the signal, bikes fall")
    nlp.reset()
    b = nlp.classify("Deep hole in the road near the signal, bikes fall")
    assert a["scores"] == b["scores"]


# ---------------------------------------------------------------- API
def test_classify_endpoint(client):
    r = client.post("/api/public/classify", data={"text": "huge pothole near the bus stop"})
    assert r.status_code == 200 and r.json()["category"] == "pothole"
    assert r.json()["status"] == "confident" and 0 < r.json()["confidence"] <= 1
    r = client.post("/api/public/classify", data={"text": "ರಸ್ತೆಯಲ್ಲಿ ದೊಡ್ಡ ಗುಂಡಿ ಇದೆ"})
    assert r.json()["status"] == "unsupported_language" and r.json()["category"] is None
    assert client.post("/api/public/classify", data={"text": "x" * 1001}).status_code == 422
    info = client.get("/api/public/classifier").json()
    assert info["classes"] == nlp.LABELS and "not collected from real" in info["caveat"]


def test_classify_rate_limit(client, monkeypatch):
    from app.ratelimit import classify_limiter
    classify_limiter.reset(); monkeypatch.setenv("CLASSIFY_RATE_PER_MINUTE", "3")
    codes = [client.post("/api/public/classify", data={"text": "pothole on the road"}).status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[3:] == [429, 429]
    classify_limiter.reset()


def _submit(client, **kw):
    d = {"category": "auto", "lat": 12.9716, "lon": 77.5946, **kw}
    return client.post("/api/reports", data=d)


def test_report_sorted_automatically(client):
    r = _submit(client, description="The road is completely flooded after the rain.")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["category"] == "waterlogging" and j["category_source"] == "ai_auto" and j["ai"]["status"] == "confident"


def test_uncertain_report_goes_to_a_person_not_lost(client, authority):
    r = _submit(client, description="Something is wrong near the thing by the other thing here")
    assert r.status_code == 200
    j = r.json()
    assert j["category_source"] == "needs_review" and j["category"] == "other"
    q = client.get("/api/authority/reports", params={"review": "needs_review"}, headers=authority).json()
    assert any(x["ref"] == j["ref"] for x in q["items"])


def test_auto_needs_text_and_unknown_category_rejected(client):
    assert _submit(client, description="").status_code == 422
    assert _submit(client, category="nonsense", description="pothole here").status_code == 422


def test_citizen_choice_is_kept_and_model_is_recorded(client, authority):
    j = _submit(client, category="damaged_road", description="Huge pothole near the college entrance, please fix").json()
    assert j["category"] == "damaged_road" and j["category_source"] == "citizen"
    row = next(x for x in client.get("/api/authority/reports", params={"q": j["ref"]}, headers=authority).json()["items"])
    assert row["category"] == "damaged_road" and row["ai_category"] == "pothole" and row["ai_status"] == "confident"
    d = client.get("/api/authority/reports", params={"review": "ai_disagrees"}, headers=authority).json()
    assert any(x["ref"] == j["ref"] for x in d["items"])


def test_staff_can_correct_category_and_it_is_audited(client, authority, admin):
    j = _submit(client, description="Construction work is blocking two lanes.").json()
    rid = next(x for x in client.get("/api/authority/reports", params={"q": j["ref"]}, headers=authority).json()["items"])["id"]
    assert client.post(f"/api/authority/reports/{rid}/category", data={"category": "pothole"}).status_code == 401
    assert client.post(f"/api/authority/reports/{rid}/category", data={"category": "bogus"}, headers=authority).status_code == 422
    r = client.post(f"/api/authority/reports/{rid}/category", data={"category": "road_blockage", "note": "debris"}, headers=authority)
    assert r.status_code == 200 and r.json()["changed"]
    row = client.get("/api/authority/reports", params={"q": j["ref"]}, headers=authority).json()["items"][0]
    assert row["category"] == "road_blockage" and row["category_source"] == "staff" and row["ai_category"] == "construction_roadwork"
    from app.db import SessionLocal
    from app import models as m
    db = SessionLocal()
    try:
        a = db.query(m.AuditLog).filter_by(action="report_category", entity_id=rid).one()
        assert a.detail["from"] == "construction_roadwork" and a.detail["to"] == "road_blockage" and a.detail["ai_category"] == "construction_roadwork"
    finally:
        db.close()


def test_new_categories_listed_and_clustered(client):
    keys = {c["key"] for c in client.get("/api/public/categories").json()}
    assert {"road_blockage", "construction_roadwork"} <= keys
    from app.clustering import GROUP
    assert GROUP["road_blockage"] != GROUP["pothole"] and GROUP["construction_roadwork"] == GROUP["incomplete_work"]


def test_migration_adds_columns(client):
    from sqlalchemy import inspect
    from app.db import engine
    cols = {c["name"] for c in inspect(engine).get_columns("reports")}
    assert {"ai_category", "ai_confidence", "ai_status", "ai_model", "category_source"} <= cols


def test_evaluation_endpoint_includes_classifier(client, officer):
    e = client.get("/api/gov/evaluation?refresh=true", headers=officer).json()
    assert e["complaint_classifier"]["test"]["accuracy"] >= 0.85
    assert "field" in e["complaint_classifier"]
