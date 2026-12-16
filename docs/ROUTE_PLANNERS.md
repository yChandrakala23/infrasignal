# The two route planners: comparison and decision

Both planners were compared function by function in the code before deciding anything. **Neither was removed.** They answer different questions and each has things the other lacks.

| | "Plan a route" tab (`/citizen#plan`) | Smart route planner (`/route`) |
|---|---|---|
| Code | `app/routing_legacy.py`, `app/routers/routes.py`, `static/js/routes.js` | `app/routing/` package, `app/routers/route_planner.py`, `static/js/route.js` |
| API | `GET /api/public/routes`, `/api/public/routes/geocode`, `/api/public/reverse-geocode` | `GET /api/public/route`, `/api/public/geocode`, `/api/public/route/status` |
| Result | Up to 3 route cards, tagged quickest / recommended / fewest problems | The fastest route, the reported problems along it, and **one** alternative only if it passes fewer issue points |
| Turn-by-turn directions | **Yes** (OSRM steps, or built from the offline graph) | No |
| Travel modes | Car / walk / bike in the API; the page offers car only until walk and bike routing servers are configured | Car only |
| Optional traffic | Optional Google durations (environment variable) | None, and it says so |
| Problem weighting | Per category and per mode, recency-weighted | From the number of people who reported (1-3 low, 4-7 medium, 8+ high), blockage raised one level |
| Transparency | A plain-English comparison line | Lists every assumption with each answer; says "no alternative" rather than inventing one |
| Offline engine | Local graph from the road segments | Graph engine from the road segments |
| Place search | Nominatim plus road search; reverse geocoding | Coordinates, roads and wards in the database first; Nominatim only if `ONLINE_GEOCODING` is not `0` |
| Abuse control | Per-address limiter | Shared limiters for geocode and route |

## Decision

Keep both and link them. What was done:

* the public portal's tab bar already links to `/route`; the "Plan a route" panel now also points to it, and `/route` points back to the tab;
* the API paths do not clash (the old planner's address search lives at `/api/public/routes/geocode`; the new planner owns `/api/public/geocode`);
* the shared road segments mean both planners get the KGIS roads added in this release.

**Why not merge:** a merge would mean choosing one weighting rule for problems (per-mode recency weights, or report-count severity), one result shape and one page. That changes what users see and what the tests of both planners assert, so it is a design decision for the team. If you decide to merge, the safest path is to keep `app/routing/` as the engine and port into it: turn-by-turn steps, the walk/bike modes and reverse geocoding.

**Known behaviour:** the first request to the old planner after the server starts builds its road graph in memory (about 25 s with the 121,586 road segments of the full database; later requests take about 0.1 s). The new planner built its graph in under a second in the same test.

**Not verified here:** OSRM (the sandbox blocks it), Nominatim, Google durations, and real driving times. Both planners were run on the offline graph only.
