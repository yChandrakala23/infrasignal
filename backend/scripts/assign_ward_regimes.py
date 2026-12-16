"""Give every road segment its ward under every loaded ward map (198, 225 and 243), so a work order recorded under any of
the maps can be compared with a road. Safe to re-run (already-assigned segments are skipped; --all redoes them).

    python -m scripts.assign_ward_regimes            # fill what is missing
    python -m scripts.assign_ward_regimes --all      # recompute everything
    python -m scripts.assign_ward_regimes --report   # only print coverage

Run it after loading a ward map or a road file. Roads imported through the app already do this for themselves."""
import argparse, json, sys
from collections import Counter
from sqlalchemy import func
from app.db import SessionLocal, init_db
from app import models as m
from app.ward_assign import assign_segment_wards


def report(db):
    out = {"segments": db.query(func.count(m.RoadSegment.id)).scalar(), "by_regime": {}}
    for regime, in db.query(m.Ward.regime).distinct():
        rows = dict(db.query(m.SegmentWard.method, func.count(m.SegmentWard.id)).filter(m.SegmentWard.regime == regime).group_by(m.SegmentWard.method))
        assigned = sum(v for k, v in rows.items() if k)
        out["by_regime"][regime] = {"assigned": assigned, "midpoint": rows.get("midpoint", 0), "sampled": rows.get("sampled", 0),
                                    "unassigned": rows.get(None, 0), "not_yet_processed": out["segments"] - sum(rows.values())}
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true"); ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    init_db(); db = SessionLocal()
    if a.all and not a.report:
        db.query(m.SegmentWard).delete(); db.commit()
    if not a.report:
        print(json.dumps(assign_segment_wards(db, progress=lambda r, n: print(f"  regime {r}: {n} segments", flush=True)), indent=2))
    print(json.dumps(report(db), indent=2))


if __name__ == "__main__":
    sys.exit(main())
