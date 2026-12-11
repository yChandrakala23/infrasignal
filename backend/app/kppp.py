"""KPPP (Karnataka Public Procurement Portal, kppp.karnataka.gov.in) integration: tenders and their Bills of Quantities.

What KPPP offers, and what this module does with it
  KPPP has no public, documented API. Its "Search Tenders" page asks for a CAPTCHA, and InfraSignal never bypasses a CAPTCHA
  or automates a page that asks for one. So tender data comes in by one of three routes, all ending in the same tables
  (tenders, documents, boq_items) with their source kept:

  1. Export file    An officer searches KPPP in a browser and saves the result list (CSV / XLS / XLSX, or the page saved as
                    HTML). `import_export` reads it: KPPP's column names (Tender Number, ECV, NIT Published Date, Bid Submission
                    End Date, Department Name, ...) are recognised by ingest.TENDER_SYN.
  2. Data feed      When access to an official feed is granted (CeG's partner API, or a published mirror of KPPP data),
                    set KPPP_FEED_URL (and KPPP_API_KEY if it needs one). `sync_feed` fetches JSON or CSV records from that
                    URL only. It is off when the URL is not set; nothing is fetched by default and no URL is guessed.
                    The same JSON can also be uploaded as a file (`import_feed_records`).
  3. BOQ files      The BOQ downloaded from a tender's page (usually an .xls / .xlsx sheet, sometimes a PDF) is attached to
                    that tender with `attach_boq`. Its items are read by boq.py, checked (quantity x rate = amount, totals),
                    and the BOQ total is compared with the tender's estimated value (`boq_vs_tender`).

  Values are stored as published. A tender record is a record of a procurement step, not proof that work was done.
"""
import hashlib, io, json, os, re, shutil
from datetime import datetime
import pandas as pd
from sqlalchemy.orm import Session
from . import models as m
from . import boq as boq_mod
from .ingest import import_tenders

SOURCE_NAME = "KPPP"
PORTAL_URL = "https://kppp.karnataka.gov.in"
PROCUREMENT_TYPES = {"works", "goods", "services", "consultancy", "consultancy services", "work", "service"}
BOQ_TOLERANCE = float(os.getenv("KPPP_BOQ_TOLERANCE", "0.02"))  # BOQ total vs estimated value: relative difference that is flagged
MAX_FEED_BYTES = 50 * 1024 * 1024


def is_kppp_tender():
    """SQL condition for tenders that belong on the KPPP page: imported as KPPP, or numbered the KPPP way (BBMP/2017-18/OW/WORK_INDENT25412),
    which also covers KPPP tender lists republished elsewhere (e.g. OpenCity). The source of every tender is shown next to it."""
    from sqlalchemy import or_
    T = m.Tender
    return or_(T.source_name == SOURCE_NAME, T.tender_id.ilike("%KPPP%"), T.tender_id.ilike("%WORK_INDENT%"))


def feed_config():
    url = (os.getenv("KPPP_FEED_URL") or "").strip()
    return {"url": url or None, "has_key": bool((os.getenv("KPPP_API_KEY") or "").strip()),
            "key_header": (os.getenv("KPPP_API_KEY_HEADER") or "Authorization").strip(),
            "records_path": (os.getenv("KPPP_FEED_RECORDS_PATH") or "").strip() or None,
            "timeout_s": float(os.getenv("KPPP_TIMEOUT_S", "30"))}


# ----------------------------------------------------------------------------- records -> table
def _words(key: str) -> str:
    """tenderNumber / tender_number / TENDER-NUMBER -> 'tender number', so JSON field names meet the same synonyms as CSV headers."""
    k = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(key))
    return re.sub(r"[_\-.]+", " ", k).strip().lower()


def _flatten(rec: dict, prefix="") -> dict:
    out = {}
    for k, v in rec.items():
        name = f"{prefix} {_words(k)}".strip()
        if isinstance(v, dict):
            out.update(_flatten(v, name))
        elif isinstance(v, list):
            out[name] = "; ".join(str(x) for x in v if not isinstance(x, (dict, list)))
        else:
            out[name] = v
    return out


