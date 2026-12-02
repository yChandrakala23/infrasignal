"""InfraSignal Smart Route Planner: compares the quickest route with the best way round reported road issues.

What is shown for a trip
  1. the fastest route the routing engine finds
  2. the reported issues within ROUTE_ISSUE_MATCH_M (default 35 m) of that route, with type, severity and how many people reported them
  3. an alternative route that passes fewer or less severe issues, if one exists within a reasonable detour
  4. the travel time of both routes, and the time saved or added

How the alternative is chosen
  Every candidate route (the engine's own alternatives, plus routes forced to bend away from each issue) is scored the same way:
      adjusted time = engine travel time + assumed delay for every issue on the route          (see issues.DELAY_S)
      cost          = adjusted time + 60 s x severity points of the issues on the route        (ROUTE_RISK_S_PER_POINT)
  The alternative is the candidate with the lowest cost that passes strictly fewer severity points than the fastest route and is no
  more than max(15 min, 75 %) slower on the road. If there is none, no alternative is offered; the planner does not make one up.

What it cannot know
  Only issues that people reported to InfraSignal and that are still open are used. A road with no reports is not a road with no problems.
  There is no live traffic. Delays caused by issues are assumptions, listed with every answer.
"""
import os
from datetime import datetime
from . import geo, issues as iss
from .engines import EngineError, configured

MATCH_M = lambda: float(os.getenv("ROUTE_ISSUE_MATCH_M", 35))
RISK_S_PER_POINT = lambda: float(os.getenv("ROUTE_RISK_S_PER_POINT", 60))
MAX_KM = lambda: float(os.getenv("ROUTE_MAX_KM", 60))
MAX_DETOUR_S = lambda: float(os.getenv("ROUTE_MAX_DETOUR_S", 900))
MAX_DETOUR_FRACTION = lambda: float(os.getenv("ROUTE_MAX_DETOUR_FRACTION", 0.75))


class PlanError(Exception):
    def __init__(self, message, status=422, detail=None):
        super().__init__(message); self.message, self.status, self.detail = message, status, detail or []


def assumptions():
    t = iss.delay_table()
    return [
        "There is no live traffic. Times are the routing engine's estimate for a vehicle moving without congestion; real trips in Bengaluru are often slower.",
        f"Only open issues reported to InfraSignal in the last {iss.max_age_days()} days are used. A road with no reports is not proven to be in good condition.",
        f"An issue counts as 'on the route' when it is within {MATCH_M():.0f} m of it. Reports are placed by citizens' phones, which are often off by 10-30 m.",
        "Severity comes from how many people reported the issue (1-3 reports: low, 4-7: medium, 8 or more: high). A road blockage is raised one level.",
        "The delay for each issue is an assumption made for this project, not a measurement: " +
        "; ".join(f"{k.replace('_', ' ')} {t[k]['low']}/{t[k]['medium']}/{t[k]['high']} s" for k in ("pothole", "damaged_road", "waterlogging", "road_blockage", "construction_roadwork")) + " (low/medium/high).",
        f"The alternative is the route with the lowest 'adjusted time + {RISK_S_PER_POINT():.0f} s per severity point', provided it passes fewer issue points and is not more than max(15 min, 75 %) slower on the road.",
    ]


def fmt_time(s):
    s = abs(s)
    if s < 45:
        return "under a minute" if s >= 5 else "no time"
    m_ = round(s / 60)
    return f"{m_} min" if m_ < 60 else f"{m_ // 60} h {m_ % 60:02d} min"


class _Eval:
    def __init__(self, route, all_issues, table):
        self.route = route
        self.hits = iss.along_route(route.coords, all_issues, MATCH_M())
        self.exposure = iss.exposure(self.hits)
        self.delay_s = iss.delay_total_s(self.hits, table)
        self.adjusted_s = route.duration_s + self.delay_s
        self.cost = self.adjusted_s + RISK_S_PER_POINT() * self.exposure
        self.keys = {i.key for i, _, _ in self.hits}


def _issue_json(i, offset, along, route, table, extra=None):
    return {"id": i.key, "kind": i.kind, "category": i.category, "type": i.label, "severity": i.severity, "reports": i.count, "status": i.status,
            "lat": round(i.lat, 6), "lon": round(i.lon, 6), "offset_m": round(offset), "along_m": round(along), "assumed_delay_s": i.delay_s(table),
            "last_reported": i.last_seen, "road": i.road, "sample": i.sample, **(extra or {})}


def _route_json(ev, name, table, mark=None):
    r = ev.route
    sev = {"low": 0, "medium": 0, "high": 0}
    for i, _, _ in ev.hits:
        sev[i.severity] += 1
    return {"name": name, "engine": r.engine, "geometry": [[round(a, 6), round(b, 6)] for a, b in geo.simplify(r.coords)],
            "distance_m": round(r.distance_m), "travel_s": round(r.duration_s), "assumed_issue_delay_s": round(ev.delay_s), "adjusted_s": round(ev.adjusted_s),
            "issue_count": len(ev.hits), "severity_counts": sev, "issue_points": ev.exposure,
            "issues": [_issue_json(i, d, a, r, table, (mark or {}).get(i.key)) for i, d, a in ev.hits]}


def _distinct(cands, ref_coords, limit=0.97):
    kept = []
    for c in cands:
        if geo.shared_fraction(c.coords, ref_coords) > limit:
            continue
        if any(geo.shared_fraction(c.coords, k.coords) > limit and geo.shared_fraction(k.coords, c.coords) > limit for k in kept):
            continue
        if geo.backtrack_ratio(c.coords) > 0.15:
            continue
        kept.append(c)
    return kept


