"""Public route planning API.  No login required.  Read-only."""

import os
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session
from ..db import get_db
from .. import routing_legacy as routing, spatial
from ..security import hash_secret

router = APIRouter(tags=["routes"])

MIN_TRIP_M = routing.MIN_TRIP_M
MAX_TRIP_M = routing.MAX_TRIP_M


def _bbox():
    return routing.ROUTING_BBOX  # (lat_min, lat_max, lon_min, lon_max) — read from env


def _check_point(lat, lon, what):
    bbox = _bbox()
    if not (bbox[0] <= lat <= bbox[1] and bbox[2] <= lon <= bbox[3]):
        raise HTTPException(
            422,
            f"The {what} is outside {routing.ROUTING_CITY}. "
            f"Expected latitude {bbox[0]}–{bbox[1]}, longitude {bbox[2]}–{bbox[3]}.",
        )


# ---------------------------------------------------------------------------
# GET /api/public/routes
# ---------------------------------------------------------------------------


@router.get("/api/public/routes")
def plan_routes(
    request: Request,
    from_lat: float,
    from_lon: float,
    to_lat: float,
    to_lon: float,
    max_routes: int = Query(3, ge=1, le=3),
    provider: str = Query("", pattern="^(auto|osrm|local|)$"),
    mode: str = Query("car", pattern="^(car|walk|bike)$"),
    db: Session = Depends(get_db),
):
    """
    Return 2–3 alternative routes between two points.

    Each route includes:
    - `duration_min`, `distance_km`
    - `issues` — citizen-reported road problems along the route (recency-weighted)
    - `geometry` — GeoJSON LineString for map display
    - `steps`    — turn-by-turn instructions
    - `tags`     — e.g. "recommended", "quickest", "fewest_problems"
    - `vs_quickest` — plain-English comparison sentence

    Query parameters
    ----------------
    mode:     car (default) | walk | bike
              Affects speeds, OSRM profile, and how problem categories are weighted.
    provider: auto (default) | osrm | local
    """
    _check_point(from_lat, from_lon, "start")
    _check_point(to_lat, to_lon, "destination")

    trip = spatial.haversine_m(from_lat, from_lon, to_lat, to_lon)
    if trip < MIN_TRIP_M:
        raise HTTPException(
            422,
            f"Start and destination are only {trip:.0f} m apart — choose points at least {MIN_TRIP_M} m apart.",
        )
    if trip > MAX_TRIP_M:
        raise HTTPException(
            422,
            f"Start and destination are {trip / 1000:.1f} km apart (straight line). "
            f"This tool covers trips up to {MAX_TRIP_M // 1000} km.",
        )

    # Shared, bucketed rate limiter (correct across multiple requests in the same minute)
    client = hash_secret(request.client.host if request.client else "unknown")
    limit = int(os.getenv("ROUTE_RATE_PER_MIN", 20))
    if not routing.check_rate(client, limit):
        raise HTTPException(
            429, "Too many route requests — please wait a minute and try again."
        )

    try:
        return routing.plan(
            db,
            (from_lat, from_lon),
            (to_lat, to_lon),
            max_routes,
            provider or os.getenv("ROUTING_PROVIDER", "auto"),
            mode,
        )
    except routing.NoRoute as e:
        raise HTTPException(404, str(e))
    except routing.RoutingUnavailable as e:
        raise HTTPException(503, str(e))


# ---------------------------------------------------------------------------
# GET /api/public/routes/geocode  — landmark / address search
# ---------------------------------------------------------------------------


@router.get("/api/public/routes/geocode")
def geocode_place(
    q: str = Query(..., min_length=2),
    lat_hint: float = Query(None),
    lon_hint: float = Query(None),
    request: Request = None,
):
    """
    Geocode a place name or address using Nominatim (OpenStreetMap).

    Returns up to 5 results, each with `name`, `lat`, `lon`, `type`.
    Results are biased toward the city bounding box when lat_hint/lon_hint are provided.

    This endpoint is intentionally simple and falls back to an empty list rather than
    raising an error, so the frontend can degrade gracefully.
    """
    if request:
        client = hash_secret(request.client.host if request.client else "unknown")
        # geocoding is cheaper than routing — allow more per minute
        gc_limit = int(os.getenv("GEOCODE_RATE_PER_MIN", 30))
        if not routing.check_rate(client + ":geocode", gc_limit):
            raise HTTPException(
                429, "Too many geocode requests — please wait a minute."
            )
    return routing.geocode(q, lat_hint, lon_hint)


# ---------------------------------------------------------------------------
# GET /api/public/reverse-geocode  — pin → place name
# ---------------------------------------------------------------------------


@router.get("/api/public/reverse-geocode")
def reverse_geocode(
    lat: float = Query(...),
    lon: float = Query(...),
    request: Request = None,
):
    """
    Reverse-geocode a map pin to a human-readable place name.
    Returns {"name", "road", "neighbourhood", "display_name", "lat", "lon"} or null.
    Used by the report form to auto-fill the landmark field when the user taps the map.
    """
    if request:
        client = hash_secret(request.client.host if request.client else "unknown")
        rg_limit = int(os.getenv("GEOCODE_RATE_PER_MIN", 30))
        if not routing.check_rate(client + ":revgeo", rg_limit):
            raise HTTPException(429, "Too many requests — please wait a minute.")
    result = routing.reverse_geocode(lat, lon)
    if result is None:
        return None
    return result
