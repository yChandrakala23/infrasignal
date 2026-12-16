# Integration report

Goal: one working InfraSignal website, built by integrating what already existed. Nothing was rebuilt; the original UI, layouts, colours,
algorithms, API paths (one exception, below) and database tables were kept. The original ZIPs and folders were not modified; all work was done on copies.

## 1. Which branch is the base, and why

Branch relationships were established by comparing file checksums across the eight branch ZIPs:

| Branch | Relationship |
|---|---|
| `kppp-boq` | **Chosen base.** Superset of `person2-data-integration`, which is a superset of `ai-features`. Adds the NLP complaint classifier, Smart Route Planner (`app/routing/`, `/route`, `/api/public/route*`), real-data importers and the KPPP tender/BOQ module |
| `route-planning` | Byte-identical to `main` (nothing to merge) |
| `routing-improvements` | Only changes the old route planner (car/walk/bike, turn-by-turn, recency decay). **Merged** |
| `dashcam`, `product-ui` | Each branches from `main` with its own dashcam copy. `product-ui`'s copy is newer and hardened. **Dashcam taken from `product-ui`** |
| `product-ui` (visual redesign: Roboto, blue palette, `explore.js`) | **Redesign not adopted** (you chose "keep the current look"). Its **Explore** tab was brought in during the completion pass, rewritten in the existing asphalt/yellow look; its dashcam officer tab was brought in earlier |

## 2. Patches (`Project_Patches`)

Six of the seven patches were already inside `kppp-boq` (`matching_repaired`, `ward_enrichment`, `location_enrichment`, `migration_compat_test_fix`,
`person2_real_data_integration_patch`, `spatial_test_correction`). The seventh, `infrasignal_person2_roadmatch_fix` (a `matching.py` that uses phrase
extraction only), was **tried and not applied**: it makes `tests/test_spatial_roads.py::test_100_feet_road_shows_its_explicit_sample_work_order`
fail (restoring the repaired `matching.py` makes it pass again). The repaired `matching.py` from `kppp-boq` is kept.

## 3. What was changed, and why

| Change | Reason |
|---|---|
| `app/routing.py` renamed `app/routing_legacy.py` (taken from `product-ui`, a superset of `routing-improvements`) | The new Smart Route Planner is a **package** `app/routing/`; a module and a package cannot share a name |
| Old planner's address search moved from `/api/public/geocode` to **`/api/public/routes/geocode`** (`static/js/routes.js` updated) | Both planners defined `/api/public/geocode` with different response shapes. **This is the one API path change.** The new planner keeps `/api/public/geocode` |
| Migrations renumbered into one chain: 0001-0005, 0006 AI classification, 0007 external issue datasets, **0008 dashcam** (was a second 0006), **0009 external issue descriptions** (new) | Two files were numbered 0006. The dashcam migration was renumbered (revision 0008, down_revision 0007) and a byte-order mark removed; its content is otherwise unchanged |
| Citizen page keeps both the "Plan a route" tab (old planner) and the "Smart route planner" link; the report form keeps the AI description hint | Conflicts in `citizen.html` / `citizen.js` resolved by hand so both features survive |
| Dashcam (`dashcam*.py`, `routers/dashcam.py`, `static/js/dashcam.js`, models, migration 0008, tests, `docs/dashcam.md`) | From `product-ui`. Officer tab "Dashcam damage" added to the existing sidebar; public `/api/public/dashcam` lists confirmed findings only, no images |
| `.env.example`: both routing blocks merged, `DASHCAM_*` block added | |
| `requirements.txt`: `pydantic>=2,<3`; `requirements-dashcam.txt` for optional `ultralytics`/`opencv` | Dashcam libraries are optional and lazy-imported |
| `tests/test_imports_and_dependencies.py`: `cv2`, `ultralytics` treated as optional | They are listed in `requirements-dashcam.txt`, not the base file |
| `static/js/gov.js` `go()`: a slow view that fails after the officer has moved on no longer overwrites the current screen | Found in browser testing (see TESTING_REPORT). Pre-existing behaviour; 2-line guard |

