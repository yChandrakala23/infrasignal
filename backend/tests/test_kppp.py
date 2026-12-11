"""KPPP tenders (export file, data feed) and BOQ spreadsheets attached to tenders, with the BOQ vs estimate check."""
import io, json
import httpx
import openpyxl
import pytest
from app import boq, kppp, models as m

TENDER_NO = "TEST/KPPP/2025-26/RD/WORK_INDENT9001"


def kppp_boq_xlsx(rows, title="Asphalting of Test Road from A to B", formulas=False, extra_sheet=False):
    """A sheet shaped like a KPPP BOQ: tender details above the table, a header, the '1 2 3 ...' column-number row, items, total."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "BoQ1"
    ws.append(["Tender Inviting Authority: Test Division"])
    ws.append([f"Name of Work: {title}"])
    ws.append([f"Tender Number: {TENDER_NO}"])
    ws.append([])
    ws.append(["Sl. No.", "Item Description", "Quantity", "Units", "Estimated Rate", "TOTAL AMOUNT Without Taxes", "TOTAL AMOUNT In Words"])
    ws.append([1, 2, 3, 4, 5, 6, 7])
    first = ws.max_row + 1
    for no, desc, qty, unit, rate, amt in rows:
        r = ws.max_row + 1
        ws.append([no, desc, qty, unit, rate, f"=C{r}*E{r}" if formulas else amt, "words"])
    last = ws.max_row
    ws.append(["", "Total", "", "", "", f"=SUM(F{first}:F{last})" if formulas else sum(x[5] for x in rows), ""])
    if extra_sheet:
        wb.create_sheet("Notes").append(["General conditions apply"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


ROWS = [(1, "Milling of existing bituminous surface", 1200, "sqm", 85.5, 102600),
        (2, "Bituminous concrete 40 mm", 1200, "sqm", 410, 492000),
        (3, "Road marking with thermoplastic paint", 300, "sqm", 650, 195000)]


def write(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


# ----------------------------------------------------------------------------- BOQ spreadsheets
def test_kppp_boq_sheet_is_read_exactly(tmp_path):
    res = boq.extract_boq(write(tmp_path, "boq.xlsx", kppp_boq_xlsx(ROWS, extra_sheet=True)))
    s = boq.validate(res["items"])
    items = [i for i in res["items"] if i["row_kind"] == "item"]
    assert [i["item_no"] for i in items] == ["1", "2", "3"]          # the "1 2 3 4 5 6 7" column-number row is not an item
    assert items[0]["unit_rate"] == 85.5 and items[0]["unit"] == "sqm" and items[0]["total_amount"] == 102600
    assert all(i["check_status"] == "ok" for i in items)
    assert s["printed_total"] == 789600 and s["sum_of_item_amounts"] == 789600 and s["total_mismatches"] == 0
    assert res["sheets"] == ["BoQ1", "Notes"] and res["strategies"] == {1: "excel_sheet"} and not res["warnings"]


def test_boq_sheet_mismatch_is_flagged_not_corrected(tmp_path):
    rows = ROWS[:2] + [(3, "Road marking", 300, "sqm", 650, 200000)]
    res = boq.extract_boq(write(tmp_path, "boq.xlsx", kppp_boq_xlsx(rows)))
    boq.validate(res["items"])
    bad = [i for i in res["items"] if i["check_status"] == "mismatch"]
    assert [b["item_no"] for b in bad if b["row_kind"] == "item"] == ["3"]
    assert bad[0]["total_amount"] == 200000 and bad[0]["calc_total"] == 195000


def test_uncomputed_formulas_are_reported(tmp_path):
    res = boq.extract_boq(write(tmp_path, "boq.xlsx", kppp_boq_xlsx(ROWS, formulas=True)))
    assert any("formulas" in w for w in res["warnings"])
    assert all(i["total_amount"] is None for i in res["items"] if i["row_kind"] == "item")


def test_rate_and_words_headers():
    assert boq.classify_header("Estimated Rate") == "unit_rate"
    assert boq.classify_header("TOTAL AMOUNT In Words") is None
    assert boq.classify_header("TOTAL AMOUNT Without Taxes") == "total"


# ----------------------------------------------------------------------------- feed parsing
def test_feed_records_from_camel_case_json():
    payload = {"data": {"content": [{"tenderNumber": "X/1", "tenderTitle": "Asphalting of Test Road", "ecv": 500000,
                                     "deptName": {"name": "Roads"}, "tenderCategory": "WORKS"}]}}
    recs = kppp.records_from_payload(payload)
    assert recs == [{"tender number": "X/1", "tender title": "Asphalting of Test Road", "ecv": 500000, "dept name name": "Roads",
                     "tender category": "WORKS"}]
    with pytest.raises(ValueError):
        kppp.records_from_payload({"nothing": 1})
    assert kppp.records_from_payload({"a": {"b": [{"x": 1}]}}, "a.b") == [{"x": 1}]


def test_feed_refuses_a_web_page():
    with pytest.raises(ValueError, match="CAPTCHA"):
        kppp.parse_feed_bytes(b"<!DOCTYPE html><html><body>Enter the captcha</body></html>")


# ----------------------------------------------------------------------------- API
KPPP_EXPORT = (
    "Karnataka Public Procurement Portal - Search Results\n"
    "Sl. No.,Department Name,Tender Number,Tender Title,Tender Category,ECV,NIT Published Date,Bid Submission End Date,Tender Status\n"
    f"1,Test Division Roads,{TENDER_NO},Asphalting of Test Road from A to B,WORKS,\"7,90,000\",03/04/2025,24/04/2025,Published\n"
    "2,Test Division Roads,TEST/KPPP/2025-26/RD/WORK_INDENT9002,Supply of bitumen emulsion,GOODS,\"12,00,000\",05/04/2025,26/04/2025,Published\n"
)


@pytest.fixture(scope="module")
def imported(client, officer):
    r = client.post("/api/gov/kppp/import", headers=officer, files={"file": ("kppp_search.csv", KPPP_EXPORT.encode(), "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()


def _tender(client, officer, number):
    r = client.get("/api/gov/kppp/tenders", headers=officer, params={"q": number})
    assert r.status_code == 200, r.text
    return next(t for t in r.json()["items"] if t["tender_id"] == number)


def test_export_import_reads_kppp_columns(client, officer, imported):
    assert imported["ok"] == 2 and imported["failed"] == 0
    assert imported["column_map"]["estimated_value"] == "ECV" and imported["column_map"]["closing_date"] == "Bid Submission End Date"
    t = _tender(client, officer, TENDER_NO)
    assert t["estimated_value"] == 790000 and t["department"] == "Test Division Roads" and t["source"] == "KPPP"
    assert t["category"] != "WORKS"  # procurement type is not a road-work category
    assert t["published_date"].startswith("2025-04-03") and t["closing_date"].startswith("2025-04-24")


def test_boq_attached_to_tender_and_compared(client, officer, imported):
    t = _tender(client, officer, TENDER_NO)
    files = {"file": ("BOQ_9001.xlsx", kppp_boq_xlsx(ROWS), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
    r = client.post(f"/api/gov/kppp/tenders/{t['id']}/boq", headers=officer, files=files, data={"download_url": "https://example.test/boq.xlsx"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["created"] and b["items"] == 3 and not b["warnings"]
    cmp_ = b["comparison"]
    assert cmp_["boq_total"] == 789600 and cmp_["boq_total_basis"] == "printed total" and cmp_["status"] == "consistent"
    # the same file again: no second document, no duplicated items
    r2 = client.post(f"/api/gov/kppp/tenders/{t['id']}/boq", headers=officer, files=files)
    assert r2.status_code == 200 and not r2.json()["created"] and r2.json()["document_id"] == b["document_id"] and r2.json()["items"] == 3
    d = client.get(f"/api/gov/kppp/tenders/{t['id']}", headers=officer).json()
    assert d["boq_documents"] == 1 and d["boq"][0]["status"] == "consistent"
    items = client.get(f"/api/gov/documents/{b['document_id']}/boq", headers=officer).json()["items"]
    assert sum(1 for i in items if i["kind"] == "item") == 3
    lst = client.get("/api/gov/kppp/tenders", headers=officer, params={"only": "with_boq"}).json()
    assert [x["tender_id"] for x in lst["items"]] == [TENDER_NO]


def test_boq_far_from_estimate_is_flagged(client, officer, imported):
    t = _tender(client, officer, "TEST/KPPP/2025-26/RD/WORK_INDENT9002")
    rows = [(1, "Bitumen emulsion", 100, "MT", 5000, 500000)]
    r = client.post(f"/api/gov/kppp/tenders/{t['id']}/boq", headers=officer, files={"file": ("boq2.xlsx", kppp_boq_xlsx(rows), "application/octet-stream")})
    assert r.status_code == 200, r.text
    c = r.json()["comparison"]
    assert c["status"] == "differs" and c["difference"] == 500000 - 1200000 and c["difference_pct"] < -50


def test_boq_upload_rejects_other_files(client, officer, imported):
    t = _tender(client, officer, TENDER_NO)
    r = client.post(f"/api/gov/kppp/tenders/{t['id']}/boq", headers=officer, files={"file": ("x.xlsx", b"not a spreadsheet", "text/plain")})
    assert r.status_code == 422
    assert client.post("/api/gov/kppp/tenders/999999/boq", headers=officer, files={"file": ("x.xlsx", b"x", "text/plain")}).status_code == 404


def test_feed_upload_json(client, officer):
    recs = {"content": [{"tenderNumber": "TEST/KPPP/FEED/1", "tenderTitle": "Pothole repair on Test Main Road", "ecv": "2,50,000",
                         "nitPublishedDate": "10/06/2025", "tenderCategory": "WORKS"}]}
    r = client.post("/api/gov/kppp/feed/upload", headers=officer, files={"file": ("feed.json", json.dumps(recs).encode(), "application/json")})
    assert r.status_code == 200, r.text
    assert r.json()["records"] == 1 and r.json()["ok"] == 1
    t = _tender(client, officer, "TEST/KPPP/FEED/1")
    assert t["estimated_value"] == 250000 and t["published_date"].startswith("2025-06-10")


def test_sync_needs_configuration_and_admin(client, officer, admin, monkeypatch):
    monkeypatch.delenv("KPPP_FEED_URL", raising=False)
    assert client.post("/api/gov/kppp/sync", headers=officer).status_code == 403
    r = client.post("/api/gov/kppp/sync", headers=admin)
    assert r.status_code == 422 and "KPPP_FEED_URL" in r.json()["detail"]
    s = client.get("/api/gov/kppp/status", headers=officer).json()
    assert s["feed_configured"] is False and "CAPTCHA" in s["note"]


def test_sync_fetches_only_the_configured_feed_with_its_key(client, monkeypatch):
    from app.db import SessionLocal
    monkeypatch.setenv("KPPP_FEED_URL", "https://feed.example.test/tenders")
    monkeypatch.setenv("KPPP_API_KEY", "test-key")
    seen = []

    def handler(req: httpx.Request):
        seen.append((str(req.url), req.headers.get("authorization")))
        return httpx.Response(200, json=[{"tenderNumber": "TEST/KPPP/SYNC/1", "tenderTitle": "White topping of Test Road", "ecv": 900000}])

    db = SessionLocal()
    try:
        job, n = kppp.sync_feed(db, transport=httpx.MockTransport(handler))
        assert n == 1 and job.rows_ok == 1 and job.source_name == "KPPP"
        assert seen == [("https://feed.example.test/tenders", "Bearer test-key")]
        assert db.query(m.Tender).filter_by(tender_id="TEST/KPPP/SYNC/1").one().estimated_value == 900000

        def refused(req):
            return httpx.Response(403, text="forbidden")
        with pytest.raises(ValueError, match="KPPP_API_KEY"):
            kppp.sync_feed(db, transport=httpx.MockTransport(refused))
    finally:
        db.close()


def test_kppp_numbered_tenders_from_other_sources_are_listed(client, officer):
    """A KPPP tender list republished elsewhere (OpenCity) keeps its KPPP-style numbers, so it belongs on the KPPP page; its source is shown."""
    csv = ("Sl No.,Department-Location,Tender Title,Tender Value in Rs,Published Date,Last Date,Category,Tender Number\n"
           "1,BBMP-EE-TEST,Asphalting of Republished Road,\"1,186,957\",01/04/2017,20/04/2017,WORKS,BBMP/2017-18/RD/WORK_INDENT77001\n")
    r = client.post("/api/gov/imports", headers=officer, data={"kind": "tenders", "source_name": "OpenCity test list", "is_sample": "true"},
                    files={"file": ("opencity.csv", csv.encode(), "text/csv")})
    assert r.status_code == 200 and r.json()["ok"] == 1, r.text
    t = _tender(client, officer, "BBMP/2017-18/RD/WORK_INDENT77001")
    assert t["source"] == "OpenCity test list" and t["estimated_value"] == 1186957 and t["sample"] is True
    hidden = client.get("/api/gov/kppp/tenders", headers=officer, params={"q": "WORK_INDENT77001", "hide_sample": "true"}).json()
    assert hidden["total"] == 0
    assert client.get("/api/gov/kppp/tenders", headers=officer, params={"q": "WORK_INDENT77001", "hide_sample": ""}).json()["total"] == 1
