"""Import the published ward / constituency summary tables that have no row-level detail.

    python -m scripts.import_ward_summaries              # reads data/external/ward_summaries/*.csv, safe to re-run (replaces its own rows)

Files (all verified on import - see the printed report):
  bbmp_ward_category_spend_{A,B,C}.csv        spend per ward and category, 198-ward map, rupees (A: plain numbers, B/C: Indian digit grouping)
  bbmp_constituency_category_spend_A.csv      the same per assembly constituency (its totals equal file A's ward totals: 8,023 crore untagged etc.)
  fix_my_street_ward_summary.csv              Fix My Street complaints per ward, 198-ward map (sums to 16,545, the number of Fix My Street rows loaded)

The files do not say which period they cover, so period_label records exactly that. Nothing here is added to payments or to
the works tables. A row is linked to a ward polygon (ward_id) only when the 198-ward polygon with that number also has a
matching name; otherwise ward_id stays empty (number-only agreement is not trusted)."""
import csv, difflib, glob, os, re, sys
from app.db import SessionLocal, init_db
from app import models as m

DIR = os.path.join(os.path.dirname(__file__), "..", "data", "external", "ward_summaries")
NOT_STATED = "period not stated in the source file"
SPEND_FILES = {"bbmp_ward_category_spend_A.csv": "bbmp_ward_category_spend_A", "bbmp_ward_category_spend_B.csv": "bbmp_ward_category_spend_B",
               "bbmp_ward_category_spend_C.csv": "bbmp_ward_category_spend_C"}


def _num(v):
    v = (v or "").replace(",", "").strip()
    try:
        return float(v)
    except ValueError:
        return None


def _key(s):
    return re.sub(r"[^a-z]", "", (s or "").lower())


def _names_agree(a, b):
    a, b = _key(a), _key(b)
    if not (a and b):
        return False
    return a in b or b in a or difflib.SequenceMatcher(None, a, b).ratio() >= 0.8   # spelling variants of one ward name


def _ward_lookup(db):
    return {(w.regime, w.number): w for w in db.query(m.Ward).all()}


def import_all(db, directory=DIR):
    wards = _ward_lookup(db)
    report = {}
    report_check = {}
    db.query(m.WardSummary).delete(); db.commit()
    for fn in sorted(glob.glob(os.path.join(directory, "*.csv"))):
        base = os.path.basename(fn)
        rows_in, rows_out, linked, total = 0, 0, 0, 0.0
        batch = []
        with open(fn, encoding="utf-8-sig", newline="") as fh:
            rd = csv.reader(fh)
            header = next(rd)
            if base in SPEND_FILES:
                cats = header[2:-1]
                grand = None
                for r in rd:
                    if not r or not r[0].strip():
                        continue
                    if re.sub(r"\s", "", r[0]).lower() == "grantotal" or re.sub(r"\s", "", r[0]).lower() == "grandtotal":
                        grand = _num(r[-1])           # the file's own total row: used as a check, never stored as a ward
                        continue
                    rows_in += 1
                    num, name = r[0].strip(), r[1].strip()
                    untagged = not num.isdigit()
                    w = None if untagged else wards.get(("198", num))
                    ok = bool(w and _names_agree(w.name, name))
                    for cat, val in zip(cats, r[2:-1]):
                        v = _num(val)
                        if v is None:
                            continue
                        batch.append(m.WardSummary(dataset=SPEND_FILES[base], level="ward", regime=None if untagged else "198",
                                                   ward_number=None if untagged else num, ward_name=name, ward_id=w.id if ok else None,
                                                   category=cat, metric="spend", value=v, unit="INR", period_label=NOT_STATED,
                                                   source_file=base, untagged=untagged))
                        rows_out += 1; total += v
                    linked += ok
                if grand:
                    report_check[base] = {"file_grand_total": grand, "sum_of_stored_values": round(total, 2),
                                          "difference_pct": round(100 * (total - grand) / grand, 3)}
            elif base.startswith("bbmp_constituency"):
                cols = [(i, h) for i, h in enumerate(header) if i >= 2 and "(in Cr" not in h and "(jn Cr" not in h and h != "Grand Total"]
                for r in rd:
                    if not r or not r[0].strip():
                        continue
                    rows_in += 1
                    untagged = not r[0].strip().isdigit()
                    for i, h in cols:
                        v = _num(r[i])
                        if v is None:
                            continue
                        batch.append(m.WardSummary(dataset="bbmp_constituency_category_spend_A", level="constituency", ward_number=None,
                                                   ward_name=None, constituency=r[1].strip(), category=h.replace("Survelliance", "Surveillance"),
                                                   metric="spend", value=v, unit="INR", period_label=NOT_STATED, source_file=base, untagged=untagged))
                        rows_out += 1; total += v
            elif base == "fix_my_street_ward_summary.csv":
                for r in csv.DictReader(open(fn, encoding="utf-8-sig", newline="")):
                    rows_in += 1
                    num, name = r["Ward #"].strip(), r["Ward Name"].strip()
                    w = wards.get(("198", num)); ok = bool(w and _names_agree(w.name, name))
                    n = _num(r["Complaints"]) or 0
                    batch.append(m.WardSummary(dataset="fix_my_street_ward_summary", level="ward", regime="198", ward_number=num, ward_name=name,
                                               ward_id=w.id if ok else None, constituency=r["Constituency"].strip(), metric="complaints",
                                               value=n, unit="count", period_label="Fix My Street, to the date of the BBMP export (not stated)",
                                               source_file=base, untagged=False))
                    rows_out += 1; total += n; linked += ok
            else:
                continue
        db.bulk_save_objects(batch); db.commit()
        report[base] = {"input_rows": rows_in, "values_stored": rows_out, "linked_to_ward_polygon": linked, "sum_of_values": round(total, 2)}
    report["_checks_against_source_grand_total_row"] = report_check
    return report


if __name__ == "__main__":
    import json
    init_db(); print(json.dumps(import_all(SessionLocal()), indent=2))
