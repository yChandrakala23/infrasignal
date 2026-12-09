"""Import real historical BBMP citizen-issue data and OSM roads.

Examples (from backend/):
  python -m scripts.import_external_issues --fix-my-street data/external/fix_my_street_2022.geojson.gz --sahaaya data/external/sahaaya_grievances_public_fields.csv.gz
  python -m scripts.import_external_issues --roads data/external/bengaluru_osm_roads.geojson.gz

The external complaints are kept separate from InfraSignal's own `reports` table.
Only public-safe fields are stored; staff names, phone numbers, remarks and ratings
are deliberately discarded.
"""
import argparse
import csv
import gzip
import json
import os
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import SessionLocal, init_db
from app import models as m
from app.roads import import_roads

KML_NS = "{http://www.opengis.net/kml/2.2}"
SOURCE_URLS = {
    "fix_my_street": "https://data.opencity.in/",
    "sahaaya": "https://smartoneblr.com/NicApplicationStatus.htm",
}
ROAD_CLASSES = {
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link",
    "secondary", "secondary_link", "tertiary", "tertiary_link", "residential", "service",
    "living_street", "unclassified", "road",
}
MAJOR_CLASSES = {
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link",
    "secondary", "secondary_link", "tertiary", "tertiary_link",
}


def open_text(path):
    return gzip.open(path, "rt", encoding="utf-8-sig", newline="") if str(path).lower().endswith(".gz") else open(path, "r", encoding="utf-8-sig", newline="")


def parse_date(raw):
    raw = (raw or "").strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            value = datetime.strptime(raw[:26], fmt)
            # The source contains a small number of malformed 1900/2048 dates.
            # Keep their original string, but do not put them on a timeline.
            return value if 2000 <= value.year <= 2035 else None
        except ValueError:
            pass
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=None)
        return value if 2000 <= value.year <= 2035 else None
    except ValueError:
        return None


def _kml_fields(placemark):
    fields = {}
    for node in placemark.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag in ("SimpleData", "Data"):
            key = node.attrib.get("name")
            if key:
                value_node = node if tag == "SimpleData" else node.find(f"{KML_NS}value")
                fields[key] = (value_node.text or "").strip() if value_node is not None else ""
    return fields


def _kml_coordinates(placemark, fields):
    raw = fields.get("Longitude"), fields.get("Latitude")
    try:
        lon, lat = float(raw[0]), float(raw[1])
    except (TypeError, ValueError):
        node = placemark.find(f".//{KML_NS}coordinates")
        if node is None or not node.text:
            return None, None
        try:
            lon, lat = map(float, node.text.strip().split()[0].split(",")[:2])
        except (ValueError, TypeError):
            return None, None
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        return None, None
    return lat, lon


def _existing_ids(db, source, ids):
    if not ids:
        return set()
    return {x for (x,) in db.query(m.ExternalIssue.external_id)
            .filter(m.ExternalIssue.source == source, m.ExternalIssue.external_id.in_(ids)).all()}


def _insert_batch(db, rows):
    if not rows:
        return 0
    source = rows[0]["source"]
    ids = [r["external_id"] for r in rows]
    existing = _existing_ids(db, source, ids)
    fresh = [r for r in rows if r["external_id"] not in existing]
    if fresh:
        db.bulk_insert_mappings(m.ExternalIssue, fresh)
        db.commit()
    return len(fresh)


def _fix_my_street_row(fields, lat, lon):
    external_id = (fields.get("Request_Id") or fields.get("request_id") or fields.get("FID") or "").strip()
    if not external_id or lat is None or lon is None:
        return None
    # Explicit allow-list: never persist phone numbers, complainant/staff names,
    # remarks, assignment details, comments or ratings.
    return {
        "source": "fix_my_street",
        "external_id": external_id,
        "category": fields.get("Type_of_Wo") or fields.get("type_of_work") or fields.get("Department") or fields.get("department") or "Road issue",
        "subcategory": fields.get("Type_of_Ro") or fields.get("type_of_road") or None,
        "occurred_at": parse_date(fields.get("Open_Date") or fields.get("open_date")),
        "source_date_raw": fields.get("Open_Date") or fields.get("open_date") or None,
        "ward_name": fields.get("Ward_Name") or fields.get("ward_name") or None,
        "status": fields.get("Status") or fields.get("status") or None,
        "location_text": fields.get("Location") or fields.get("location") or None,
        "lat": lat, "lon": lon,
        "source_url": SOURCE_URLS["fix_my_street"],
    }


