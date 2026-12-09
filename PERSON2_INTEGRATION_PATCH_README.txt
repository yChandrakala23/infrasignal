PERSON 2 — REAL DATA INTEGRATION PATCH
=======================================

This patch preserves the existing Person 2 matching fixes and the current citizen
submission workflow. It adds separate storage/import for historical external data.

WHAT IS INCLUDED
----------------
- Additive Alembic migration 0007 for `external_issues`.
- Real Fix My Street 2022 geolocated records (16,545 records; privacy-filtered).
- Real Sahaaya 2.0 grievance snapshot (1,230,890 rows; staff/private fields removed).
- OpenStreetMap Bengaluru road extract (downloaded 2026-12-05).
- Import CLI, public map/summary endpoints, map UI layer, and focused tests.
- No changes to `matching.py`, `test_matching.py`, or `test_spatial_roads.py`.

APPLY
-----
1. Stop the running InfraSignal server.
2. Make a backup of your project/database.
3. Extract this ZIP into the existing `infrasignal` project root and choose Replace
   if Windows asks. It only contains the files listed in the ZIP.
4. Open CMD in `infrasignal\backend`.
5. Install the project's development/test requirements if needed:

   python -m pip install -r requirements-dev.txt

6. Import historical Fix My Street and Sahaaya records:

   python -m scripts.import_external_issues --fix-my-street data/external/fix_my_street_2022.geojson.gz --sahaaya data/external/sahaaya_grievances_public_fields.csv.gz

7. Import real OpenStreetMap road geometry:

   python -m scripts.import_external_issues --roads data/external/bengaluru_osm_roads.geojson.gz

8. Run focused verification:

   python -m pytest -q tests/test_matching.py tests/test_spatial_roads.py tests/test_external_issues.py

9. Then run the full suite:

   python -m pytest -q

IMPORTANT DATA NOTES
--------------------
- Historical Fix My Street records are from May–June 2022, not a live feed.
- Sahaaya grievances are ward-level; they have no coordinates, so the app does not
  invent point locations for them.
- External records are stored in `external_issues`, not InfraSignal's `reports`.
- Re-running the issue imports is safe; records are keyed by source + external ID.
- Default OSM import includes named local roads and major road classes (26,380
  features in this supplied extract). Add `--include-unnamed-residential` if you
  explicitly want all unnamed residential streets too; that import is larger/slower.
- The OSM data is ODbL and attribution is shown in `backend/data/external/SOURCES.md`.
- The Fix My Street and Sahaaya data are historical and are clearly labelled in UI.
- Sahaaya data is ODbL; OpenCity lists BBMP Fix My Street Data as public domain.
- Do not claim these historical snapshots are live integrations.

The migration runs automatically when the importer calls `init_db()`. It is additive:
it creates a new table and does not delete or rewrite existing reports, BBMP work
records, matching links, wards, or roads.
