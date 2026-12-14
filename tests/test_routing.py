"""Tests for the OSRM leg planner: request shape, parsing, fallback.

All HTTP goes through the injectable fetch seam, so every test is offline
and deterministic.
"""

import math
import random

from set_geo_loc import routing

EARTH_RADIUS_M = 6371000.0


def haversine_m(a, b):
    """Great-circle distance in meters between two (lat, lon) points."""
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(h))


class FakeFetch:
    """Stands in for the OSRM HTTP fetch; records every request."""

    def __init__(self, payload=None, error=None):
        self.requests = []
        self.payload = payload
        self.error = error

    def __call__(self, url, headers):
        self.requests.append({"url": url, "headers": headers})
        if self.error is not None:
            raise self.error
        return self.payload


OSRM_PAYLOAD = {
    "routes": [
        {
            "geometry": {
                # OSRM geojson coordinates are [lon, lat] pairs.
                "coordinates": [
                    [139.0, 35.0],
                    [139.0005, 35.0004],
                    [139.001, 35.0009],
                ]
            }
        }
    ]
}


def test_plan_leg_parses_the_route_and_flips_lon_lat_order():
    fetch = FakeFetch(payload=OSRM_PAYLOAD)

    points = routing.plan_leg(35.0, 139.0, random.Random(1), fetch)

    assert points == [(35.0, 139.0), (35.0004, 139.0005), (35.0009, 139.001)]


def test_plan_leg_targets_a_speed_scaled_destination():
    fetch = FakeFetch(payload=OSRM_PAYLOAD)

    routing.plan_leg(35.0, 139.0, random.Random(2), fetch, speed_kmh=10.0)

    url = fetch.requests[0]["url"]
    assert url.startswith("https://router.project-osrm.org/route/v1/driving/")
    assert "overview=full" in url
    assert "geometries=geojson" in url
    # .../driving/{lon1},{lat1};{lon2},{lat2}?...
    pair = url.split("driving/")[1].split("?")[0].split(";")
    start_lon, start_lat = (float(v) for v in pair[0].split(","))
    dest_lon, dest_lat = (float(v) for v in pair[1].split(","))
    assert (start_lat, start_lon) == (35.0, 139.0)
    # 10 km/h -> base 1200 m, jitter +/-20% -> 960..1440 m.
    distance = haversine_m((start_lat, start_lon), (dest_lat, dest_lon))
    assert 960.0 <= distance <= 1440.0


def test_leg_distance_scales_with_speed_and_stays_in_bounds():
    rng = random.Random(7)

    # 5 km/h -> base 600 m: within the jitter band and above the clamp.
    assert 480.0 <= routing.leg_distance_m(5.0, rng) <= 720.0
    # 40 km/h -> base 4800 m: within the jitter band, under the clamp.
    assert 3840.0 <= routing.leg_distance_m(40.0, rng) <= 5000.0
    # A tiny speed clamps to the floor.
    assert routing.leg_distance_m(0.1, rng) >= routing.LEG_MIN_M


def test_plan_leg_sends_the_app_user_agent():
    fetch = FakeFetch(payload=OSRM_PAYLOAD)

    routing.plan_leg(35.0, 139.0, random.Random(3), fetch)

    assert fetch.requests[0]["headers"]["User-Agent"] == (
        "set-geo-loc/0.1 (open-source testing tool)"
    )


def test_plan_leg_returns_none_on_network_error():
    fetch = FakeFetch(error=OSError("network is down"))

    assert routing.plan_leg(35.0, 139.0, random.Random(4), fetch) is None


def test_plan_leg_returns_none_on_malformed_responses():
    malformed = [
        {},
        {"routes": []},
        {"routes": [{"geometry": {}}]},
        {"routes": [{"geometry": {"coordinates": "nope"}}]},
        # A single coordinate is not a path to follow.
        {"routes": [{"geometry": {"coordinates": [[139.0, 35.0]]}}]},
    ]
    for payload in malformed:
        fetch = FakeFetch(payload=payload)

        assert routing.plan_leg(35.0, 139.0, random.Random(5), fetch) is None, payload


def test_plan_route_requests_both_endpoints_and_flips_lon_lat_order():
    fetch = FakeFetch(payload=OSRM_PAYLOAD)

    points = routing.plan_route(35.0, 139.0, 35.6, 139.7, fetch)

    assert points == [(35.0, 139.0), (35.0004, 139.0005), (35.0009, 139.001)]
    url = fetch.requests[0]["url"]
    # .../driving/{lon1},{lat1};{lon2},{lat2}?...
    assert url.endswith(
        "/139.000000,35.000000;139.700000,35.600000"
        "?overview=full&geometries=geojson"
    )
    assert url.startswith("https://router.project-osrm.org/route/v1/driving/")
    assert fetch.requests[0]["headers"]["User-Agent"] == routing.USER_AGENT


def test_plan_route_returns_none_on_network_error():
    fetch = FakeFetch(error=OSError("network is down"))

    assert routing.plan_route(35.0, 139.0, 35.6, 139.7, fetch) is None


def test_plan_route_returns_none_on_malformed_responses():
    malformed = [
        {},
        {"routes": []},
        {"routes": [{"geometry": {"coordinates": []}}]},
        # A single coordinate is not a path to follow.
        {"routes": [{"geometry": {"coordinates": [[139.0, 35.0]]}}]},
    ]
    for payload in malformed:
        fetch = FakeFetch(payload=payload)

        assert routing.plan_route(35.0, 139.0, 35.6, 139.7, fetch) is None, payload


# --- Section 2: configurable routing endpoint ---------------------------

def test_plan_leg_uses_a_custom_base_url():
    fetch = FakeFetch(payload=OSRM_PAYLOAD)

    routing.plan_leg(
        35.0, 139.0, random.Random(1), fetch,
        speed_kmh=10.0, base_url="http://localhost:5000/route/v1/driving",
    )

    url = fetch.requests[0]["url"]
    assert url.startswith("http://localhost:5000/route/v1/driving/")
    assert "overview=full" in url


def test_plan_route_uses_a_custom_base_url():
    fetch = FakeFetch(payload=OSRM_PAYLOAD)

    routing.plan_route(
        35.0, 139.0, 35.6, 139.7, fetch,
        base_url="https://routing.example.com/osrm/route/v1/driving",
    )

    url = fetch.requests[0]["url"]
    assert url.startswith(
        "https://routing.example.com/osrm/route/v1/driving/"
    )
    assert url.endswith(
        "/139.000000,35.000000;139.700000,35.600000"
        "?overview=full&geometries=geojson"
    )


def test_plan_leg_defaults_to_the_public_osrm_server():
    fetch = FakeFetch(payload=OSRM_PAYLOAD)

    routing.plan_leg(35.0, 139.0, random.Random(2), fetch, base_url=None)

    assert fetch.requests[0]["url"].startswith(
        "https://router.project-osrm.org/route/v1/driving/"
    )