def records_from_payload(payload, records_path=None):
    """Find the list of tender records in a JSON payload: a bare list, the list at `records_path` (dotted, e.g. data.content),
    or the first list under a usual key (data, content, items, results, records, tenders), one level deep."""
    if records_path:
        cur = payload
        for part in records_path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                raise ValueError(f"The feed has no '{records_path}' field")
            cur = cur[part]
        payload = cur
    if isinstance(payload, list):
        recs = payload
    elif isinstance(payload, dict):
        recs = None
        for key in ("data", "content", "items", "results", "records", "tenders", "rows"):
            v = payload.get(key)
            if isinstance(v, list):
                recs = v; break
            if isinstance(v, dict):
                inner = next((v[k] for k in ("content", "items", "results", "records", "tenders", "rows") if isinstance(v.get(k), list)), None)
                if inner is not None:
                    recs = inner; break
        if recs is None:
            raise ValueError("No list of tender records was found in the feed (set KPPP_FEED_RECORDS_PATH to say where it is)")
    else:
        raise ValueError("The feed is not a JSON list or object")
    return [_flatten(r) for r in recs if isinstance(r, dict)]


def _procurement_type_columns(df: pd.DataFrame):
    """KPPP's 'Category' is the procurement type (WORKS / GOODS / SERVICES), not a road-work category. Such a column is renamed so
    the importer derives the work category from the title instead, and the value stays in the source record."""
    ren = {}
    for c in df.columns:
        vals = {str(v).strip().lower() for v in df[c].dropna() if str(v).strip()}
        if vals and vals <= PROCUREMENT_TYPES and re.search(r"categor|type", str(c), re.I):
            ren[c] = "Procurement Type"
    return df.rename(columns=ren)


def _table_bytes(df: pd.DataFrame) -> bytes:
    return _procurement_type_columns(df).to_csv(index=False).encode("utf-8")


# ----------------------------------------------------------------------------- route 1: export files
def import_export(db: Session, data: bytes, filename: str, user_id=None, source_url: str = "", mapping=None, is_demo=None):
    """A tender list saved from KPPP (CSV / XLS / XLSX / saved HTML)."""
    from .ingest import read_table
    df = read_table(data, filename)
    has_url_col = any(re.search(r"\b(url|link)\b", str(c), re.I) for c in df.columns)
    job = import_tenders(db, _table_bytes(df), filename, SOURCE_NAME, source_url or PORTAL_URL, user_id, mapping, is_demo=is_demo)
    job.stats = {**(job.stats or {}), "route": "kppp_export",
                 "note": None if has_url_col else "The export has no link column: find a tender's page on KPPP by its Tender Number."}
    db.commit()
    return job


# ----------------------------------------------------------------------------- route 2: data feed
def import_feed_records(db: Session, records: list, user_id=None, source_url: str = "", label="kppp-feed", is_demo=None):
    if not records:
        raise ValueError("The feed returned no tender records")
    df = pd.DataFrame(records)
    job = import_tenders(db, _table_bytes(df), f"{label}.csv", SOURCE_NAME, source_url or PORTAL_URL, user_id, None, is_demo=is_demo)
    job.stats = {**(job.stats or {}), "route": "kppp_feed", "records": len(records)}
    db.commit()
    return job


