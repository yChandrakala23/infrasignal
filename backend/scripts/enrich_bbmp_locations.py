"""Conservatively enrich missing BBMP road/location text from original descriptions.
Dry-run by default; pass --apply to persist. Never overwrites verified or populated fields.
"""
import argparse
import re
from collections import Counter

from app.db import SessionLocal
from app.models import Roadwork
from app.textnorm import road_names_in_text

HTML = re.compile(r"<[^>]+>")
SPACE = re.compile(r"\s+")
# Only retain location phrases with an explicit spatial cue; avoid inferring a place from arbitrary nouns.
LOCATION_PATTERNS = [
    re.compile(r"\bfrom\s+(.{3,220}?)(?=\s+(?:in\s+ward|of\s+.+?\s+sub\s*division|under\s+|during\s+|for\s+the\s+year)|[.;]|$)", re.I),
    re.compile(r"\b(?:at|near|opposite|beside)\s+(.{3,120}?)(?=\s+(?:in\s+ward|of\s+.+?\s+sub\s*division|under\s+|during\s+|for\s+the\s+year)|[.;]|$)", re.I),
    re.compile(r"\bin\s+([A-Z0-9][A-Za-z0-9 .,'&()/-]{2,100}?(?:layout|colony|nagar|village|palya|extension|garden|cross))\b", re.I),
]
GENERIC = re.compile(r"^(?:the |ward |all |various |entire |different )?(?:ward limits|ward areas|all wards|ward no\.?\s*\d+|bbmp limits)$", re.I)


def clean_description(value):
    value = HTML.sub(" ", value or "")
    value = value.replace("&amp;", "&").replace("\xa0", " ")
    return SPACE.sub(" ", value).strip(" ,;:-")


def extract_location(description):
    text = clean_description(description)
    for rx in LOCATION_PATTERNS:
        m = rx.search(text)
        if not m:
            continue
        if rx.pattern.startswith("\\bfrom"):
            value = f"From {m.group(1).strip(' ,;:-')}"
        else:
            value = m.group(1).strip(" ,;:-")
        value = SPACE.sub(" ", value).strip()
        if len(value) >= 4 and not GENERIC.match(value):
            return value[:300]
    return None


def enrich_values(description, current_road=None, current_location=None, verified_fields=None):
    verified_fields = verified_fields or {}
    road = current_road
    location = current_location
    if not road and "road_name_extracted" not in verified_fields:
        names = road_names_in_text(clean_description(description), limit=1)
        road = names[0] if names else None
    if not location and "location_text" not in verified_fields:
        location = extract_location(description)
    return road, location


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write enrichment to the database")
    args = parser.parse_args()
    db = SessionLocal()
    try:
        q = db.query(Roadwork).filter(Roadwork.data_origin == "bbmp_open_data")
        rows = q.all()
        counts = Counter(total=len(rows))
        examples = []
        for w in rows:
            verified = w.verified_fields if isinstance(w.verified_fields, dict) else {}
            road, location = enrich_values(w.description, w.road_name_extracted, w.location_text, verified)
            if not w.road_name_extracted and road:
                counts["road_would_fill"] += 1
                if len(examples) < 8: examples.append({"id": w.id, "field": "road_name_extracted", "value": road})
                if args.apply: w.road_name_extracted = road
            if not w.location_text and location:
                counts["location_would_fill"] += 1
                if len(examples) < 8: examples.append({"id": w.id, "field": "location_text", "value": location})
                if args.apply: w.location_text = location
        if args.apply:
            db.commit()
        print({**dict(counts), "examples": examples, "mode": "APPLIED" if args.apply else "DRY RUN (database unchanged)"})
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

if __name__ == "__main__":
    main()
