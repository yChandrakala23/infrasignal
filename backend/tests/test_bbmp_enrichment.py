import json
from pathlib import Path
from types import SimpleNamespace

from scripts.enrich_bbmp import read_ward_name_map, enrich


def test_reads_exact_regime_and_ward_mapping(tmp_path):
    p = tmp_path / "wards.geojson"
    p.write_text(json.dumps({"features": [
        {"properties": {"regime": "243", "number": "1", "name": "Kempegowda Ward"}},
        {"properties": {"regime": "198", "number": "1", "name": "Different Ward Name"}},
    ]}), encoding="utf-8")
    mapping = read_ward_name_map(p)
    assert mapping[("243", "1")] == "Kempegowda Ward"
    assert mapping[("198", "1")] == "Different Ward Name"
    assert mapping.get(("225", "1")) is None


def test_enrichment_only_fills_empty_names_and_preserves_existing_values():
    class Query:
        def __init__(self, rows): self.rows = rows
        def filter(self, *_args): return self
        def count(self): return len(self.rows)
        def yield_per(self, _n): return iter(self.rows)
    class DB:
        def __init__(self, rows): self.rows, self.commits = rows, 0
        def query(self, _model): return Query(self.rows)
        def commit(self): self.commits += 1
    rows = [
        SimpleNamespace(ward_regime="243", ward_number="1", ward_name=None),
        SimpleNamespace(ward_regime="243", ward_number="2", ward_name="Officer verified name"),
        SimpleNamespace(ward_regime="225", ward_number="1", ward_name=None),
    ]
    db = DB(rows)
    maps = {("243", "1"): "Kempegowda Ward", ("243", "2"): "Chowdeswari Ward"}
    stats = enrich(db, maps, apply=True)
    assert rows[0].ward_name == "Kempegowda Ward"
    assert rows[1].ward_name == "Officer verified name"
    assert rows[2].ward_name is None
    assert stats["filled"] == 1
    assert db.commits == 1


def test_dry_run_does_not_change_or_commit():
    class Query:
        def filter(self, *_args): return self
        def count(self): return 1
        def yield_per(self, _n): return iter([row])
    class DB:
        def query(self, _model): return Query()
        def commit(self): raise AssertionError("dry run must not commit")
    row = SimpleNamespace(ward_regime="243", ward_number="1", ward_name=None)
    stats = enrich(DB(), {("243", "1"): "Kempegowda Ward"}, apply=False)
    assert row.ward_name is None
    assert stats["would_fill"] == 1
    assert stats["filled"] == 0
