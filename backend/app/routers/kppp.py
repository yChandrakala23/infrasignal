"""KPPP tenders and their BOQs (officer / admin). See app/kppp.py for the three routes data comes in by."""
import os, shutil, tempfile
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy import or_
from sqlalchemy.orm import Session
from ..db import get_db
from .. import models as m
from .. import kppp
from .. import boq as boq_mod
from ..deps import officer, admin, audit
from ..matching import match_tenders

router = APIRouter(prefix="/api/gov/kppp", tags=["KPPP tenders and BOQ"])
MAX_UPLOAD = 25 * 1024 * 1024


def _match_new(db, user, job):
    """Match only the tenders this import created. Matching every tender against every work after each import takes minutes on the
    full BBMP data and made the server unresponsive."""
    ids = [t.id for t in db.query(m.Tender).join(m.SourceRecord, m.Tender.source_record_id == m.SourceRecord.id)
           .filter(m.SourceRecord.import_job_id == job.id)]
    n = match_tenders(db, user, tender_ids=ids) if ids else 0
    db.commit()
    return n


def _job_json(job, extra=None):
    return {"job_id": job.id, "status": job.status, "total": job.rows_total, "ok": job.rows_ok, "duplicate_rows": job.rows_duplicate,
            "skipped": job.rows_skipped, "failed": job.rows_failed, "column_map": job.column_map, "errors": (job.errors or [])[:20],
            "note": (job.stats or {}).get("note"), **(extra or {})}


def _tender_json(db, t, with_boq=False):
    c = db.get(m.Contractor, t.contractor_id) if t.contractor_id else None
    out = {"id": t.id, "tender_id": t.tender_id, "title": t.title, "department": t.department, "category": t.category, "status": t.status,
           "published_date": t.published_date, "closing_date": t.closing_date, "estimated_value": t.estimated_value,
           "awarded_value": t.awarded_value, "contractor": c.name if c else None, "url": t.url, "source": t.source_name, "sample": t.is_demo,
           "boq_documents": len(kppp.tender_boq_documents(db, t))}
    if with_boq:
        out["boq"] = [kppp.boq_vs_tender(db, t, d) for d in kppp.tender_boq_documents(db, t)]
        L = m.RecordLink
        out["works"] = [{"roadwork_id": l.a_id, "link_status": l.status, "method": l.method}
                        for l in db.query(L).filter(L.a_type == "roadwork", L.b_type == "tender", L.b_id == t.id, L.status != "rejected")]
    return out


@router.get("/status")
def status(u=Depends(officer), db: Session = Depends(get_db)):
    cfg = kppp.feed_config()
    T = m.Tender
    n_kppp = db.query(T).filter(kppp.is_kppp_tender()).count()
    n_boq = db.query(m.RecordLink).filter_by(a_type="tender", b_type="document").filter(m.RecordLink.status != "rejected").count()
    return {"portal": kppp.PORTAL_URL, "feed_configured": bool(cfg["url"]), "feed_url": cfg["url"], "feed_has_key": cfg["has_key"],
            "kppp_tenders": n_kppp, "boq_documents_linked": n_boq, "boq_tolerance": kppp.BOQ_TOLERANCE,
            "note": "KPPP's tender search asks for a CAPTCHA and is not read automatically. Import an exported tender list, "
                    "or set KPPP_FEED_URL to an official feed."}


async def _read(file: UploadFile, exts):
    if not (file.filename or "").lower().endswith(exts):
        raise HTTPException(422, f"Expected a {' / '.join(exts)} file")
    data = await file.read()
    if not data or len(data) > MAX_UPLOAD:
        raise HTTPException(422, "The file is empty or larger than 25 MB")
    return data


@router.post("/import")
async def import_export(file: UploadFile = File(...), source_url: str = Form(""), mapping_json: str = Form(""), is_sample: bool = Form(False),
                        u=Depends(officer), db: Session = Depends(get_db)):
    """A tender list exported from KPPP (CSV / XLS / XLSX / saved HTML page)."""
    import json
    data = await _read(file, (".csv", ".xls", ".xlsx", ".html", ".htm"))
    try:
        job = kppp.import_export(db, data, file.filename, u.id, source_url, json.loads(mapping_json) if mapping_json else None, is_demo=is_sample or None)
    except ValueError as e:
        db.rollback(); raise HTTPException(422, str(e))
    audit(db, u, "kppp_import", "import_job", job.id, {"file": file.filename}); db.commit()
    links = _match_new(db, u, job)
    return _job_json(job, {"tender_links": links})


