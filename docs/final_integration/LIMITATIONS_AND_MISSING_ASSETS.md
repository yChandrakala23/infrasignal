# Remaining limitations and missing assets

## Still pending from outside the project (not fabricated, not substituted)

| Asset | Status | Where it plugs in |
|---|---|---|
| **Real KPPP tender packages, BOQs and award/contract documents** | Still being collected by a team member. Only one tender notice PDF, one corrigendum PDF and four `.doc` tender documents exist | `/gov` > "KPPP tenders & BOQ", `app/kppp.py`, `app/boq.py`. Step-by-step: `docs/KPPP_PENDING.md` |

## Supplied after the earlier build, now integrated

| Asset | Result |
|---|---|
| YOLO road-damage weights | `models/yolov8n-rdd2022-pretrained.pt` (RDD2022, 4 classes) found inside `InfraSignal_dashcam_integrated.zip` and wired in. The earlier `best.pt` in Downloads is a crop-disease classifier and is still not used |
| KGIS road centrelines (101,092) | Loaded (`scripts/load_kgis.py`): 77,193 lines added, 23,896 already covered by OpenStreetMap, 3 invalid. See `COMPLETION_REPORT.md` |

## Known limitations

**Dashcam**
- The model has never been evaluated on a held-out set, and was not tested on Bengaluru dashcam footage. The precision/recall table in `docs/dashcam.md` comes from 25 photographs the model has probably seen in training and is only a way to choose the threshold. Do not quote accuracy figures for it.
- Detections are suggestions. Nothing reaches the public map without an officer's confirmation. Video processing speed on a laptop CPU was not measured for long videos (a 63-frame test took under a minute).
- Faces and number plates are not blurred in the stored frame crops (stated on the upload tab; crops are officer-only).

**Data**
- The four BBMP spending summary files do not state the period they cover, so none is shown as a financial year. They use 198-ward numbering. Their grand totals are Rs 23,241 crore, 21,103 crore and 2,137 crore (files A, B, C): totals with no work-level detail, not added to payments.
- The two older work-order files were imported after the ward regime (198) and payment year (2022-23, 2023-24) were proven from the data, but those labels are inferences: the files carry neither. Contractor names in all BBMP files are cut to 20 characters at source (10,053 rows warn about it) so one contractor can appear under several spellings.
- KGIS lines are mostly unnamed (1,043 of 101,092 have a name). KGIS road type/surface/class codes are stored but not decoded. The KGIS licence is not stated in the supplied pack. 97.2% of imported KGIS lines fall in the 198-ward polygon with the same ward number KGIS records; the rest are mostly near ward borders or reflect older boundaries.
- Where a road segment lies outside a ward map (about 1.0%, 0.4% and 0.5% of segments for the 198, 225 and 243 maps) it has no ward under that map and stays unassigned; nothing is guessed.
- Road-to-work links are inferred from road name plus ward and stay "suggested" unless the name is distinctive and the ward agrees ("auto"). Roadwork records carry no coordinates. An officer reviews links before the public sees them as verified.
- Real complaint text covers 1,923 of about 1.23 million Sahaaya complaints. It is never served by any public endpoint. Phone numbers and e-mail addresses are masked; **person names written inside free text are not masked** (they cannot be found reliably without damaging place names), so do not publish the raw text.
- The classifier was trained on developer-written examples; on real text it is confident for 41% of road complaints (`docs/REAL_TEXT_EVALUATION.md`).
- Document-type classification and tender matching are weak on the supplied BBMP tender documents; officer review is the safeguard.

**Platform**
- PostgreSQL/PostGIS was never run: the 11 PostGIS-only tests are skipped, not passed. Docker and Windows-specific steps were not run (this was built and tested on Linux).
- The public tile server, OSRM demo server and Nominatim are the defaults for maps, routing and place search. They need internet and have usage limits (set your own `OSRM_URL`). In the test sandbox they were blocked, so map backgrounds were grey and OSRM/Nominatim were not exercised.
- Two route planners coexist (`docs/ROUTE_PLANNERS.md`). Merging them is a design decision.
- The old planner builds its road graph on the first request after each start (about 25 s with the full database).
- `product-ui`'s visual redesign was not adopted by decision; only its Explore tab was brought in, in the existing look.
- Research prototype: not an official BBMP or GBA application.