def plan(db, origin, dest, engine=None, engines=None, now=None):
    """origin, dest: (lat, lon). `engines` lets tests inject engines; otherwise ROUTING_ENGINE decides."""
    now = now or datetime.utcnow()
    km = geo.haversine_m(origin, dest) / 1000
    if km < 0.05:
        raise PlanError("The start and the destination are the same place.")
    if km > MAX_KM():
        raise PlanError(f"This trip is {km:.0f} km in a straight line. Trips up to {MAX_KM():.0f} km are supported.")
    engines = engines or configured(db, engine)
    table = iss.delay_table()
    problems, used, base = [], None, None
    for eng in engines:
        try:
            if hasattr(eng, "available") and not eng.available():
                problems.append(f"{eng.name}: no road data loaded"); continue
            base = eng.alternatives(origin, dest); used = eng
            break
        except EngineError as e:
            problems.append(f"{eng.name}: {e}")
    if not base:
        raise PlanError(problems[-1].split(": ", 1)[-1] if problems else "No routing engine is available.", 503, problems)
    fastest = min(base, key=lambda r: r.duration_s)
    cands = [r for r in base if r is not fastest]

    lat0, lat1, lon0, lon1 = geo.bbox(fastest.coords, 150)
    first_hits = iss.along_route(fastest.coords, iss.load_active(db, lat0, lat1, lon0, lon1, now), MATCH_M())
    warnings = []
    if first_hits:
        try:
            extra, warns = used.avoiding(origin, dest, [i for i, _, _ in first_hits], fastest)
            cands += extra; warnings += warns
        except EngineError as e:
            warnings.append(f"Could not look for a route around the issues: {e}")
    cands = _distinct(cands, fastest.coords)
    # load issues once more for the area every candidate covers, so a detour is not judged on missing data
    allpts = list(fastest.coords) + [p for c in cands for p in c.coords]
    lat0, lat1, lon0, lon1 = geo.bbox(allpts, 150)
    pool = iss.load_active(db, lat0, lat1, lon0, lon1, now)
    ef = _Eval(fastest, pool, table)
    evs = [_Eval(c, pool, table) for c in cands]

    alt = None
    if ef.hits:
        limit = max(MAX_DETOUR_S(), MAX_DETOUR_FRACTION() * fastest.duration_s)
        ok = [e for e in evs if e.exposure < ef.exposure and e.route.duration_s - fastest.duration_s <= limit]
        if ok:
            alt = min(ok, key=lambda e: (e.cost, e.route.duration_s))

    fastest_json = _route_json(ef, "Fastest route", table)
    out = {"origin": {"lat": origin[0], "lon": origin[1]}, "destination": {"lat": dest[0], "lon": dest[1]},
           "straight_line_km": round(km, 2),
           "engine": {**used.info(), "used": used.name, "fallbacks": problems},
           "fastest": fastest_json, "alternative": None, "comparison": None, "warnings": warnings,
           "assumptions": assumptions(), "generated_at": now.isoformat()}
    if not ef.hits:
        out["comparison"] = {"has_issues": False, "headline": "No open issues reported to InfraSignal were found along the fastest route. That does not mean the road is in good condition; it means nobody reported a problem on it."}
        return out
    if alt is None:
        why = "none of the routes the engine could find passes fewer issues within a reasonable detour" if evs else "the engine found no other route"
        out["comparison"] = {"has_issues": True, "alternative_found": False,
                             "headline": f"The fastest route passes {len(ef.hits)} reported issue{'s' if len(ef.hits) != 1 else ''}. No better alternative was found: {why}."}
        return out

    avoided = ef.keys - alt.keys
    new = alt.keys - ef.keys
    for i in fastest_json["issues"]:
        i["avoided_by_alternative"] = i["id"] in avoided
    alt_json = _route_json(alt, "Alternative route", table, {k: {"new_on_alternative": True} for k in new})
    base_diff = alt.route.duration_s - fastest.duration_s            # > 0: alternative is slower on the road
    saved = ef.adjusted_s - alt.adjusted_s                           # > 0: alternative is quicker once issue delays are counted
    n, a = len(ef.hits), len(avoided)
    road_txt = ("takes " + fmt_time(base_diff) + " longer on the road") if base_diff >= 45 else ("is " + fmt_time(base_diff) + " quicker on the road") if base_diff <= -45 else "takes about the same time on the road"
    net_txt = ("saves about " + fmt_time(saved)) if saved >= 45 else ("takes about " + fmt_time(saved) + " more") if saved <= -45 else "comes out about even"
    out["alternative"] = alt_json
    out["comparison"] = {"has_issues": True, "alternative_found": True, "issues_on_fastest": n, "issues_avoided": a, "issues_on_alternative": len(alt.hits),
                         "new_issues_on_alternative": len(new),
                         "extra_distance_m": round(alt.route.distance_m - fastest.distance_m),
                         "travel_time_difference_s": round(base_diff), "adjusted_time_difference_s": round(-saved),
                         "time_saved_s": round(saved),
                         "recommended": "alternative" if alt.cost < ef.cost else "fastest",
                         "headline": (f"The alternative avoids {a} of the {n} reported issue{'s' if n != 1 else ''} on the fastest route. It {road_txt}, "
                                      f"and once the delay assumed for the issues is counted it {net_txt}.")}
    return out