@router.post("/feed/upload")
async def import_feed_file(file: UploadFile = File(...), source_url: str = Form(""), records_path: str = Form(""),
                           u=Depends(officer), db: Session = Depends(get_db)):
    """KPPP tender records as JSON (as an official feed returns them) or CSV, uploaded as a file."""
    data = await _read(file, (".json", ".csv"))
    try:
        records = kppp.parse_feed_bytes(data, "application/json" if file.filename.lower().endswith(".json") else "", records_path or None)
        job = kppp.import_feed_records(db, records, u.id, source_url, label=os.path.splitext(file.filename)[0])
    except ValueError as e:
        db.rollback(); raise HTTPException(422, str(e))
    audit(db, u, "kppp_feed_upload", "import_job", job.id, {"file": file.filename, "records": len(records)}); db.commit()
    links = _match_new(db, u, job)
    return _job_json(job, {"records": len(records), "tender_links": links})


@router.post("/sync")
def sync(u=Depends(admin), db: Session = Depends(get_db)):
    """Fetch the configured KPPP feed (KPPP_FEED_URL) once and import it."""
    try:
        job, n = kppp.sync_feed(db, u.id)
    except ValueError as e:
        db.rollback(); raise HTTPException(422, str(e))
    except Exception as e:  # network errors
        db.rollback(); raise HTTPException(502, f"The KPPP feed could not be reached: {type(e).__name__}")
    audit(db, u, "kppp_sync", "import_job", job.id, {"records": n}); db.commit()
    links = _match_new(db, u, job)
    return _job_json(job, {"records": n, "tender_links": links})


@router.get("/tenders")
def tenders(q: str = "", only: str = Query("", description="'with_boq' | 'without_boq'"), hide_sample: str = "", page: int = 1,
            u=Depends(officer), db: Session = Depends(get_db)):
    T = m.Tender
    qs = db.query(T).filter(kppp.is_kppp_tender())
    if hide_sample.lower() in ("1", "true", "yes"):
        qs = qs.filter(or_(T.is_demo.is_(False), T.is_demo.is_(None)))
    if q.strip():
        like = f"%{q.strip()}%"
        qs = qs.filter(or_(T.tender_id.ilike(like), T.title.ilike(like), T.department.ilike(like)))
    if only in ("with_boq", "without_boq"):
        ids = {l.a_id for l in db.query(m.RecordLink).filter_by(a_type="tender", b_type="document").filter(m.RecordLink.status != "rejected")}
        qs = qs.filter(T.id.in_(ids) if only == "with_boq" else ~T.id.in_(ids or {-1}))
    total = qs.count()
    page = max(1, page)
    rows = qs.order_by(T.published_date.desc().nullslast(), T.id.desc()).offset((page - 1) * 50).limit(50).all()
    return {"total": total, "page": page, "items": [_tender_json(db, t) for t in rows]}


@router.get("/tenders/{tid}")
def tender(tid: int, u=Depends(officer), db: Session = Depends(get_db)):
    t = db.get(m.Tender, tid)
    if not t:
        raise HTTPException(404, "Unknown tender")
    return _tender_json(db, t, with_boq=True)


@router.post("/tenders/{tid}/boq")
async def upload_boq(tid: int, file: UploadFile = File(...), download_url: str = Form(""), source_page_url: str = Form(""),
                     u=Depends(officer), db: Session = Depends(get_db)):
    """Attach the BOQ downloaded from this tender's KPPP page (.xls / .xlsx / .pdf)."""
    t = db.get(m.Tender, tid)
    if not t:
        raise HTTPException(404, "Unknown tender")
    data = await _read(file, (".xls", ".xlsx", ".pdf"))
    tmp = tempfile.mkdtemp()
    try:
        p = os.path.join(tmp, os.path.basename(file.filename))
        with open(p, "wb") as f:
            f.write(data)
        try:
            doc, created, info = kppp.attach_boq(db, t, p, os.path.basename(file.filename), user=u,
                                                 download_url=download_url or None, source_page_url=source_page_url or None)
        except ValueError as e:
            db.rollback(); raise HTTPException(422, str(e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    audit(db, u, "kppp_boq_attach", "tender", t.id, {"document_id": doc.id, "file": file.filename, "new": created}); db.commit()
    return {"document_id": doc.id, "created": created, "warnings": info.get("warnings") or ([info["error"]] if info.get("error") else []),
            "sheets": info.get("sheets"), "comparison": kppp.boq_vs_tender(db, t, doc), "items": boq_mod.summary_for(db, doc.id)["items"]}