def import_fix_my_street(path, batch_size=1000):
    count = skipped = invalid = 0
    batch = []
    db = SessionLocal()
    try:
        if str(path).lower().endswith((".geojson", ".geojson.gz", ".json", ".json.gz")):
            opener = gzip.open if str(path).lower().endswith(".gz") else open
            with opener(path, "rt", encoding="utf-8") as fh:
                data = json.load(fh)
            features = data.get("features", [])
            for feature in features:
                props = feature.get("properties") or {}
                coords = (feature.get("geometry") or {}).get("coordinates") or []
                try:
                    lon, lat = float(coords[0]), float(coords[1])
                except (ValueError, TypeError, IndexError):
                    invalid += 1
                    continue
                row = _fix_my_street_row(props, lat, lon)
                if row is None:
                    invalid += 1
                    continue
                batch.append(row)
                if len(batch) >= batch_size:
                    n = _insert_batch(db, batch); count += n; skipped += len(batch) - n; batch.clear()
        else:
            with gzip.open(path, "rb") if str(path).lower().endswith(".gz") else open(path, "rb") as fh:
                for _, elem in ET.iterparse(fh, events=("end",)):
                    if elem.tag.rsplit("}", 1)[-1] != "Placemark":
                        continue
                    fields = _kml_fields(elem)
                    lat, lon = _kml_coordinates(elem, fields)
                    row = _fix_my_street_row(fields, lat, lon)
                    if row is None:
                        invalid += 1
                        elem.clear()
                        continue
                    batch.append(row)
                    if len(batch) >= batch_size:
                        n = _insert_batch(db, batch); count += n; skipped += len(batch) - n; batch.clear()
                    elem.clear()
        if batch:
            n = _insert_batch(db, batch); count += n; skipped += len(batch) - n
    finally:
        db.close()
    return {"source": "fix_my_street", "inserted": count, "skipped_existing": skipped, "invalid": invalid}


def import_sahaaya(path, batch_size=5000):
    count = skipped = invalid = 0
    batch = []
    db = SessionLocal()
    try:
        with open_text(path) as fh:
            reader = csv.DictReader(fh)
            required = {"Complaint ID", "Category", "Sub Category", "Grievance Date", "Ward Name", "Grievance Status"}
            if not required.issubset(set(reader.fieldnames or [])):
                raise ValueError(f"Sahaaya CSV is missing columns: {sorted(required - set(reader.fieldnames or []))}")
            for row in reader:
                external_id = (row.get("Complaint ID") or "").strip()
                if not external_id:
                    invalid += 1
                    continue
                raw_date = (row.get("Grievance Date") or "").strip()
                batch.append({
                    "source": "sahaaya",
                    "external_id": external_id,
                    "category": (row.get("Category") or "").strip() or None,
                    "subcategory": (row.get("Sub Category") or "").strip() or None,
                    "occurred_at": parse_date(raw_date),
                    "source_date_raw": raw_date or None,
                    "ward_name": (row.get("Ward Name") or "").strip() or None,
                    "status": (row.get("Grievance Status") or "").strip() or None,
                    "mode": (row.get("Grievance Mode") or "").strip() or None,
                    "lat": None, "lon": None,
                    "source_url": SOURCE_URLS["sahaaya"],
                })
                if len(batch) >= batch_size:
                    n = _insert_batch(db, batch); count += n; skipped += len(batch) - n; batch.clear()
            if batch:
                n = _insert_batch(db, batch); count += n; skipped += len(batch) - n
    finally:
        db.close()
    return {"source": "sahaaya", "inserted": count, "skipped_existing": skipped, "invalid": invalid}


def import_osm_roads(path, include_unnamed_residential=False):
    opener = gzip.open if str(path).lower().endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as fh:
        data = json.load(fh)
    if data.get("type") != "FeatureCollection":
        raise ValueError("OSM road file must be a GeoJSON FeatureCollection")
    features = []
    for feature in data.get("features", []):
        geom = feature.get("geometry") or {}
        props = feature.get("properties") or {}
        if geom.get("type") not in ("LineString", "MultiLineString"):
            continue
        highway = props.get("highway")
        if highway not in ROAD_CLASSES:
            continue
        # Keep every major road plus named local roads. Optionally include all
        # unnamed residential streets for a much larger, slower import.
        if not props.get("name") and highway not in MAJOR_CLASSES:
            if not (include_unnamed_residential and highway == "residential"):
                continue
        props["source_ref"] = props.get("@id") or props.get("id")
        props["road_class"] = highway
        feature["properties"] = props
        features.append(feature)
    db = SessionLocal()
    try:
        stats = import_roads(db, features, "OpenStreetMap contributors (ODbL)", is_approx=False, is_demo=False)
        return {"source": "OpenStreetMap", "features_considered": len(features), **stats}
    finally:
        db.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fix-my-street", help="Fix My Street KML (.kml or .kml.gz)")
    ap.add_argument("--sahaaya", help="Sahaaya grievance CSV or CSV.GZ")
    ap.add_argument("--roads", help="OSM GeoJSON or GeoJSON.GZ")
    ap.add_argument("--include-unnamed-residential", action="store_true",
                    help="also import all unnamed residential streets (larger/slow import)")
    a = ap.parse_args()
    if not any((a.fix_my_street, a.sahaaya, a.roads)):
        ap.error("provide at least one of --fix-my-street, --sahaaya or --roads")
    init_db()
    results = []
    if a.fix_my_street:
        results.append(import_fix_my_street(a.fix_my_street))
    if a.sahaaya:
        results.append(import_sahaaya(a.sahaaya))
    if a.roads:
        results.append(import_osm_roads(a.roads, a.include_unnamed_residential))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
