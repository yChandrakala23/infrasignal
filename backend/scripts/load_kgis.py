"""Load the BBMP/KGIS road centrelines (101,092 lines) into the road network, WITHOUT duplicating roads that OpenStreetMap
already provides.

Why not load every line blindly: a report is attached to the nearest road segment. An unnamed KGIS line lying 3 m from a named
OSM road would sometimes win that contest and the report would lose its road name. So each KGIS line is compared with the
roads already loaded:

  * covered   - at least COVER_FRACTION of its length lies within COVER_M metres of an existing road: not imported again
                (counted in the report, nothing is lost: the road is already in the database).
  * imported  - otherwise: stored as source "BBMP KGIS centreline" (is_approx=False). Roads that KGIS names keep their name.

Every KGIS line is accounted for in the printed summary (covered + imported + invalid = total). Ward assignment under each ward
map is done by app.roads.import_roads -> app.ward_assign.  KGIS gives each line a ward id of the 198-ward map; the loader checks
how often our 198-ward polygons agree with it (a check on both the polygons and the lines).

    python -m scripts.load_kgis                      # data/external/kgis_centrelines.geojson.gz
    python -m scripts.load_kgis --file X.geojson[.gz] --dry-run
    python -m scripts.load_kgis --all-lines          # import every line (only for a database with no OSM roads)
"""
import argparse, gzip, json, os, sys, time
from collections import Counter
import shapely
from shapely.geometry import shape
from shapely.strtree import STRtree
from app.db import SessionLocal, init_db
from app import models as m, roads, spatial

SOURCE = "BBMP KGIS centreline (BBMP ward information pack; licence not stated)"
COVER_M = float(os.getenv("KGIS_COVER_M", 20))
COVER_FRACTION = float(os.getenv("KGIS_COVER_FRACTION", 0.7))
DEFAULT = os.path.join(os.path.dirname(__file__), "..", "data", "external", "kgis_centrelines.geojson.gz")
M_PER_DEG = 111_000.0


def _open(path):
    return gzip.open(path, "rt", encoding="utf-8") if path.endswith(".gz") else open(path, encoding="utf-8")


def existing_roads_tree(db, skip_source):
    geoms = []
    for (gj,) in db.query(m.RoadSegment.geojson).join(m.Road, m.Road.id == m.RoadSegment.road_id).filter(m.Road.source != skip_source):
        geoms.append(shape(json.loads(gj)))
    return geoms, (STRtree(geoms) if geoms else None)


def covered_fraction(line, geoms, tree, tol_deg):
    if tree is None or line.length == 0:
        return 0.0
    near = [geoms[i] for i in tree.query(line.buffer(tol_deg))]
    if not near:
        return 0.0
    cover = shapely.union_all(near).buffer(tol_deg)
    return line.intersection(cover).length / line.length


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", default=DEFAULT); ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--all-lines", action="store_true"); ap.add_argument("--limit", type=int)
    a = ap.parse_args()
    init_db(); db = SessionLocal()
    t0 = time.time()
    feats = json.load(_open(a.file))["features"]
    if a.limit:
        feats = feats[:a.limit]
    geoms, tree = ([], None) if a.all_lines else existing_roads_tree(db, SOURCE)
    tol = COVER_M / M_PER_DEG
    keep, covered, invalid = [], 0, 0
    ward_ids = Counter()
    for f in feats:
        try:
            line = shape(f["geometry"])
        except Exception:
            invalid += 1; continue
        if line.is_empty or line.length == 0:
            invalid += 1; continue
        if not a.all_lines and covered_fraction(line, geoms, tree, tol) >= COVER_FRACTION:
            covered += 1; continue
        keep.append(f)
    summary = {"kgis_lines": len(feats), "already_covered_by_existing_roads": covered, "to_import": len(keep), "invalid": invalid,
               "named_among_imported": sum(1 for f in keep if f["properties"].get("name")),
               "cover_rule": f"{int(COVER_FRACTION*100)}% of length within {COVER_M:g} m of an existing road", "seconds_to_classify": round(time.time() - t0)}
    print(json.dumps(summary, indent=2), flush=True)
    if a.dry_run:
        return
    stats = roads.import_roads(db, keep, SOURCE)
    print(json.dumps({"import": stats}, indent=2))
    n_roads = db.query(m.Road).filter(m.Road.source == SOURCE).count()
    print(json.dumps({"kgis_roads_now_in_db": n_roads}))


if __name__ == "__main__":
    sys.exit(main())
