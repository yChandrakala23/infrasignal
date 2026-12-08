# Route planning: alternatives with a road-problem comparison

Citizen portal > **Plan a route**. Pick a start and a destination (tap the map, use your location, or search a road name) and get **2-3 routes**, each with time, distance and the citizen-reported problems along it. API: `GET /api/public/routes`.

```
GET /api/public/routes?from_lat=12.9162&from_lon=77.59&to_lat=12.9162&to_lon=77.66[&max_routes=3][&provider=auto|osrm|local]
```

Returns `routes` (sorted by time; `A` is the quickest), each with `duration_min`, `distance_km`, `geometry` (GeoJSON line), `tags` (`quickest`, `fewest_problems`, `recommended`), `vs_quickest` (plain-language comparison) and `issues` (`problem_spots`, `reports`, `issue_score`, `issue_score_per_km`, `by_category`, `worst` = the 5 most serious spots). Also `recommended`, `recommendation`, `notes`.

## Where the routes come from

| Provider | What it is | When |
|---|---|---|
| `osrm` | An OSRM server, car profile. Asks for 3 alternatives; if it returns fewer, asks for extra routes **via** a point pushed sideways from the worst problem spot and from the middle of the route (offset = 8% of the trip length, between 450 m and 2.5 km, retried at about double that if OSRM snaps it back to the same road), keeps them only if they are really different (< 80% shared length) and not absurd (<= 1.5x time + 5 min, <= 1.6x distance). At most 6 extra requests per plan; rejected detours are logged at INFO level (`infrasignal.routing`). | default |
| `local` | A graph built from the `road_segments` table (lines are split where they cross). Three Dijkstra runs: quickest, quickest-but-avoiding-problems, and avoiding the roads the first two used. Works offline. | fallback, or `provider=local` |
| `auto` | OSRM first, `local` if OSRM cannot be reached (a note tells the user) | default in `.env.example` |

**The local graph is only as good as the road data.** The bundled SAMPLE roads are 22 hand-placed lines that mostly do not touch each other (only 6 pairs of them connect), so on sample data it usually gives one route. With real OSM roads loaded (`scripts/fetch_osm_roads.py`, named trunk-tertiary roads only) it works for main-road trips; side streets, one-way streets and turn restrictions are not modelled.

## How a route is scored (same for every provider)

A cluster or single report is "on the route" if it is within `ROUTE_BUFFER_M` (30 m) of the route line. Duplicates and dissolved clusters are ignored; reports of a *rejected* cluster count as single reports (same rule as the public map).

`weight = category weight x cluster-size factor`

* category weight: pothole, damaged road, waterlogging, incomplete work, recurring = 3; cracks = 1.5; other = 1; footpath, service lane = 0.5
* cluster-size factor: 1.0 for one report, +0.25 per extra report, capped at 3.0 (so a cluster of 5 potholes = 3 x 2.0 = 6.0)

`issue_score` is the sum of weights. **Recommended** = lowest `time + ROUTE_ISSUE_PENALTY_S (120 s) x issue_score`, among routes that are at most 1.3x + 3 min slower than the quickest. The numbers are deliberately simple so they can be explained and changed (`CAT_WEIGHT`, `ISSUE_PENALTY_S` in `app/routing.py`).

## Interpretation rules (shown to the user as notes)

* Problem spots are citizen reports, not confirmed faults; a route with no reports is not guaranteed smooth.
* OSRM times have no live traffic; local times come from assumed speeds per road class.
* Routes that pass SAMPLE reports say so.

## Settings (`.env`, all optional)

`ROUTING_PROVIDER`, `OSRM_URL`, `OSRM_TIMEOUT_S`, `ROUTE_BUFFER_M`, `ROUTE_ISSUE_PENALTY_S`, `ROUTE_RATE_PER_MIN` (default 20 per client per minute, in-process). See `.env.example`.

## Not yet verified

* **The real OSRM server was not reachable from the build environment.** The OSRM code is tested against a fake server (unit tests, and a real HTTP round trip to a local stand-in). Run once from a machine with internet: `curl "http://localhost:8000/api/public/routes?from_lat=12.9716&from_lon=77.5946&to_lat=12.9352&to_lon=77.6245&provider=osrm"`.
* The public OSRM demo server is for light use only. For a demo to the mentor it is fine; for anything more, run your own OSRM with a Karnataka extract.
* Map tiles and OSRM both need internet; the local graph and the scoring do not.

Tests: `pytest tests/test_routes.py` (13 tests, own throw-away database, never touches other tests' data).