def parse_feed_bytes(data: bytes, content_type: str = "", records_path=None) -> list:
    """JSON (list / wrapped list) or CSV. An HTML page is refused: that is the portal's web page (perhaps a CAPTCHA), not a feed."""
    text = data.decode("utf-8-sig", errors="replace").lstrip()
    if text[:1] in "[{" or "json" in (content_type or ""):
        try:
            return records_from_payload(json.loads(text), records_path)
        except json.JSONDecodeError as e:
            raise ValueError(f"The feed is not valid JSON ({e.msg})")
    if text[:200].lower().startswith(("<!doctype", "<html", "<head", "<body")):
        raise ValueError("The feed URL returned a web page, not data. KPPP's own search pages ask for a CAPTCHA and are not read "
                         "automatically: export the list by hand, or use a feed URL that returns JSON or CSV.")
    from .ingest import read_table
    df = read_table(data, "feed.csv")
    return [_flatten({k: v for k, v in r.items() if v is not None and str(v) != "nan"}) for r in df.to_dict("records")]


def sync_feed(db: Session, user_id=None, transport=None):
    """Fetch the configured feed once and import it. `transport` is for tests (an httpx transport)."""
    import httpx
    cfg = feed_config()
    if not cfg["url"]:
        raise ValueError("No KPPP feed is configured. Set KPPP_FEED_URL (and KPPP_API_KEY if the feed needs one) in .env, "
                         "or import a tender list exported from KPPP.")
    headers = {"Accept": "application/json, text/csv;q=0.9", "User-Agent": "InfraSignal research prototype"}
    key = (os.getenv("KPPP_API_KEY") or "").strip()
    if key:
        headers[cfg["key_header"]] = f"Bearer {key}" if cfg["key_header"].lower() == "authorization" and " " not in key else key
    with httpx.Client(timeout=cfg["timeout_s"], follow_redirects=True, transport=transport) as c:
        r = c.get(cfg["url"], headers=headers)
    if r.status_code in (401, 403):
        raise ValueError(f"The KPPP feed refused access (HTTP {r.status_code}). Check KPPP_API_KEY.")
    if r.status_code >= 400:
        raise ValueError(f"The KPPP feed answered HTTP {r.status_code}")
    if len(r.content) > MAX_FEED_BYTES:
        raise ValueError("The KPPP feed answer is larger than 50 MB")
    records = parse_feed_bytes(r.content, r.headers.get("content-type", ""), cfg["records_path"])
    job = import_feed_records(db, records, user_id, source_url=cfg["url"], label=f"kppp-feed-{datetime.utcnow():%Y%m%d-%H%M}")
    return job, len(records)


# ----------------------------------------------------------------------------- route 3: BOQ files attached to a tender
def _tender_works(db: Session, tender: m.Tender):
    """Roadworks this tender is linked to by an exact identifier or an officer's verification (never a fuzzy suggestion)."""
    L = m.RecordLink
    return [l.a_id for l in db.query(L).filter(L.a_type == "roadwork", L.b_type == "tender", L.b_id == tender.id, L.status.in_(["auto", "verified"]))]


