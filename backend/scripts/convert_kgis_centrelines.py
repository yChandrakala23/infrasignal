"""Convert the BBMP/KGIS 'BBMP_Road_Centre_Lines' KML (95 MB, in BBMP_ward_information.zip) to GeoJSON that
`scripts/load_roads.py` / `app.roads.import_roads` can read. Streams the file, so memory stays small.

    python -m scripts.convert_kgis_centrelines KML_FILE OUT.geojson [--limit N]

Keeps only: KGISRoad_CentrelineID (as source_ref), Road_CentrelineName (as name, when present), Road_Class, Road_Type,
Road_Surface and the line geometry. The KGIS codes are kept as the raw code strings; this script does NOT invent a
meaning for them. Prints how many lines are named so you can judge the file before loading it."""
import argparse, json, sys, xml.etree.ElementTree as ET

KEEP = {"KGISRoad_CentrelineID": "source_ref", "Road_CentrelineName": "name", "Road_Class": "kgis_road_class",
        "Road_Type": "kgis_road_type", "Road_Surface": "kgis_road_surface", "KGISWardID": "kgis_ward_id"}


def convert(src, out, limit=None):
    n = named = bad = 0
    classes = {}
    with open(out, "w", encoding="utf-8") as fo:
        fo.write('{"type":"FeatureCollection","features":[')
        first = True
        for _, el in ET.iterparse(src, events=("end",)):
            if not el.tag.endswith("Placemark"):
                continue
            props = {}
            for sd in el.iter():
                if sd.tag.endswith("SimpleData") and sd.get("name") in KEEP:
                    v = (sd.text or "").strip()
                    if v:
                        props[KEEP[sd.get("name")]] = v
            co = next((c.text for c in el.iter() if c.tag.endswith("coordinates")), None)
            pts = []
            for tok in (co or "").split():
                p = tok.split(",")
                if len(p) >= 2:
                    pts.append([round(float(p[0]), 7), round(float(p[1]), 7)])
            el.clear()
            if len(pts) < 2:
                bad += 1; continue
            n += 1
            named += "name" in props
            classes[props.get("kgis_road_class", "?")] = classes.get(props.get("kgis_road_class", "?"), 0) + 1
            fo.write(("" if first else ",") + json.dumps({"type": "Feature", "properties": props,
                     "geometry": {"type": "LineString", "coordinates": pts}}, separators=(",", ":")))
            first = False
            if limit and n >= limit:
                break
        fo.write("]}")
    return {"lines": n, "with_name": named, "skipped_bad_geometry": bad, "road_class_codes": classes}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("src"); ap.add_argument("out"); ap.add_argument("--limit", type=int)
    a = ap.parse_args(); print(json.dumps(convert(a.src, a.out, a.limit), indent=2))
