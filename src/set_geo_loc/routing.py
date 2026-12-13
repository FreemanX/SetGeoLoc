"""Road-route planning for the movement simulation, via OSRM.

One "leg" is a road route from the current position to a destination
800-1500 m away on a random bearing. Caveats:

- router.project-osrm.org is a free demo server with no SLA; it can be
  slow, rate-limited or unavailable, which is why every failure falls
  back to free wandering in the player (cityrun.py).
- The driving profile follows drivable roads: it may use one-way streets
  and roads a pedestrian could not take, and it snaps to the nearest
  road, so the first step of a leg can jump.
- The demo usage policy asks for sequential requests; the player
  requests one leg at a time, from its own thread only.

The HTTP fetch is injectable, so tests run offline and deterministic.
"""

import math

from .cityrun import destination_point

# App identity for public HTTP APIs. Nominatim's usage policy asks for
# an identifying User-Agent; the OSRM demo server gets the same.
USER_AGENT = "set-geo-loc/0.1 (open-source testing tool)"

OSRM_BASE_URL = "https://router.project-osrm.org/route/v1/driving"
LEG_MIN_M = 800.0
LEG_MAX_M = 1500.0


def plan_leg(latitude, longitude, rng, fetch_json):
    """Plan one leg of road following from the given position.

    Returns the route as a list of (lat, lon) points, or None when the
    request fails in any way (network error, HTTP error, malformed
    response); the caller then wanders for this leg.
    """
    bearing = rng.uniform(0.0, 2.0 * math.pi)
    distance_m = rng.uniform(LEG_MIN_M, LEG_MAX_M)
    dest_lat, dest_lon = destination_point(latitude, longitude, bearing, distance_m)
    url = (
        f"{OSRM_BASE_URL}/{longitude:.6f},{latitude:.6f};"
        f"{dest_lon:.6f},{dest_lat:.6f}"
        "?overview=full&geometries=geojson"
    )
    try:
        payload = fetch_json(url, {"User-Agent": USER_AGENT})
        coordinates = payload["routes"][0]["geometry"]["coordinates"]
        # OSRM geojson is [lon, lat]; the player works in (lat, lon).
        points = [(float(lat), float(lon)) for lon, lat in coordinates]
    except Exception:
        return None
    if len(points) < 2:
        return None
    return points
