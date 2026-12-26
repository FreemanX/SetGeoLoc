"""Road-route planning for the movement simulation, via OSRM.

One "leg" is a road route from the current position to a destination
whose distance scales with the simulation speed (see leg_distance_m).
Caveats:

- router.project-osrm.org is a free demo server with no SLA; it can be
  slow, rate-limited or unavailable, which is why every failure falls
  back to free wandering in the player (movement.py).
- The driving profile follows drivable roads: it may use one-way streets
  and roads a pedestrian could not take, and it snaps to the nearest
  road, so the first step of a leg can jump.
- The demo usage policy asks for sequential requests; the player
  requests one leg at a time, from its own thread only.

The HTTP fetch is injectable, so tests run offline and deterministic.
"""

import logging
import math

from .movement import destination_point

_LOGGER = logging.getLogger(__name__)

# App identity for public HTTP APIs. Nominatim's usage policy asks for
# an identifying User-Agent; the OSRM demo server gets the same.
USER_AGENT = "set-geo-loc/0.1 (open-source testing tool)"

OSRM_BASE_URL = "https://router.project-osrm.org/route/v1/driving"

# Named routing profiles the app can switch between. Every endpoint is
# OSRM-compatible, so plan_leg/plan_route work unchanged. "driving" is
# the existing default; foot and bike use the public OSM.de instances.
ROUTING_PROFILES = {
    "driving": OSRM_BASE_URL,
    "foot": "https://routing.openstreetmap.de/routed-foot/route/v1/foot",
    "bike": "https://routing.openstreetmap.de/routed-bike/route/v1/bike",
}

# One leg targets a destination whose straight-line distance scales with
# the simulation speed: speed_kmh * LEG_METERS_PER_KMH, randomized +/-20%
# and clamped to a sane range, so a leg lasts a few minutes at any speed
# (a fast cyclist gets long legs, a walker gets short ones).
LEG_METERS_PER_KMH = 120.0
LEG_JITTER = 0.20
LEG_MIN_M = 300.0
LEG_MAX_M = 5000.0


def leg_distance_m(speed_kmh, rng):
    """Target leg distance for a speed: ~7 minutes of travel, +/-20%."""
    base = max(0.1, speed_kmh) * LEG_METERS_PER_KMH
    jitter = rng.uniform(-LEG_JITTER, LEG_JITTER)
    return max(LEG_MIN_M, min(LEG_MAX_M, base * (1.0 + jitter)))


def _request_route(url, fetch_json):
    """Fetch one OSRM route; return [(lat, lon), ...] or None.

    None covers every failure mode (network error, HTTP error, malformed
    response, a route with fewer than two points).
    """
    try:
        payload = fetch_json(url, {"User-Agent": USER_AGENT})
        coordinates = payload["routes"][0]["geometry"]["coordinates"]
        # OSRM geojson is [lon, lat]; the player works in (lat, lon).
        points = [(float(lat), float(lon)) for lon, lat in coordinates]
    except Exception as exc:
        _LOGGER.warning("route planning failed: %s", exc)
        return None
    if len(points) < 2:
        return None
    return points


def plan_leg(latitude, longitude, rng, fetch_json, speed_kmh=10.0, base_url=None):
    """Plan one leg of road following from the given position.

    The destination sits at leg_distance_m(speed_kmh) from the start on
    a random bearing. Returns the route as a list of (lat, lon) points,
    or None when the request fails in any way (network error, HTTP error,
    malformed response); the caller then wanders for this leg.

    base_url overrides the OSRM route endpoint (defaults to
    OSRM_BASE_URL); it must be a full ".../route/v1/driving" style base.
    """
    base = base_url or OSRM_BASE_URL
    bearing = rng.uniform(0.0, 2.0 * math.pi)
    distance_m = leg_distance_m(speed_kmh, rng)
    dest_lat, dest_lon = destination_point(latitude, longitude, bearing, distance_m)
    url = (
        f"{base}/{longitude:.6f},{latitude:.6f};"
        f"{dest_lon:.6f},{dest_lat:.6f}"
        "?overview=full&geometries=geojson"
    )
    return _request_route(url, fetch_json)


def plan_route(latitude, longitude, dest_latitude, dest_longitude, fetch_json,
               base_url=None):
    """Plan a road route between two points.

    Returns the route as a list of (lat, lon) points, or None when the
    request fails in any way; a destination run then moves toward the
    destination in a straight line for that leg.

    base_url overrides the OSRM route endpoint (defaults to
    OSRM_BASE_URL).
    """
    base = base_url or OSRM_BASE_URL
    url = (
        f"{base}/{longitude:.6f},{latitude:.6f};"
        f"{dest_longitude:.6f},{dest_latitude:.6f}"
        "?overview=full&geometries=geojson"
    )
    return _request_route(url, fetch_json)
