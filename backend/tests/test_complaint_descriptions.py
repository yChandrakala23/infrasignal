"""Real complaint text: PII masking, attach-by-ID import, idempotence, evaluation on weak labels."""
from app.db import SessionLocal
from app import models as m
from app.textmask import mask_pii
from scripts.import_complaint_descriptions import run
from scripts.evaluate_real_complaint_text import evaluate, render


def test_mask_pii_masks_phones_and_emails_but_not_short_numbers():
    t, n = mask_pii("call 9876543210 or +91 98765-43210, mail me@x.in; ward 150, pincode 560037, house 12/3")
    assert n == 3 and "[phone]" in t and "[email]" in t
    assert "9876543210" not in t and "me@x.in" not in t
    assert "ward 150" in t and "560037" in t and "12/3" in t


def _write(tmp_path, rows):
    p = tmp_path / "d.csv"
    head = "Complaint ID,Category,Sub Category,Grievance Date,Ward Name,Description,Grievance Status\n"
    p.write_text(head + "\n".join(rows) + "\n", encoding="utf-8-sig")
    return str(p)


def test_descriptions_attach_by_id_without_creating_records_and_are_idempotent(client, tmp_path):
    db = SessionLocal()
    db.add_all([m.ExternalIssue(source="sahaaya", external_id="9001", category="Road Maintenance(Engg)", ward_name="Hoodi", status="Closed"),
                m.ExternalIssue(source="sahaaya", external_id="9002", category="Electrical", ward_name="Ejipura", status="Closed")])
    db.commit()
    before = db.query(m.ExternalIssue).count()
    path = _write(tmp_path, [
        '9001,Road Maintenance(Engg),Potholes,2020-01-01,Hoodi,"Road is full of potholes. Call 9876543210",Closed',
        '9002,Electrical,Street light,2020-01-02,Wrong Ward,Street light not working,Closed',
        '7777,Electrical,x,2020-01-03,Hoodi,Not in the database,Closed',
        '9001,Road Maintenance(Engg),Potholes,2020-01-01,Hoodi,duplicate id row,Closed',
        '9003,Electrical,x,2020-01-03,Hoodi,   ,Closed'])
    s = run(path, db=db)
    assert s["attached"] == 2 and s["not_in_database"] == 1 and s["duplicate_ids"] == 1 and s["empty"] == 1
    assert s["ward_mismatch"] == 1 and s["rows_with_masking"] == 1 and s["masked_items"] == 1
    assert db.query(m.ExternalIssue).count() == before                       # nothing created
    x = db.query(m.ExternalIssue).filter_by(external_id="9001").one()
    assert x.description == "Road is full of potholes. Call [phone]"
    s2 = run(path, db=db)
    assert s2["attached"] == 0 and s2["unchanged"] == 2                      # idempotent
    dry = run(path, dry_run=True, db=db)
    assert dry["attached"] == 0


def test_real_text_evaluation_reports_weak_label_agreement_not_accuracy(client):
    db = SessionLocal()
    db.add_all([m.ExternalIssue(source="sahaaya", external_id="9101", category="Road Maintenance(Engg)", description="There is a big pothole on the road near the bus stop"),
                m.ExternalIssue(source="sahaaya", external_id="9102", category="Solid Waste (Garbage) Related", description="Garbage is not collected for three days")])
    db.commit()
    r = evaluate(db)
    assert r["n"]["road"] >= 1 and r["n"]["other_categories"] >= 1
    txt = render(r)
    assert "weak-label" in txt and "not accuracy" in txt
