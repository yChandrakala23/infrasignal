"""Attach real complaint descriptions to the matching Sahaaya grievances (by Complaint ID).

  python -m scripts.import_complaint_descriptions --csv data/external/complaint_descriptions_partial.csv [--dry-run]

The CSV (Complaint ID, Category, Sub Category, Grievance Date, Ward Name, Description, Grievance Status) was extracted
from the public Sahaaya complaint pages (bbmp-citizen-grievances: extract_.descriptions.py). Rules:
  * a description is attached only to a grievance already stored with the same Complaint ID; nothing is created;
  * phone numbers and e-mail addresses are masked (app/textmask.py); the rest of the text is kept as written;
  * a row whose category or ward disagrees with the stored grievance is counted and reported, not silently merged;
  * re-running is safe: unchanged descriptions are not rewritten.
"""
import argparse, csv, json, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.db import SessionLocal, init_db
from app import models as m
from app.textmask import mask_pii


def clean(text):
    return re.sub(r"\s+", " ", (text or "").replace(" ", " ")).strip()


def run(csv_path, dry_run=False, db=None):
    own = db is None
    db = db or SessionLocal()
    stats = {"rows": 0, "empty": 0, "duplicate_ids": 0, "not_in_database": 0, "attached": 0, "unchanged": 0,
             "category_mismatch": 0, "ward_mismatch": 0, "masked_items": 0, "rows_with_masking": 0}
    seen = set()
    try:
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                stats["rows"] += 1
                cid = (row.get("Complaint ID") or "").strip()
                text = clean(row.get("Description"))
                if not text:
                    stats["empty"] += 1; continue
                if cid in seen:
                    stats["duplicate_ids"] += 1; continue
                seen.add(cid)
                x = db.query(m.ExternalIssue).filter_by(source="sahaaya", external_id=cid).first()
                if x is None:
                    stats["not_in_database"] += 1; continue
                if (row.get("Category") or "").strip() and x.category and (row.get("Category") or "").strip() != x.category:
                    stats["category_mismatch"] += 1
                if (row.get("Ward Name") or "").strip() and x.ward_name and (row.get("Ward Name") or "").strip().lower() != x.ward_name.lower():
                    stats["ward_mismatch"] += 1
                masked, n = mask_pii(text)
                if n:
                    stats["masked_items"] += n; stats["rows_with_masking"] += 1
                if x.description == masked:
                    stats["unchanged"] += 1; continue
                x.description = masked
                stats["attached"] += 1
                if stats["attached"] % 500 == 0 and not dry_run:
                    db.commit()
        if dry_run:
            db.rollback()
        else:
            db.commit()
    finally:
        if own:
            db.close()
    return stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", required=True); ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    init_db()
    print(json.dumps(run(a.csv, a.dry_run), indent=2))
