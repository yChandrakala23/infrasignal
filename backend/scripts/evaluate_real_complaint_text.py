"""Run the complaint classifier on REAL complaint text (the Sahaaya descriptions imported by import_complaint_descriptions).

  python -m scripts.evaluate_real_complaint_text [--out ../docs/REAL_TEXT_EVALUATION.md]

There are no gold labels for InfraSignal's six classes on this text. The only label is BBMP's own category, so this is a weak-label
check, not an accuracy figure: for complaints BBMP filed under road categories, how many does the model treat as a road problem;
for complaints filed elsewhere (garbage, street lights, stray dogs...), how many does it wrongly treat as a road problem."""
import argparse, collections, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.db import SessionLocal
from app import models as m
from app import complaint_nlp as nlp

ROAD_CATEGORIES = {"Road Maintenance(Engg)", "Road Infrastructure", "Major Roads"}


def evaluate(db):
    rows = db.query(m.ExternalIssue.external_id, m.ExternalIssue.category, m.ExternalIssue.description).filter(
        m.ExternalIssue.source == "sahaaya", m.ExternalIssue.description.isnot(None)).all()
    groups = {"road": collections.Counter(), "other_categories": collections.Counter()}
    by_class = {"road": collections.Counter(), "other_categories": collections.Counter()}
    n = {"road": 0, "other_categories": 0}
    examples = {"road_declined": [], "non_road_flagged": []}
    for cid, cat, text in rows:
        g = "road" if cat in ROAD_CATEGORIES else "other_categories"
        n[g] += 1
        r = nlp.classify(text)
        if r["status"] != "confident":
            groups[g][r["status"]] += 1
            if g == "road" and len(examples["road_declined"]) < 5 and r["status"] == "uncertain":
                examples["road_declined"].append({"id": cid, "text": text[:160]})
            continue
        kind = "confident_other" if r["category"] == "other" else "confident_road_problem"
        groups[g][kind] += 1; by_class[g][r["category"]] += 1
        if g == "other_categories" and kind == "confident_road_problem" and len(examples["non_road_flagged"]) < 5:
            examples["non_road_flagged"].append({"id": cid, "bbmp_category": cat, "predicted": r["category"], "text": text[:160]})
    return {"n": n, "groups": {k: dict(v) for k, v in groups.items()}, "by_class": {k: dict(v) for k, v in by_class.items()},
            "examples": examples, "model": nlp.MODEL_VERSION, "total": sum(n.values())}


def render(r):
    def pct(c, tot): return f"{100 * c / tot:.1f}%" if tot else "n/a"
    out = ["# Classifier on real complaint text", "",
           f"Model `{r['model']}`, trained only on the developer-written examples in `data/complaints_nlp/train.json`.",
           f"Text: {r['total']} real complaint descriptions from the public Sahaaya portal (PII masked). **BBMP's own category is the only label; "
           "there is no gold standard for InfraSignal's classes, so these are weak-label agreement rates, not accuracy.**", ""]
    for g, title in (("road", "Filed by BBMP under road categories (Road Maintenance, Road Infrastructure, Major Roads)"),
                     ("other_categories", "Filed under other categories (garbage, street lights, stray dogs, ...)")):
        tot = r["n"][g]; c = r["groups"][g]
        out += [f"## {title}", f"{tot} complaints", "", "| Outcome | Count | Share |", "|---|---:|---:|"]
        for k in ("confident_road_problem", "confident_other", "uncertain", "unsupported_language", "empty"):
            out.append(f"| {k.replace('_', ' ')} | {c.get(k, 0)} | {pct(c.get(k, 0), tot)} |")
        out += ["", "Confident road classes: " + (", ".join(f"{k} {v}" for k, v in sorted(r["by_class"][g].items(), key=lambda kv: -kv[1] if kv[0] != 'other' else 0) if k != "other") or "none"), ""]
    out += ["## How to read this",
            "- For road complaints, *confident road problem* is the agreement we want; *uncertain* means the model declined and a person decides (by design).",
            "- For other categories, *confident road problem* is a false alarm; *uncertain* and *confident other* are both acceptable.",
            "- Because the training text was written by the developers, real wording that differs (and non-English text) lowers confidence. This is the first test on real text.", ""]
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="../docs/REAL_TEXT_EVALUATION.md"); a = ap.parse_args()
    db = SessionLocal()
    try:
        res = evaluate(db)
    finally:
        db.close()
    Path(a.out).write_text(render(res), encoding="utf-8"); Path(a.out).with_suffix(".json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(render(res))
