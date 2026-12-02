# Labelled complaints for the text classifier

| File | What | Size |
|---|---|---|
| `train.json` | `{label: [text, ...]}` used to fit the model and to choose its settings (by cross-validation inside this file only) | 251 |
| `test.json` | `[[label, text, "tags"], ...]` never used for fitting or for choosing settings | 162 |

## Who wrote them

**The developers, with an AI assistant. These are not real citizen complaints.** The wording imitates what citizens write
(informal, with typos, short, mixed). The test examples were written separately from the training ones, using different phrasing, and the
evaluation script checks that no test text is a copy or near-copy (cosine similarity >= 0.8) of a training text. Real complaints will be messier,
so every score computed from this data is an optimistic sanity check, not a field accuracy.

The four example complaints from the project brief ("There is a huge pothole near the college entrance." and so on) are in the training file, so
they say nothing about generalisation.

## Labelling rules (label by the cause named in the text)

| Label | Use when the complaint is about |
|---|---|
| `pothole` | a distinct hole, pit or crater in the carriageway |
| `damaged_road` | general deterioration: cracks, peeling or worn surface, broken slabs, subsidence, eroded edge, broken speed breaker |
| `road_blockage` | the road or a lane cannot be used because of an obstruction: fallen tree or pole, debris, rubble, overturned or broken-down vehicle, protest |
| `waterlogging` | standing or flowing water on the road: flooding, overflowing drain or sewage, stagnant water |
| `construction_roadwork` | works in progress or abandoned: digging, trenches, pipeline or cable work, metro or flyover work, barricades, material heaps. Works that block a lane are still `construction_roadwork` (the cause decides) |
| `other` | anything else: streetlights, garbage, signals, buses, footpaths, parking, signage, noise, stray animals, questions, greetings, gibberish |

A complaint naming two problems gets the main one (`multi_issue` tag in the test file). Items that look road-related but belong to `other`
(footpath tiles, faded markings, parked cars) carry the `boundary` tag.

## Tags in `test.json`

`typo`, `informal`, `short`, `multi_issue`, `boundary`, `romanised` (Kannada words in Latin letters; only 2 examples, far too few to conclude anything).
The evaluation reports accuracy per tag.

## Adding more data

Add real, anonymised complaints with a label from a person (never a label copied from the model), put them in `test.json` first to measure, then in
`train.json` when you want the model to learn from them. Re-run `python scripts/run_evaluation.py`.