def attach_boq(db: Session, tender: m.Tender, path: str, filename: str, user=None, download_url=None, source_page_url=None):
    """Store a BOQ file (xls / xlsx / pdf) for a tender, read its items and link it. Returns (document, created, info)."""
    from .pipeline import DOC_DIR, set_provenance, clean_url
    source_page_url, download_url = clean_url(source_page_url), clean_url(download_url)
    with open(path, "rb") as f:
        raw = f.read()
    sha = hashlib.sha256(raw).hexdigest()
    sheet = boq_mod.is_spreadsheet(path)
    if not sheet and not raw.startswith(b"%PDF"):
        raise ValueError("A BOQ must be an Excel sheet (.xls / .xlsx) or a PDF")
    doc = db.query(m.Document).filter_by(sha256=sha).first()
    created = doc is None
    if created:
        if sheet:
            os.makedirs(DOC_DIR, exist_ok=True)
            stored = os.path.join(DOC_DIR, f"{sha[:16]}_{os.path.basename(filename)}")
            if os.path.abspath(stored) != os.path.abspath(path):
                shutil.copyfile(path, stored)
            doc = m.Document(filename=filename, path=stored, doc_type="boq", doc_type_confidence=1.0,
                             classification={"decided_by": "attached to a KPPP tender as its BOQ"}, sha256=sha,
                             uploaded_by=user.id if user else None, source_name=SOURCE_NAME, status="processed", match_status="unmatched",
                             original_filename=filename, source_page_url=source_page_url, download_url=download_url,
                             downloaded_at=datetime.utcnow() if download_url else None, is_demo=bool(tender.is_demo))
            db.add(doc); db.flush()
        else:
            from .pipeline import ingest_document
            doc, created = ingest_document(db, path, filename, user=user, source_name=SOURCE_NAME, is_demo=bool(tender.is_demo),
                                           source_page_url=source_page_url, download_url=download_url, match=False)
            doc.doc_type, doc.doc_type_confidence = "boq", max(doc.doc_type_confidence or 0, 1.0)
    else:
        set_provenance(doc, source_page_url, download_url, None)
        if doc.doc_type != "boq":
            doc.doc_type = "boq"
    info = {}
    if not db.query(m.BoqItem.id).filter_by(document_id=doc.id).first():
        try:
            info = boq_mod.store(db, doc)
        except ValueError as e:
            info = {"error": str(e)}
    if info.get("pages"):
        doc.pages = info["pages"]
    if info.get("warnings"):
        doc.status = "needs_review"
    link = db.query(m.RecordLink).filter_by(a_type="tender", a_id=tender.id, b_type="document", b_id=doc.id).first()
    if link is None:
        db.add(m.RecordLink(a_type="tender", a_id=tender.id, b_type="document", b_id=doc.id, method="boq_attached_to_tender", confidence=1.0,
                            evidence={"tender_id": tender.tender_id, "file": filename}, status="verified",
                            reviewer_id=user.id if user else None, reviewed_at=datetime.utcnow()))
    works = _tender_works(db, tender)
    if len(works) == 1 and doc.roadwork_id is None:  # exactly one work behind the tender: the BOQ belongs to it too
        doc.roadwork_id, doc.match_status = works[0], "auto"
    db.flush()
    return doc, created, info


def tender_boq_documents(db: Session, tender: m.Tender):
    L = m.RecordLink
    ids = [l.b_id for l in db.query(L).filter(L.a_type == "tender", L.a_id == tender.id, L.b_type == "document", L.status != "rejected")]
    return db.query(m.Document).filter(m.Document.id.in_(ids)).order_by(m.Document.id).all() if ids else []


def boq_vs_tender(db: Session, tender: m.Tender, doc: m.Document) -> dict:
    """Compare a BOQ's total with the tender's estimated value. The BOQ total is the printed grand total when there is one, otherwise
    the sum of the item amounts. Taxes are often added after the BOQ, so a difference is a question for a reviewer, not an error."""
    s = boq_mod.summary_for(db, doc.id)
    boq_total = s["printed_total"] if s["printed_total"] is not None else (s["sum_of_item_amounts"] if s["items"] else None)
    est = tender.estimated_value
    out = {"document_id": doc.id, "filename": doc.filename, "boq_total": boq_total,
           "boq_total_basis": "printed total" if s["printed_total"] is not None else "sum of item amounts",
           "estimated_value": est, "awarded_value": tender.awarded_value, "summary": s}
    if boq_total is None or not est:
        out.update(status="cannot_compare", note="The BOQ total or the tender's estimated value is missing.")
        return out
    diff = boq_total - est
    rel = diff / est
    out.update(difference=round(diff, 2), difference_pct=round(rel * 100, 2))
    if abs(rel) <= BOQ_TOLERANCE:
        out.update(status="consistent", note=f"BOQ total is within {BOQ_TOLERANCE:.0%} of the estimated value.")
    else:
        out.update(status="differs", note=f"BOQ total differs from the estimated value by {rel:+.1%}. Check whether taxes, "
                                          f"contingencies or a revised estimate explain it.")
    if tender.awarded_value and boq_total:
        out["award_vs_boq_pct"] = round((tender.awarded_value - boq_total) / boq_total * 100, 2)
    return out