New data work (all additive): migration 0009 adds a nullable `description` column to `external_issues`; `app/textmask.py`; `scripts/import_complaint_descriptions.py`;
`scripts/evaluate_real_complaint_text.py`; `scripts/convert_kgis_centrelines.py`; `data/wards/wards_225.geojson`; `scripts/e2e_browser_check.py`.

## 4. Datasets: what was integrated, and what was deliberately not

| Dataset | Result |
|---|---|
| 1,923 real complaint descriptions (`complaint_descriptions_partial.csv`) | Attached by Complaint ID to existing Sahaaya records; never creates records. Tested on a fresh database **and on a copy of your real database**: 1,923 attached, 0 unmatched, 0 category mismatches, 0 ward mismatches. 17 phone numbers/emails in 14 rows are masked (the shipped CSV is already masked; the importer masks again as a safeguard) |
| 225-ward map | Converted to `data/wards/wards_225.geojson` (225 wards, 36 invalid polygons repaired). Loaded as its own regime `225`; never compared with 198/243 by number. A second 225-ward KML in the same zip uses different numbering (195/225 names match vs 213/225) and was **not** loaded |
| BBMP/KGIS road centrelines (95 MB KML) | **Loaded in the completion pass** (section 6): 101,092 lines, 77,193 added, 23,896 skipped as already covered |
| OSM roads | Default import (26,380 named and major roads) loaded and tested. `--include-unnamed-residential` exists for the fuller file; not tested at full size |
| Work orders (13 CSVs) | 7 were already imported. **Completion pass:** the 2 older multi-year payment files are now imported after their ward regime (198) and payment year (2022-23, 2023-24) were proven from the data; the 3 spending summaries, the constituency summary and the Fix My Street ward summary are stored in `ward_summaries` (section 6) |
| Citizen_Complaints raw CSVs | Consistent with the Sahaaya file already in use (1,230,890 kept) |
| KPPP sample documents | Run through the existing document pipeline: see TESTING_REPORT |

## 5. Your existing database

`Downloads/infrasignal/backend/infrasignal.db` (658 MB, Alembic 0007) was **not modified**. A verified copy (SHA-256 matches) is in
`Documents/InfraSignal_Final_Working_Project/backups/`. On a second copy, `alembic upgrade head` took 1 second and moved 0007 → 0009 with every table count unchanged
(bills 17,232; payments 17,232; works 9,612; contractors 1,924; roads 26,380; segments 31,214; external issues 1,247,435). See README for the exact steps.

## 6. Completion pass (15 Dec 2026)

Built on `InfraSignal_Final_Working_Project.zip`, with `InfraSignal_dashcam_integrated(1).zip` (byte-identical to the earlier dashcam zip) as a supplementary source. See `COMPLETION_REPORT.md` for each of your ten items, what was tested and what could not be.

| Area | What changed |
|---|---|
| Dashcam | Real YOLOv8n RDD2022 model added; `DASHCAM_MIN_CONFIDENCE` now reaches the model (default 0.35); model path resolution; upload size / content / rate limits; resident upload tab and endpoint (origin `citizen`, unverified until an officer confirms); disclosure text; migration `0010`; no synthetic detections in the pipeline |
| Explore | `static/js/explore.js`, a section in `citizen.html`, `.xp-*` rules appended to `app.css`; all existing components untouched |
| Roads and wards | `scripts/load_kgis.py`; table `segment_wards` (migration `0011`) holding each road segment's ward under the 198, 225 and 243 maps; `app/ward_assign.py`; `link_roads_to_works` now compares works with roads in the work's own ward map |
| Summaries and older files | Table `ward_summaries` (migration `0012`); `scripts/import_ward_summaries.py`; `scripts/import_older_work_orders.py`; `GET /api/public/wards/summaries` |
| Attribution and privacy | ODbL credit on the "About the data" tab and in `data/external/SOURCES.md`; a test proves no public endpoint returns complaint text |
| Route planners | Compared; both kept; cross-linked (`docs/ROUTE_PLANNERS.md`) |
| Fixes found by testing | `citizen.js` resized a map that did not exist yet when the categories request was slow ("invalidateSize" error); `prepare_dataset.py` put every RDD India image into one split group; `test_migration_compat.py` hard-coded revision 0009 |
| One-command upgrade | `python -m scripts.finish_integration --db-copy` |
