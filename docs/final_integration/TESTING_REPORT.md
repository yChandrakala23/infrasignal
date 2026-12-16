# Testing report

Everything below was actually run on 14-15 Dec 2026 in a Linux sandbox (Python 3.13, headless Chromium, SQLite). "Not tested" is stated where it applies. The earlier 13 Dec results are superseded by this report.

## 1. Automated tests: `cd backend && python -m pytest -q`

**474 passed, 11 skipped, 0 failed** (about 90 s). The 11 skipped tests need PostgreSQL/PostGIS, which was not available: they are skipped, not passed.
New since the 452-test baseline: 13 dashcam security tests (`test_dashcam_security.py`: path resolution, the real model loads and runs, missing weights, confidence floor, public upload 503/403/400/413/429, resident uploads stay unverified and non-public until confirmed, officer upload hardening) and 9 in `test_data_integration_final.py` (ward assignment under every map, sampling rule, KGIS file complete, KGIS duplicate skipping, ward summaries reconcile to the source totals, summaries endpoint, older-file regime proof, **no public endpoint returns complaint text**). `test_migration_compat.py` now reads the newest revision from the migration files instead of hard-coding it.

## 2. Database migrations

| Test | Result |
|---|---|
| Fresh database: `alembic upgrade head` | Reaches 0012 |
| Copy of the full database (your real data at 0009 plus the 85 labelled sample complaints) through `scripts.finish_integration` | 0009 → 0012; `PRAGMA integrity_check` ok; no existing table lost a row (rows were only added by the import steps); 1,923 real descriptions still attached |
| Downgrade and re-upgrade of the older revisions | Covered by the existing migration tests |
| PostgreSQL/PostGIS migration | **Not tested** |

## 3. One-command upgrade and from-scratch install

Two paths were run end to end and agree:

| Path | Result |
|---|---|
| **From scratch** (empty database): `setup_demo --with-sample-complaints` (456 s), Fix My Street + Sahaaya, OSM roads, complaint descriptions, then `finish_integration` (all seven steps, 590 s) | 1,152 s in total, no errors. Final: 17,080 works, 32,595 payments, 103,573 roads, 121,586 segments, 364,758 segment-ward rows, 666 wards, 5,517 ward summaries, 1,247,435 external issues (1,923 with real text), Alembic 0012, integrity check ok |
| **Upgrade of a copy** of the full database (the earlier 0009 state): `finish_integration` without the relink step | migrate 1 s, wards 5 s, KGIS 251 s, summaries 2 s, older files 57 s; same counts (17,082 works: the two extra are the provisional document works), no table lost a row, integrity check ok |

Both were run on copies; the originals were not touched. Windows was not available, so the Windows commands in the README were written from the Linux runs and are **not tested on Windows**.

## 4. Browser test (headless Chromium, `backend/scripts/e2e_browser_check.py`)

**36 of 36 checks pass** against the full database (121,586 road segments, 1.2 million historical records). Screenshots are in `docs/final_integration/screenshots/`.

- Citizen portal: map renders; tabs Road map, Explore, Plan a route, Report a problem, Track a report, Dashcam, About the data all open; no JavaScript errors.
- Explore: opens from `/citizen#explore`; map, three counts and problem-spot list fill; the "Problems" toggle hides and restores the pins (16 → 1 → 16); "Ward boundaries" draws the ward map (26 → 271 shapes); road search returns roads.
- Dashcam tab: disclosure text shown; a real video and GPX file uploaded from the browser were accepted ("reference 4 ... AI-suggested and unverified").
- About the data credits OpenStreetMap, KGIS and ODbL.
- `/route` loads with its map. Officer sign-in; all 12 sidebar views load. Authority sign-in; dashboard loads.
- **Defect found and fixed:** after the first full-size run, the citizen page logged "Cannot read properties of undefined (reading 'invalidateSize')" when the Report tab was opened while the categories request was still in flight. Cause: the map was resized 50 ms after opening, before it existed (this code is from the base project; it only showed under load). Fixed with a guard and a resize once the map is created.
- **Layout defect found and fixed:** the two new tabs pushed "Smart route planner" off the end of the tab bar at 1366 px (scroll width 1,021 vs 960); padding tightened below 1,480 px; now 941 of 941.

## 5. API checks (curl, against the running server on the full database)

