# Classifier on real complaint text

Model `tfidf-logreg-v1`, trained only on the developer-written examples in `data/complaints_nlp/train.json`.
Text: 1923 real complaint descriptions from the public Sahaaya portal (PII masked). **BBMP's own category is the only label; there is no gold standard for InfraSignal's classes, so these are weak-label agreement rates, not accuracy.**

## Filed by BBMP under road categories (Road Maintenance, Road Infrastructure, Major Roads)
490 complaints

| Outcome | Count | Share |
|---|---:|---:|
| confident road problem | 199 | 40.6% |
| confident other | 70 | 14.3% |
| uncertain | 214 | 43.7% |
| unsupported language | 7 | 1.4% |
| empty | 0 | 0.0% |

Confident road classes: pothole 66, construction_roadwork 56, waterlogging 35, damaged_road 28, road_blockage 14

## Filed under other categories (garbage, street lights, stray dogs, ...)
1433 complaints

| Outcome | Count | Share |
|---|---:|---:|
| confident road problem | 22 | 1.5% |
| confident other | 1181 | 82.4% |
| uncertain | 211 | 14.7% |
| unsupported language | 19 | 1.3% |
| empty | 0 | 0.0% |

Confident road classes: road_blockage 9, damaged_road 5, construction_roadwork 5, waterlogging 2, pothole 1

## How to read this
- For road complaints, *confident road problem* is the agreement we want; *uncertain* means the model declined and a person decides (by design).
- For other categories, *confident road problem* is a false alarm; *uncertain* and *confident other* are both acceptable.
- Because the training text was written by the developers, real wording that differs (and non-English text) lowers confidence. This is the first test on real text.
