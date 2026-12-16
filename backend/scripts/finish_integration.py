"""One command that brings an existing InfraSignal database up to the final integrated state.

    python -m scripts.finish_integration --db-copy         # recommended: works on a copy named <db>.final.db and leaves the original untouched
    python -m scripts.finish_integration                   # works on the database named in DATABASE_URL
    python -m scripts.finish_integration --skip kgis       # skip a step (names: migrate, wards225, regimes, kgis, summaries, older, relink)

Steps, each safe to repeat (nothing is imported twice):
  migrate    alembic upgrade head   (0010 dashcam origin, 0011 segment_wards, 0012 ward_summaries; nothing is dropped)
  wards225   load the 225-ward map if that regime is missing
  regimes    give every road segment its ward under the 198, 225 and 243 maps
  kgis       load the BBMP/KGIS centrelines that OpenStreetMap does not already cover (scripts/load_kgis.py)
  summaries  published ward / constituency totals and the Fix My Street ward summary
  older      the two older work-order files, only after their ward regime is proven (scripts/import_older_work_orders.py)
  relink     re-run road <-> roadwork matching so the new ward evidence is used (can take a few minutes)
  reports    attach existing complaints to the road map and refresh their clusters and government status (complaints loaded
             before the roads were imported otherwise stay without a road, so nothing can ever match them)
Stop the server first (SQLite allows one writer). A step that fails stops the run and says which one."""
import argparse, os, shutil, subprocess, sys, time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
STEPS = ["migrate", "wards225", "regimes", "kgis", "summaries", "older", "relink", "reports"]


def run(args, env, label):
    t = time.time(); print(f"\n=== {label}", flush=True)
    r = subprocess.run([sys.executable, *args], cwd=BACKEND, env=env)
    if r.returncode:
        sys.exit(f"Step '{label}' failed (exit {r.returncode}). The database named above may be partly updated; restore your backup copy if unsure.")
    print(f"--- {label}: {time.time() - t:.0f} s", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db-copy", action="store_true", help="copy a SQLite database to <name>.final.db and work on the copy")
    ap.add_argument("--skip", nargs="*", default=[], choices=STEPS)
    a = ap.parse_args()
    env = dict(os.environ)
    url = env.get("DATABASE_URL") or "sqlite:///./infrasignal.db"
    if a.db_copy:
        if not url.startswith("sqlite:///"):
            sys.exit("--db-copy only works for SQLite. For PostgreSQL use pg_dump to take your backup first, then run without --db-copy.")
        src = Path(url[len("sqlite:///"):]); src = src if src.is_absolute() else (BACKEND / src)
        dst = src.with_suffix(".final.db")
        if dst.exists():
            sys.exit(f"{dst} already exists. Rename or remove it first (this script never overwrites a database).")
        print(f"Copying {src} -> {dst}"); shutil.copy2(src, dst)
        env["DATABASE_URL"] = "sqlite:///" + str(dst).replace("\\", "/")
        url = env["DATABASE_URL"]
    print(f"Database: {url.split('@')[-1]}")
    todo = [s for s in STEPS if s not in a.skip]
    if "migrate" in todo:
        run(["-m", "alembic", "upgrade", "head"], env, "migrate (alembic upgrade head)")
    if "wards225" in todo:
        code = ("from app.db import SessionLocal,init_db\nfrom app import models as m, spatial\nfrom app.wards import load_ward_file\n"
                "init_db(); db=SessionLocal()\n"
                "if db.query(m.Ward).filter_by(regime='225').first(): print('225 regime already loaded')\n"
                "else:\n print(load_ward_file(db,'data/wards/wards_225.geojson','225','BBMP final 225 wards (data/wards/SOURCES.md)')); spatial.clear_cache()\n")
        run(["-c", code], env, "wards225")
    if "regimes" in todo:
        run(["-m", "scripts.assign_ward_regimes"], env, "regimes (ward of every segment under every map)")
    if "kgis" in todo:
        run(["-m", "scripts.load_kgis"], env, "kgis (BBMP/KGIS centrelines)")
    if "summaries" in todo:
        run(["-m", "scripts.import_ward_summaries"], env, "summaries")
    if "older" in todo:
        run(["-m", "scripts.import_older_work_orders"], env, "older work-order files")
    if "relink" in todo:
        code = "from app.db import SessionLocal\nfrom app.matching import link_roads_to_works\nprint(link_roads_to_works(SessionLocal(), None))\n"
        run(["-c", code], env, "relink (road <-> roadwork)")
    if "reports" in todo:
        code = ("from app.db import SessionLocal\nfrom app import models as m, pipeline\ndb=SessionLocal()\n"
                "pipeline.relocate_all_reports(db)\nprint(pipeline.recluster(db, run_alert_rules=False)); db.commit()\n"
                "print('complaints on a road:', db.query(m.Report).filter(m.Report.road_id.isnot(None)).count())\n")
        run(["-c", code], env, "reports (complaints -> roads)")
    print("\nDone. Start the app as usual: python -m uvicorn app.main:app --port 8000")


if __name__ == "__main__":
    main()
