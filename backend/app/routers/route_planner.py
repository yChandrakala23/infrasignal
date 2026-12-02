"""Smart Route Planner API (public, no login). Rate-limited; nothing about the trip is stored."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session
from ..db import get_db
from ..deps import BBOX
from ..ratelimit import geocode_limiter, route_limiter
from ..routing import geocode as gc, planner
from ..routing.engines import configured

router = APIRouter(tags=["route planner"])


def _resolve(db, text, label):
    """'12.97,77.59' or a place name -> (lat, lon, label, other_matches)."""
    r = gc.search(db, text)
    if not r["places"]:
        note = (" " + r["notes"][0]) if r["notes"] else ""
        raise HTTPException(404, f"Could not find the {label} '{text.strip()[:80]}' in Bengaluru.{note}")
    p = r["places"][0]
    return (p["lat"], p["lon"]), {"label": p["label"], "lat": p["lat"], "lon": p["lon"], "source": p["source"],
                                  "other_matches": [x["label"] for x in r["places"][1:4]]}


@router.get("/api/public/geocode")
def geocode(request: Request, q: str = Query(..., min_length=2, max_length=120), db: Session = Depends(get_db)):
    """Place suggestions for what someone typed: coordinates, roads and wards stored here, then OpenStreetMap search if enabled."""
    geocode_limiter.check(request, "geocode")
    return gc.search(db, q)


@router.get("/api/public/route")
def route(request: Request, origin: str = Query(..., min_length=2, max_length=120), destination: str = Query(..., min_length=2, max_length=120),
          engine: str = Query("", pattern="^(|auto|osrm|graph)$"), db: Session = Depends(get_db)):
    """Fastest route, reported issues along it, and an alternative that avoids them. `origin` and `destination` are
    'lat,lon' or place names."""
    route_limiter.check(request, "route")
    o, o_info = _resolve(db, origin, "start")
    d, d_info = _resolve(db, destination, "destination")
    try:
        res = planner.plan(db, o, d, engine=engine or None)
    except planner.PlanError as e:
        raise HTTPException(e.status, e.message)
    res["origin"], res["destination"] = o_info, d_info
    return res


@router.get("/api/public/route/status")
def route_status(db: Session = Depends(get_db)):
    """Which engines are configured, and the assumptions the planner makes."""
    return {"engines": [e.info() for e in configured(db)], "online_place_search": gc.online_enabled(),
            "coverage_bbox": {"lat": [BBOX[0], BBOX[1]], "lon": [BBOX[2], BBOX[3]]}, "assumptions": planner.assumptions()}
