"""Import the older BBMP work-order / payment files, but ONLY after proving which ward map their numbers belong to.

The two files (kept in data/captures/opencity-older-files/) carry no regime or year in the file itself, and BBMP ward numbers mean
different places in the 198, 225 and 243 maps. So before anything is stored this script
  1. tests, for each regime, how often the description names the ward polygon that carries that number
     (e.g. ward 112 -> "Varthur"): the right regime scores several times higher than the wrong ones;
  2. reads the payment dates in the bill/payment column and takes the fiscal year in which most payments fall;
and refuses to import a file unless one regime wins clearly (>= 25% name hits and >= 2x any other regime).
Rows then go through the normal importer (app.bbmp_ingest): same validation, same external keys (a work already in the database
is updated and gets its extra payments, not duplicated), same source-file record.

    python -m scripts.import_older_work_orders --verify-only
    python -m scripts.import_older_work_orders
Work on a copy of your database first if it holds data you cannot rebuild."""
import argparse, collections, csv, io, json, os, re, sys
from datetime import datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND)); os.chdir(BACKEND)
from app.db import init_db, SessionLocal  # noqa: E402
from app import models as m, bbmp_ingest  # noqa: E402

DIR = BACKEND / "data" / "captures" / "opencity-older-files"
FILES = ["wo_198_payments_mostly_2022-23.csv", "wo_198_payments_mostly_2023-24.csv"]
SOURCE_NOTE = "OpenCity BBMP work-orders-and-payments file (older year); regime and fiscal year inferred by scripts/import_older_work_orders.py"


def _ward(r):
    for k in r:
        if k.strip().lower() in ("ward", "ward no", "ward num", "ward number"):
            if (r[k] or "").strip().isdigit():
                return str(int(r[k]))
    mm = re.match(r"\s*(\d+)-", r.get("wodetails") or "")
    return str(int(mm.group(1))) if mm else None


def verify(db, rows):
    names = {}
    for w in db.query(m.Ward):
        names[(w.regime, w.number)] = [t for t in re.findall(r"[a-z]{5,}", (w.name or "").lower())]
    score = {}
    for reg in ("198", "225", "243"):
        tot = hit = 0
        for r in rows:
            w = _ward(r); toks = names.get((reg, w)) if w else None
            if toks:
                tot += 1; hit += any(t in (r.get("wodetails") or "").lower() for t in toks)
        score[reg] = {"rows_tested": tot, "name_hits": hit, "rate": round(hit / tot, 3) if tot else 0}
    best = max(score, key=lambda k: score[k]["rate"])
    others = max(v["rate"] for k, v in score.items() if k != best)
    ok_regime = score[best]["rate"] >= 0.25 and score[best]["rate"] >= 2 * max(others, 1e-9)
    fy = collections.Counter()
    for r in rows:
        for x in re.findall(r"\d\d-[A-Za-z]{3}-\d{4}", r.get("brnumber") or ""):
            d = datetime.strptime(x, "%d-%b-%Y"); y = d.year if d.month >= 4 else d.year - 1
            fy[f"{y}-{str(y + 1)[2:]}"] += 1
    top = fy.most_common(1)[0] if fy else None
    return {"regime_scores": score, "regime": best if ok_regime else None, "payment_dates_by_fiscal_year": dict(sorted(fy.items())),
            "fiscal_year": top[0] if top else None}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--verify-only", action="store_true"); ap.add_argument("--dir", default=str(DIR))
    a = ap.parse_args()
    init_db(); db = SessionLocal(); out = {}
    for fn in FILES:
        p = Path(a.dir) / fn
        data = p.read_bytes()
        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
        v = verify(db, rows); out[fn] = {"rows": len(rows), **v}
        if a.verify_only or not (v["regime"] and v["fiscal_year"]):
            out[fn]["imported"] = False
            if not a.verify_only:
                out[fn]["reason"] = "ward numbering could not be proven - not imported"
            continue
        ctx = bbmp_ingest.FileContext(fiscal_year=v["fiscal_year"], ward_regime=v["regime"], filename=fn, source_name=SOURCE_NOTE,
                                      dataset_title=f"BBMP work orders and payments, {v['regime']}-ward numbering, payments mostly {v['fiscal_year']} (inferred)")
        job, c = bbmp_ingest.import_rows(db, data, ctx)
        out[fn]["imported"] = True
        out[fn]["counts"] = {k: getattr(c, k) for k in vars(c) if not k.startswith("_") and isinstance(getattr(c, k), int)}
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    sys.exit(main())
