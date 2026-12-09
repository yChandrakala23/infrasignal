# External public datasets added for Person 2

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
