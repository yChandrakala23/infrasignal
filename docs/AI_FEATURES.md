# AI features: complaint classification and Smart Route Planner

Added in round 6. Both features are small, inspectable methods, and this page says what was measured and what was not.

## 1. NLP road-complaint classification

**What it does.** A citizen writes a complaint in free text. The text classifier suggests one of five categories (pothole, road blockage,
waterlogging, construction/roadwork, damaged road) or "other / not a road problem". On the report form the suggestion appears while the
citizen types ("This looks like: Pothole, 72% sure. Use this"). The citizen can accept it, pick another type, or choose
"Suggest from my description", in which case the server uses the model's answer only if it is confident.

**Method.** TF-IDF features (word 1-2-grams and character 2-5-grams, which tolerates typos and romanised words) and a logistic regression
(`backend/app/complaint_nlp.py`). It trains itself in about 3 seconds the first time it is needed and is deterministic; no model file is
committed. Training data: `backend/data/complaints_nlp/` (see its README for labelling rules).

**It is allowed to say "I don't know".** The model keeps a confidence threshold (currently 30%, chosen by cross-validation on the
training data only; override with `COMPLAINT_NLP_THRESHOLD`). Below it, no category is assigned: the report is stored as "Other" with the source
`needs_review` and appears under *All reports > Category sorting > Needs a person to sort*. Text mostly in Kannada, Hindi or another non-Latin script
is refused (`unsupported_language`) because the model has no basis to read it.

**Humans stay in charge.** `reports.category` is what the rest of the system uses. The model's guess, confidence and the source of the category
(`citizen`, `ai_auto`, `needs_review`, `staff`) are stored next to it. Staff can correct any category (`POST /api/authority/reports/{id}/category`);
the correction is audited with what the model had said, and reports are re-clustered. The Evaluation page shows how often staff and citizens agree
with the model on real reports, so the system's own accuracy can be measured once real reports exist.

**Measured result (held-out test set, 162 complaints, regenerate with `python scripts/run_evaluation.py`).**

| | |
|---|---|
| Accuracy (all six classes) | 92.6 % (95 % bootstrap interval 88.3 % to 96.3 %) |
| Macro F1 | 92.9 % |
| Hand-written keyword rules, same test set | 80.2 % |
| Always answering the commonest class | 25.3 % |
| Live behaviour: complaints accepted without a person | 84.6 % of complaints, 94.2 % correct among them |
| Sent to a person (too uncertain) | 25 of 162 |
| End to end, counting the uncertain ones as wrong | 79.6 % |
| Overlap between training and test text | 0 exact copies, 0 near copies |

Per-category precision and recall (86-100 %), the confusion matrix, accuracy by kind of wording (typos, informal, short, two problems in one
complaint, boundary cases) and the list of wrongly classified test complaints are on the Evaluation page of the government module.

**What this does NOT show.**

* Both the training and the test complaints were written by the developers with an AI assistant. They are **not real citizen text**. Real
  complaints will be messier, so 92.6 % is an optimistic sanity check, not a field accuracy. Do not quote it as "the AI is 93 % accurate".
* English only. Only 2 test complaints use romanised Kannada, so nothing can be said about Kannada or Hindi.
* The test set has about 24 complaints per category; one complaint moves a category score by about 4 points.
* A complaint describing two problems gets one label. Photos are not used.
* The model does not "understand" complaints. It matches wording to the examples it was trained on. Anything unlike them can be wrong, and a
  confident wrong answer is possible (the Evaluation page lists the wrong ones from the test set, some with 40 % confidence).
* The test set was looked at once after the model was built and the settings were fixed; nothing was tuned on it afterwards. If you change the model or the data,
  write fresh test examples, or the numbers stop meaning what they say.

**New categories.** `road_blockage` and `construction_roadwork` were added to the report categories (existing categories are unchanged).
Clustering treats `construction_roadwork` like `incomplete_work` and keeps `road_blockage` in its own group. Database migration `0006` adds the
five report columns.

**API.** `POST /api/public/classify` (form field `text`, rate-limited, nothing stored), `GET /api/public/classifier` (what the model is and cannot do),
`POST /api/reports` accepts `category=auto`.

## 2. InfraSignal Smart Route Planner

**What it does.** `/route` (also linked from the citizen portal). Enter a start and a destination (place name, "lat,lon", or tap the map). It shows:

1. the fastest route found by the routing engine;
2. the open issues reported to InfraSignal within 35 m of it;
3. each issue's type, severity (low/medium/high), number of reports and position along the route;
4. an alternative route that passes fewer issue points, if one exists within max(15 min, 75 %) extra road time;
5. the estimated travel time of both routes;
6. the time saved, or the extra time, by taking the alternative, on the road alone and after counting the delay assumed for the issues.