| Check | Result |
|---|---|
| `/citizen`, `/route`, `/gov`, `/authority` | 200 (`/` and `/gov/dashcam` redirect, 307) |
| Public API: stats, map, wards (198 and 225), road search, locate, external issues summary and wards, dashcam, ward summaries, geocode, route status, classifier, categories | all 200 (slowest: `/api/public/map` 2.8 s, external-issues summary 2.0 s) |
| Citizen report (`POST /api/reports`) | Accepted; matched to ward 121 and "100 Feet Road" 4.1 m away |
| `/api/public/classify` water-logging text | waterlogging 80% |
| Officer endpoints without a login | 401 |
| New planner `/api/public/route` (offline graph), 2 km trip | Fastest route, comparison and assumptions returned; no alternative (none exists that passes fewer issues) |
| Old planner `/api/public/routes` (local provider), same trip | One route returned with 8 issues listed; first request 24.6 s (graph build), then 0.1 s |

## 6. Dashcam, end to end with the real model

A 63-frame, 62.5 s video was built from the 25 labelled RDD2022 photographs and a matching 63-point GPX track, then:

1. uploaded through the **citizen endpoint** (HTTP 202) and through the **browser form**;
2. processed by the real YOLOv8n model: 63 frames, **5 detections**, lowest confidence 0.46 (above the 0.35 floor), class D00, `origin = citizen`, `is_demo = false`, status `unverified`;
3. `GET /api/public/dashcam` returned **nothing** while they were unverified;
4. an officer confirmed one (`PATCH .../review {"action":"confirm"}`); `/api/public/dashcam` then listed exactly that one (position, class and date only, no image);
5. the officer upload endpoint also accepted the same files (HTTP 202).

What this does not show: accuracy. The photographs are from the model's likely training set.

## 7. Data validation

| Check | Result |
|---|---|
| KGIS: all 101,092 lines accounted for | 23,896 covered + 77,193 imported + 3 invalid |
| KGIS ward ids vs the 198-ward polygons (76,397 lines) | 97.2% agree |
| Ward assignment coverage on 121,586 segments | 198 map 99.0%, 225 map 99.6%, 243 map 99.5%; the 243 result equals the ward stored at import for all 36,123 older segments |
| Road-to-work links, same 9,612 works, before/after | automatic links 135 → 1,064; suggestions for 198-map works 88,049 → 11,195 (ward now has to agree) |
| Ward summaries vs the files' own Grand Total rows | A 0.00%, B and C exact; constituency total equals file A; Fix My Street total = 16,545 |
| Older files: ward regime proof | 198 map, 42.6% and 43.9% name hits vs 8.6-11.7% for 225 / 243 |
| Older files import | 15,363 rows, 7,468 new works, 7,895 matched to existing works, 0 failed |
| Complaint text never public | Test over six public endpoints |

## 8. KPPP sample documents (user-supplied; not downloaded from KPPP)

| File | Result |
|---|---|
| `TEND-11-2023-24 - 40.00 Cr.pdf` (4 pages) | Recognised as a tender notice (92% confidence); a **provisional** work was created. Some extracted values look unreliable (an amount of "1.00", an "awarded amount" of "Rs.1.00 Lakh" read from a tender notice, a ward text that includes package wording): they carry low confidence and need officer review |
| `CORRIGENDUM TENDER 11.pdf` (1 page) | Classified "other" at 5% confidence, left **unmatched** |
| 4 tender documents supplied as `.doc` (41 pages each; BBMP Kengeri division, packages 1-4) | The upload accepts PDF only, so I converted them with LibreOffice to PDF (derived copies) for testing. Each was classified **"loa" at 12% confidence, which is wrong** (they are tender documents), and three were auto-linked to the same work record as the first, although they are different packages. No BOQ lines were extracted. This is existing matching/classification behaviour and was **not changed**; it is listed under limitations |

## 9. What was not tested

- **Dashcam accuracy on real footage** and a held-out evaluation (no labelled held-out images or Bengaluru footage were supplied).
- Map backgrounds (OpenStreetMap tiles), OSRM routing and Nominatim address search: blocked in the sandbox (maps were grey), so these external services were not exercised. The offline graph routers and database address search were.
- Live BBMP/KPPP web collection (needs internet); **PostgreSQL/PostGIS**; Docker; **Windows-specific install steps** (everything ran on Linux); Kannada OCR.
- KPPP real tender packages and BOQs (not supplied yet).
