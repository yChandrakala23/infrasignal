"""Public route planning API. No login. Read-only: it never writes to the database."""
import os
import time
from collections import defaultdict, deque
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session
from ..db import get_db
from .. import routing, spatial
from ..deps import BBOX
from ..security import hash_secret

router = APIRouter(tags=["routes"])
_hits = defaultdict(deque)  # client hash -> request times (this process only; use a shared store if several workers run)
MIN_TRIP_M, MAX_TRIP_M = 150, 70_000


def _rate_limit(request: Request):
    limit = int(os.getenv("ROUTE_RATE_PER_MIN", 20))
    who = hash_secret(request.client.host if request.client else "unknown")
    now, q = time.time(), _hits[who]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "Too many route requests. Please wait a minute and try again.")
    q.append(now)


def _check_point(lat, lon, what):
    if not (BBOX[0] <= lat <= BBOX[1] and BBOX[2] <= lon <= BBOX[3]):
        raise HTTPException(422, f"The {what} is outside Bengaluru")


@router.get("/api/public/routes")
def plan_routes(request: Request, from_lat: float, from_lon: float, to_lat: float, to_lon: float,
                max_routes: int = Query(3, ge=1, le=3), provider: str = Query("", pattern="^(auto|osrm|local|)$"),
                db: Session = Depends(get_db)):
    """2-3 alternative routes between two points, each with time, distance and the citizen-reported problems along it."""
    _check_point(from_lat, from_lon, "start")
    _check_point(to_lat, to_lon, "destination")
    trip = spatial.haversine_m(from_lat, from_lon, to_lat, to_lon)
    if trip < MIN_TRIP_M:
        raise HTTPException(422, f"Start and destination are only {trip:.0f} m apart. Choose points at least {MIN_TRIP_M} m apart.")
    if trip > MAX_TRIP_M:
        raise HTTPException(422, "Start and destination are too far apart for this tool (70 km straight-line limit)")
    _rate_limit(request)
    try:
        return routing.plan(db, (from_lat, from_lon), (to_lat, to_lon), max_routes, provider or os.getenv("ROUTING_PROVIDER", "auto"))
    except routing.NoRoute as e:
        raise HTTPException(404, str(e))
    except routing.RoutingUnavailable as e:
        raise HTTPException(503, str(e))
