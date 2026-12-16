# External public datasets (OpenStreetMap, KGIS, Fix My Street, Sahaaya, ward summaries, older work orders)

These datasets are stored separately from InfraSignal's own citizen submissions.

| File | Source | Contents | Important limitation |
|---|---|---|---|
| `bengaluru_osm_roads.geojson.gz` | OpenStreetMap contributors | Bengaluru road ways exported by Overpass Turbo on 2026-12-05 as GeoJSON | ODbL; attribution must be shown. Import script defaults to named local roads and major road classes to avoid importing every unnamed service lane. |
| `fix_my_street_2022.geojson.gz` | BBMP Fix My Street dataset published via OpenCity | 16,545 geolocated historical pothole/road-work issue records from 2022 (converted from the downloaded KML to a privacy-filtered GeoJSON) | Historical, not live. Personal phone/contact and staff fields are discarded by the importer. |
| `sahaaya_grievances_public_fields.csv.gz` | BBMP Sahaaya 2.0 data, sourced from Bengaluru Smart City Limited | 1,230,890 historical grievance records in the downloaded snapshot (valid parsed dates span 2020-02-08 to 2026-08-21; 474 out-of-range/malformed dates are retained as raw text without a parsed date) | Ward-level only; no coordinates are included. Staff names, staff remarks, designations and ratings are discarded. Some malformed source dates are retained as raw text but not treated as valid timeline dates. |

## Attribution and licence

- OpenStreetMap data © OpenStreetMap contributors, licensed under the Open Database License (ODbL). https://www.openstreetmap.org/copyright
- The Sahaaya grievance dataset is distributed by the `Vonter/bbmp-citizen-grievances` project under ODbL 1.0; its stated source is https://smartoneblr.com/NicApplicationStatus.htm. See the upstream README and DATA.md in that source repository. The six separate `Citizen_Complaints` CSV files supplied with this project are a subset of this larger snapshot (all 766,648 complaint IDs from the six files were present in the 1,230,890-row Sahaaya snapshot), so they are intentionally not imported separately.
- The OpenCity catalogue lists **BBMP Fix My Street Data** as `Other (Public Domain)` and describes it as May–June 2022 pothole data plus an aggregate CSV. Keep its historical date and source label visible; do not imply it is a live feed.

## Import

From the `backend` directory, after dependencies are installed and the database is configured:

```cmd
python -m scripts.import_external_issues --fix-my-street data/external/fix_my_street_2022.geojson.gz --sahaaya data/external/sahaaya_grievances_public_fields.csv.gz
python -m scripts.import_external_issues --roads data/external/bengaluru_osm_roads.geojson.gz
```

Re-running the commands is safe: records are keyed by source + external ID, and road ways by their OSM way ID. The default road import includes named local roads and major road classes. Add `--include-unnamed-residential` to import unnamed residential streets too (larger and slower).

## Data separation and privacy

External records are stored in `external_issues`, not `reports`. They do not get InfraSignal tracking tokens, do not count as newly submitted citizen reports, and are labelled as historical. The bundled Fix My Street GeoJSON and Sahaaya CSV are pre-sanitized: complainant phone numbers, staff names, staff remarks, staff designations, comments, assignment details and ratings are not included. The importer also uses an explicit allow-list and does not store these fields even if an original source file is supplied. Sahaaya records are not assigned guessed latitude/longitude; they are available as ward-level aggregates.

## complaint_descriptions_partial.csv (real complaint text)
- Licence and credit: the text is part of the Sahaaya grievance data, which the `Vonter/bbmp-citizen-grievances` project publishes under the **Open Database License (ODbL) 1.0**; its stated source is Bengaluru Smart City Limited (https://smartoneblr.com/NicApplicationStatus.htm). Any public use of these descriptions, or of a database built from them, must credit "Bengaluru Smart City Limited via the bbmp-citizen-grievances project (ODbL 1.0)" and keep the same licence on the shared database. The credit is also shown in the public portal's "About the data" tab.
- Origin: `bbmp-citizen-grievances` project (public Sahaaya grievance pages scraped by that project); 1,923 rows, columns Complaint ID, Category, Sub Category, Grievance Date, Ward Name, Description, Grievance Status.
- The copy shipped here has phone numbers and emails already masked (`[phone]`, `[email]`, 17 items in 14 rows) so it is safe to publish; the unmasked original stays with the data supplier/your Downloads and is not part of this repository. Otherwise unmodified. `scripts/import_complaint_descriptions.py` attaches each description to the existing Sahaaya record with the same Complaint ID; it never creates records.
- Phone numbers (10+ digits) and email addresses are masked on import (`app/textmask.py`). The importer masks again, which is harmless (idempotent).
- This is partial coverage (1,923 of ~1.23M complaints). It is real text; there are no gold labels for InfraSignal's classes.

- **Not exposed.** No public endpoint returns `external_issues.description`; the text is used only inside the database and for the AI text-classifier evaluation (`docs/REAL_TEXT_EVALUATION.md`). `tests/test_data_integration_final.py` checks this. Phone numbers and e-mails are masked on import; person names written inside free text cannot be masked reliably (a rule that masks "Sri ..." would also damage place names such as "Sri Balaji Layout"), so do not publish the raw text without a manual read-through.

## kgis_centrelines.geojson.gz (BBMP / KGIS road centrelines)
- Origin: `BBMP_Road_Centre_Lines` layer of the "BBMP ward information" pack (KML, 95 MB), converted by `scripts/convert_kgis_centrelines.py`: 101,092 lines, of which 1,043 carry a road name; each keeps its KGIS road type / surface / class codes (codes are NOT decoded: no meaning is invented) and its KGIS ward id.
- The KGIS ward ids follow the **198-ward** map: 97.5 % of a 4,000-line sample fall in the 198-ward polygon with the same number (and only 1-5 % in the 225 / 243 polygons), which also confirms the bundled 198-ward polygons.
- `python -m scripts.load_kgis` loads the lines that add coverage and skips lines already represented by an OpenStreetMap road (so reports do not snap to an unnamed duplicate). The licence of the KGIS layer is not stated in the pack; it is shown in the app as "BBMP KGIS centreline" and treated as public-body data that must be credited.

## ward_summaries/ (published totals, no row-level detail)
- `bbmp_ward_category_spend_{A,B,C}.csv`, `bbmp_constituency_category_spend_A.csv`: BBMP spending per ward (or constituency) and category in rupees, from the OpenCity work-orders download. They do not say which period they cover. Ward numbers follow the 198-ward map (checked: all 198 numbers match the polygon names). File A and the constituency file share one total (23,240.7 crore); every file's stored values reconcile to its own Grand Total row.
- `fix_my_street_ward_summary.csv`: Fix My Street complaints per ward (sums to 16,545 = the Fix My Street rows loaded). Also 198-ward numbering.
- Loaded by `python -m scripts.import_ward_summaries` into the `ward_summaries` table and served at `/api/public/wards/summaries`. They are never added to payments or work-order totals.

## data/captures/opencity-older-files/ (older work-order files)
- Two OpenCity work-orders-and-payments files with no year or regime in them. `python -m scripts.import_older_work_orders --verify-only` proves the ward regime (198: 43-44 % of descriptions name the ward polygon carrying that number, against 8-12 % for 225/243) and the year the payments fall in (2022-23 and 2023-24) before anything is stored.