If there is no issue on the fastest route, it says so (and that this is not proof the road is fine). If no better alternative exists, it says
that, rather than inventing one.

**Routing engines** (`backend/app/routing/engines.py`, selected by `ROUTING_ENGINE=auto|osrm|graph`, default `auto`).

* **OSRM** (primary). Quickest route plus OSRM's own alternatives, plus routes forced through a point 400-800 m to the side of each worst issue.
  Knows one-way streets and turn restrictions from OpenStreetMap. Set `OSRM_URL` to your own server; the default is the free public demo server
  (`router.project-osrm.org`), which has no uptime promise and a fair-use policy.
* **Offline road graph** (fallback). Dijkstra on the road segments stored in the database. It ignores one-way streets, turn restrictions and
  signals, treats roads passing within 8 m as joined, and uses fixed speeds per road class. The demonstration database has only about 22
  hand-placed approximate roads, so this only works properly after real roads are loaded (`python -m scripts.fetch_osm_roads`).
  In `auto` mode it is used when OSRM cannot be reached, and the page says so.

**Place search** (`backend/app/routing/geocode.py`). Coordinates, then roads and wards stored in InfraSignal, then Nominatim (OpenStreetMap search) if
`ONLINE_GEOCODING` is not `0`. Nominatim receives only the typed text; the app sends an identifying User-Agent (set `NOMINATIM_USER_AGENT` with a
contact address), makes at most one request per second, caches answers for an hour and drops results outside Bengaluru. For heavy use, run your own
Nominatim.

**How issues are scored.**

* Open clusters and unclustered reports from the last 180 days, not closed, rejected or marked repaired.
* Severity: the cluster severity InfraSignal already computes (from the number of reports: 1-3 low, 4-7 medium, 8+ high); a lone report is low; a road blockage is raised one level.
* **Assumed delay** per issue (`issues.py`, override with `ROUTE_DELAY_JSON`), for example pothole 10/25/45 s, waterlogging 60/180/420 s, road
  blockage 120/300/900 s (low/medium/high). **These numbers are assumptions made for this project. They are not measured.**
* Adjusted time = engine travel time + assumed delays. Cost for choosing the alternative = adjusted time + 60 s per severity point
  (low 1, medium 3, high 8).

**What this does NOT do.**

* No live traffic. Travel times are the engine's free-flow estimate; Bengaluru trips are usually slower. The comparison is about road problems only.
* Only issues citizens reported are known. Unreported damage, and roads nobody uses the app on, look clean.
* GPS positions of reports are often 10-30 m off, so an issue near a junction can be matched to the wrong street or missed.
* "Time saved" depends on the assumed delays. Change them and the answer changes; the page lists them next to every result.
* Not navigation: no turn-by-turn directions, and the offline graph can propose a wrong-way street.

**Tested** (`backend/tests/test_z6_route_planner.py`, 24 tests): on a synthetic grid city, the graph engine's fastest route, issue matching
distance, ignoring closed/old issues, avoiding a blockage, the arithmetic of the comparison, a minor issue not justifying a long detour, a network
with no alternative, input validation; OSRM parsing, via-point requests, error messages and fallback with a **mocked HTTP transport**; Nominatim with a mocked
transport (identifying User-Agent, viewbox, dropping non-Bengaluru results, degrading to a note when unreachable); the HTTP API including rate limits.

**Not tested:** a live OSRM server (public or self-hosted), live Nominatim, routing over real OpenStreetMap roads. The sandbox this was built in can
reach neither. The OSRM request and response format follows the OSRM HTTP API documentation (`/route/v1/driving/{lon,lat;...}`, `geometries=geojson`,
`alternatives=true`), but nobody has yet run it against a real server. **Before showing it to anyone, run one trip on your own machine with internet access** (see below).

## Trying it on your computer

```powershell
# Route planner against the real OSRM demo server and OpenStreetMap search (needs internet):
$env:ROUTING_ENGINE = "auto"; $env:ONLINE_GEOCODING = "1"
$env:NOMINATIM_USER_AGENT = "InfraSignal-student-project (your-email@example.com)"
uvicorn app.main:app
# open http://localhost:8000/route, enter "Indiranagar" and "Koramangala", press Find routes.
# Issues appear only where reports exist. The demonstration reports are placed around the centre; submit a few reports along a road you are testing.
```

If the first trip fails, the page shows the reason (the OSRM server could not be reached, no route, and so on); that message is the diagnosis to send back.
