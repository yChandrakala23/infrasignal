# Evaluation results

All documents, records and complaints used here are synthetic and were written by the developers. Scores show that the pipeline works on these examples. They are not an estimate of accuracy on real BBMP, KPPP or citizen data.

## Field extraction

- Table-style sample pack (extractor tuned on this): **100%** (116/116 values in 19 documents)
- Narrative set 1 (gaps fixed afterwards; not independent): **97%** (28/29 values in 6 documents)
- Narrative set 2 (never used for tuning): **66%** (19/29 values in 6 documents)

Document type accuracy: 97% over 31 documents.

## Matching (automatic links only)

| Task | Precision | Recall | F1 | TP/FP/FN |
|---|---|---|---|---|
| Document to work | 100% | 88% | 94% | 15/0/2 |
| Tender to work | 100% | 76% | 87% | 13/0/4 |
| Work to road | 100% | 75% | 86% | 15/0/5 |

Suggested hits among missed documents: 2/2. Fuzzy-only automatic links: 0.

## Clustering (85 complaints, 15 groups)

ARI 1.00, pairwise F1 100%.

| Variant | ARI | Pair F1 |
|---|---|---|
| Distance only (plain DBSCAN, 40 m) | 0.92 | 92% |
| + category rule | 1.00 | 100% |
| + category + text similarity | 1.00 | 100% |
| + category + text + time gap (full) | 1.00 | 100% |
| GPS noise 0 m | 1.00 | 100% |
| GPS noise 10 m | 1.00 | 100% |
| GPS noise 20 m | 0.88 | 89% |
| GPS noise 35 m | 0.42 | 43% |

## Complaint text classifier (251 training, 162 test examples)

Both the training examples and the test examples were written by the project developers (with an AI assistant), not collected from real citizens. The test examples were written separately from the training ones with different wording, typos and mixed complaints, and the script checks that none are copies. Even so, real complaints will be messier. Treat these scores as a sanity check that the method works, not as the accuracy you will get in the field.

- Test accuracy **93%** (95% interval 88% to 96%), macro F1 93%
- Baselines: hand-written keyword rules 80%; always the commonest class 25%
- Live behaviour (threshold 0.3): accepts 85% of complaints at 94% accuracy; 25 of 162 go to a person; end-to-end 80% counting those as wrong
- Train/test overlap: 0 exact copies, 0 near copies

| Category | Precision | Recall | F1 | Test n |
|---|---|---|---|---|
| pothole | 100% | 88% | 93% | 24 |
| road_blockage | 89% | 100% | 94% | 24 |
| waterlogging | 86% | 100% | 92% | 24 |
| construction_roadwork | 96% | 92% | 94% | 25 |
| damaged_road | 96% | 92% | 94% | 24 |
| other | 92% | 88% | 90% | 41 |

Confusion matrix (rows true, columns predicted: pothole, road_blockage, waterlogging, construction_roadwork, damaged_road, other)

    [21, 0, 1, 0, 0, 2]
    [0, 24, 0, 0, 0, 0]
    [0, 0, 24, 0, 0, 0]
    [0, 1, 0, 23, 0, 1]
    [0, 1, 0, 1, 22, 0]
    [0, 1, 3, 0, 1, 36]

By kind of wording: boundary 75% (n=8); informal 100% (n=9); multi_issue 83% (n=6); romanised 100% (n=2); short 100% (n=10); typo 100% (n=8); no_tag (plain complaints) 93% (n=126)

Limits:
- English only. Romanised Kannada appears in a handful of examples (for example 'gadde' for pothole); this is far too little to claim it works for Kannada or Hindi.
- Text in Kannada, Hindi or other scripts is refused rather than guessed.
- A complaint that describes two problems gets one label (the main one). The model is not a multi-label classifier.
- The test set has about 24 examples per road category and 41 'other'. With so few, one example moves a class score by about 4 points; the confidence interval shows the spread.
- 'Other' is a catch-all. Footpaths, streetlights, garbage, signage and parking are all inside it, so it was not tested for fine distinctions inside that group.
- The model uses text only. A photo of a pothole with the description 'see photo' cannot be classified.
- Low-confidence complaints are not classified at all; they go to a person. Accuracy figures for the accepted ones do not apply to the rest.

## Alerts

- long_running: 1 alerts, 0 false positives
- multiple_reports: 14 alerts, 0 false positives
- repeat_days: 9 alerts, 0 false positives
- surge: 1 alerts, 0 false positives
- unmatched_recurring: 14 alerts, 0 false positives
- Real groups with no alert: none

## Limitations

- Extraction: the first sample pack uses 'Label: value' tables and the extractor was tuned on it, so its 100% is not independent. Narrative set 1 was used to find and fix gaps (its post-fix score is not independent either). Only narrative set 2 was never used for tuning.
- Real scanned documents (skewed, stamped, handwritten, Kannada government documents) were not available. OCR and Kannada OCR (eng / kan / eng+kan) were tested only on pages the developers rendered themselves, including degraded versions; this shows the pipeline works, not how accurate it is on real documents.
- The optional LLM extraction pass and the optional multilingual sentence-embedding similarity were implemented but not run against live services here. All numbers above use the rule-based and TF-IDF paths.
- Matching: a link is only automatic on an exact identifier. Name, road and description similarity only suggests. The recall figures therefore deliberately exclude fuzzy-only cases, which are reported as 'suggested hits'.
- Clustering labels were assigned by the author when generating the complaints, so the clusters are cleaner than real life. The GPS-noise stress test shows how quickly scores fall once the data gets less tidy.
- Road geometry is a small hand-placed approximation (22 roads), not a surveyed centreline. Work-to-road linking is by road name and ward because roadwork records carry no coordinates.
- Alert analysis runs without road data, so segment-based rules (road hotspot) are not exercised.
