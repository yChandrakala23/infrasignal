"""Conservatively enrich BBMP work orders from the bundled official ward-name maps.

Run from backend:
    python -m scripts.enrich_bbmp          # dry run; makes no database changes
    python -m scripts.enrich_bbmp --apply  # fill only missing ward_name values

This never changes source descriptions, ward numbers/regimes, payments, road names,
location text, provenance, or any already-populated/verified field.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.db import SessionLocal, init_db  # noqa: E402
from app import models as m  # noqa: E402


def read_ward_name_map(path: Path) -> dict[tuple[str, str], str]:
    """Read exact (regime, ward number) -> ward name mappings from GeoJSON."""
    data = json.loads(path.read_text(encoding="utf-8"))
    out: dict[tuple[str, str], str] = {}
    for feature in data.get("features", []):
        props = feature.get("properties") or {}
        regime = str(props.get("regime") or "").strip()
        number = str(props.get("number") or props.get("ward_no") or "").strip()
        name = str(props.get("name") or props.get("ward_name") or "").strip()
        if regime and number and name:
            out[(regime, number)] = name
    return out


def build_maps(data_dir: Path) -> dict[tuple[str, str], str]:
    """Load only ward maps actually shipped with this project; no inferred mappings."""
    combined: dict[tuple[str, str], str] = {}
    for filename in ("wards_198.geojson", "wards_243.geojson"):
        path = data_dir / "wards" / filename
        if path.exists():
            combined.update(read_ward_name_map(path))
    return combined


def enrich(db, maps: dict[tuple[str, str], str], apply: bool = False) -> dict:
    q = db.query(m.Roadwork).filter(m.Roadwork.data_origin == "bbmp_open_data")
    stats = {"total": q.count(), "already_named": 0, "would_fill": 0, "filled": 0,
             "unmapped_regime": Counter(), "unmapped_ward": Counter()}
    pending = []
    for work in q.yield_per(500):
        if (work.ward_name or "").strip():
            stats["already_named"] += 1
            continue
        key = (str(work.ward_regime or "").strip(), str(work.ward_number or "").strip())
        name = maps.get(key)
        if not name:
            if key[0]:
                stats["unmapped_regime"][key[0]] += 1
            else:
                stats["unmapped_regime"]["(missing)"] += 1
            if key[0] and key[1]:
                stats["unmapped_ward"][f"{key[0]}:{key[1]}"] += 1
            continue
        stats["would_fill"] += 1
        if apply:
            # Double-check emptiness immediately before assignment; never overwrite.
            if not (work.ward_name or "").strip():
                work.ward_name = name
                stats["filled"] += 1
    if apply:
        db.commit()
    stats["unmapped_regime"] = dict(stats["unmapped_regime"])
    stats["unmapped_ward"] = dict(stats["unmapped_ward"].most_common(20))
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write missing ward names; default is dry-run")
    parser.add_argument("--data-dir", type=Path, default=BACKEND / "data",
                        help="project data directory (default: backend/data)")
    args = parser.parse_args()

    maps = build_maps(args.data_dir)
    print(f"Official ward-name mappings loaded: {len(maps)}")
    if not maps:
        print("No bundled ward maps found; nothing changed.")
        return 2

    init_db()
    db = SessionLocal()
    try:
        stats = enrich(db, maps, apply=args.apply)
    finally:
        db.close()

    print(json.dumps(stats, indent=2, ensure_ascii=False))
    print("MODE: APPLY (committed only missing ward_name values)" if args.apply else "MODE: DRY RUN (database unchanged)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
