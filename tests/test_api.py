"""Tests for the js_api bridge: composition, result shape, error propagation."""

import random
import subprocess
import time
from datetime import datetime, timezone

from set_geo_loc import devicectl
from set_geo_loc.api import Api
from set_geo_loc.movement import MovementSimulation

UDID = "00008110-0123456789ABCDEF"


class FakeRunner:
    def __init__(self, returncode=0, stderr="", payload=None):
        self.calls = []
        self.returncode = returncode
        self.stderr = stderr
        self.payload = payload

    def __call__(self, argv):
        import json
        from pathlib import Path

        self.calls.append(list(argv))
        if self.payload is not None and "--json-output" in argv:
            out_path = Path(argv[argv.index("--json-output") + 1])
            out_path.write_text(json.dumps(self.payload), encoding="utf-8")
        return subprocess.CompletedProcess(argv, self.returncode, "", self.stderr)


def make_api(tmp_path, runner=None, tz_lookup=None, movement_simulation=None,
             fetch_json=None, opener=None, emit_event=None):
    return Api(
        runner=runner or FakeRunner(),
        store_path=tmp_path / "locations.db",
        tz_lookup=tz_lookup or (lambda lat, lon: "Asia/Tokyo"),
        now=lambda: datetime(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
        movement_simulation=movement_simulation,
        fetch_json=fetch_json,
        opener=opener,
        emit_event=emit_event,
    )


def test_add_and_list_locations_include_timezone_and_local_time(tmp_path):
    api = make_api(tmp_path)

    added = api.add_location("Tokyo", "35.6762", "139.6503")

    assert added["ok"] is True
    listing = api.list_locations()
    assert listing["ok"] is True
    record = listing["data"][0]
    assert record["name"] == "Tokyo"
    assert record["latitude"] == 35.6762
    assert record["longitude"] == 139.6503
    assert record["timezone"] == "Asia/Tokyo"
    assert record["utc_offset_minutes"] == 540
    assert record["local_time"] == "21:00:00"


def test_add_location_works_with_real_timezone_lookup_and_default_clock(tmp_path):
    # Regression: default_now() used to pass the timezone class to
    # datetime.now, which broke Api() whenever no clock was injected.
    api = Api(runner=FakeRunner(), store_path=tmp_path / "locations.db")

    result = api.add_location("Tokyo", "35.6762", "139.6503")

    assert result["ok"] is True
    assert result["data"]["timezone"] == "Asia/Tokyo"
    assert result["data"]["local_time"]


def test_add_location_rejects_out_of_range_latitude(tmp_path):
    api = make_api(tmp_path)

    result = api.add_location("Nowhere", "95", "0")

    assert result["ok"] is False
    assert "Latitude" in result["error"]


def test_add_location_rejects_non_numeric_input(tmp_path):
    api = make_api(tmp_path)

    result = api.add_location("Bad", "abc", "0")

    assert result["ok"] is False
    assert "number" in result["error"]


def test_list_locations_unknown_timezone_uses_fallback(tmp_path):
    api = make_api(tmp_path, tz_lookup=lambda lat, lon: None)

    api.add_location("Ocean", "0", "-160")
    record = api.list_locations()["data"][0]

    assert record["timezone"] is None
    assert record["utc_offset_minutes"] is None
    assert record["local_time"] is None


def test_remove_location(tmp_path):
    api = make_api(tmp_path)
    location_id = api.add_location("Tokyo", "35.6762", "139.6503")["data"]["id"]

    removed = api.remove_location(location_id)

    assert removed["ok"] is True
    assert api.list_locations()["data"] == []


def test_remove_unknown_location_fails(tmp_path):
    api = make_api(tmp_path)

    result = api.remove_location("no-such-id")

    assert result["ok"] is False
    assert "not found" in result["error"]


def test_update_location_renames_and_moves(tmp_path):
    api = make_api(tmp_path)
    location_id = api.add_location("Tokyo", "35.6762", "139.6503")["data"]["id"]

    result = api.update_location(location_id, "  Osaka  ", "34.6812", "135.5674")

    assert result["ok"] is True
    assert result["data"]["name"] == "Osaka"
    assert result["data"]["latitude"] == 34.6812
    assert result["data"]["timezone"] == "Asia/Tokyo"
    assert api.list_locations()["data"][0]["name"] == "Osaka"


def test_update_location_reports_bad_input(tmp_path):
    api = make_api(tmp_path)
    location_id = api.add_location("Tokyo", "35.6762", "139.6503")["data"]["id"]

    bad = api.update_location(location_id, "Osaka", "91", "135.5674")
    missing = api.update_location("no-such-id", "Osaka", "34.68", "135.57")

    assert bad["ok"] is False
    assert "Latitude" in bad["error"]
    assert missing["ok"] is False
    assert "not found" in missing["error"]


def test_query_locations_returns_a_page_with_local_times(tmp_path):
    api = make_api(tmp_path)
    api.add_location("Tokyo", "35.6762", "139.6503")
    api.add_location("Dublin", "53.3498", "-6.2603")

    result = api.query_locations(page_size=1)

    assert result["ok"] is True
    data = result["data"]
    assert data["total"] == 2
    assert data["total_pages"] == 2
    assert (data["page"], data["page_size"]) == (1, 1)
    record = data["items"][0]
    assert record["name"] == "Tokyo"
    assert record["timezone"] == "Asia/Tokyo"
    assert record["utc_offset_minutes"] == 540
    assert record["local_time"] == "21:00:00"


def test_query_locations_passes_the_filter_sort_and_page_on(tmp_path):
    api = make_api(tmp_path)
    for name, latitude, longitude in [
        ("Osaka", "34.6812", "135.5674"),
        ("Tokyo", "35.6762", "139.6503"),
        ("Dublin", "53.3498", "-6.2603"),
    ]:
        api.add_location(name, latitude, longitude)

    filtered = api.query_locations(filter_text="osaka")
    descending = api.query_locations(sort_key="name", sort_ascending=False)
    second = api.query_locations(page=2, page_size=2)

    assert [r["name"] for r in filtered["data"]["items"]] == ["Osaka"]
    assert [r["name"] for r in descending["data"]["items"]] == [
        "Tokyo", "Osaka", "Dublin",
    ]
    assert second["data"]["page"] == 2
    assert [r["name"] for r in second["data"]["items"]] == ["Dublin"]


def test_query_locations_unknown_timezone_uses_fallback(tmp_path):
    api = make_api(tmp_path, tz_lookup=lambda lat, lon: None)
    api.add_location("Ocean", "0", "-160")

    record = api.query_locations()["data"]["items"][0]

    assert record["timezone"] is None
    assert record["utc_offset_minutes"] is None
    assert record["local_time"] is None


def test_query_locations_sorts_by_local_time(tmp_path):
    zones = {
        0.0: None,
        139.6503: "Asia/Tokyo",
        -6.2603: "Europe/Dublin",
        -74.0060: "America/New_York",
    }
    api = make_api(tmp_path, tz_lookup=lambda lat, lon: zones[lon])
    api.add_location("Ocean", "0", "0")
    api.add_location("Tokyo", "35.6762", "139.6503")
    api.add_location("Dublin", "53.3498", "-6.2603")
    api.add_location("New York", "40.7128", "-74.0060")

    asc = api.query_locations(sort_key="local_time", sort_ascending=True)
    desc = api.query_locations(sort_key="local_time", sort_ascending=False)

    assert [r["name"] for r in asc["data"]["items"]] == [
        "New York", "Dublin", "Tokyo", "Ocean",
    ]
    assert [r["name"] for r in desc["data"]["items"]] == [
        "Tokyo", "Dublin", "New York", "Ocean",
    ]


def test_reads_reuse_the_timezone_the_store_resolved(tmp_path):
    calls = []

    def lookup(latitude, longitude):
        calls.append((latitude, longitude))
        return "Asia/Tokyo"

    api = make_api(tmp_path, tz_lookup=lookup)
    api.add_location("Tokyo", "35.6762", "139.6503")
    calls.clear()

    api.list_locations()
    api.query_locations()

    # The zone was resolved when the record was written; reading it back
    # must not pay for another lookup.
    assert calls == []


def test_set_location_runs_devicectl_and_reports_success(tmp_path):
    runner = FakeRunner()
    api = make_api(tmp_path, runner=runner)
    location_id = api.add_location("Tokyo", "35.6762", "139.6503")["data"]["id"]

    result = api.set_location(UDID, location_id)

    assert result["ok"] is True
    argv = runner.calls[-1]
    assert argv[:6] == [
        "xcrun", "devicectl", "device", "simulate", "location", "coordinate",
    ]
    assert argv[argv.index("--device") + 1] == UDID


def test_set_location_surfaces_devicectl_error(tmp_path):
    runner = FakeRunner(returncode=1, stderr="ERROR: device not connected")
    api = make_api(tmp_path, runner=runner)
    location_id = api.add_location("Tokyo", "35.6762", "139.6503")["data"]["id"]

    result = api.set_location(UDID, location_id)

    assert result["ok"] is False
    assert "device not connected" in result["error"]


def test_set_location_unknown_location_fails_without_running_devicectl(tmp_path):
    runner = FakeRunner()
    api = make_api(tmp_path, runner=runner)

    result = api.set_location(UDID, "no-such-id")

    assert result["ok"] is False
    assert runner.calls == []


def test_clear_location_runs_devicectl_and_reports_success(tmp_path):
    runner = FakeRunner()
    api = make_api(tmp_path, runner=runner)

    result = api.clear_location(UDID)

    assert result["ok"] is True
    argv = runner.calls[-1]
    assert argv[:6] == [
        "xcrun", "devicectl", "device", "simulate", "location", "clear",
    ]
    assert argv[argv.index("--device") + 1] == UDID


def test_clear_location_surfaces_devicectl_error(tmp_path):
    runner = FakeRunner(returncode=1, stderr="ERROR: nothing to clear")
    api = make_api(tmp_path, runner=runner)

    result = api.clear_location(UDID)

    assert result["ok"] is False
    assert "nothing to clear" in result["error"]


def test_list_devices_passes_through_devices(tmp_path):
    payload = {
        "result": {
            "devices": [
                {
                    "identifier": "CORE-UUID",
                    "properties": {
                        "state": {"name": "Test iPhone", "bootState": "booted"},
                        "hardware": {
                            "udid": UDID,
                            "platform": "iOS",
                            "productType": "iPhone18,2",
                            "marketingName": "iPhone 17 Pro Max",
                            "reality": "physical",
                        },
                        "software": {"osVersionNumber": {"stringValue": "27.2.1"}},
                        "connection": {"state": "connected"},
                    },
                }
            ]
        }
    }
    api = make_api(tmp_path, runner=FakeRunner(payload=payload))

    result = api.list_devices()

    assert result["ok"] is True
    assert result["data"][0]["udid"] == UDID
    assert result["data"][0]["name"] == "Test iPhone"


class FakeFetch:
    """Stands in for the Nominatim HTTP fetch; records every request."""

    def __init__(self, payload=None, error=None):
        self.requests = []
        self.payload = payload
        self.error = error

    def __call__(self, url, headers):
        self.requests.append({"url": url, "headers": headers})
        if self.error is not None:
            raise self.error
        return self.payload


NOMINATIM_PAYLOAD = [
    {
        "display_name": "Tokyo Tower, 4-2-8 Shibakoen, Minato City, Tokyo, "
        "105-0011, Japan",
        "lat": "35.658581",
        "lon": "139.745433",
        "type": "attraction",
    },
    {
        "display_name": "Tokyo Tower, Toronto, Ontario, Canada",
        "lat": "43.6412",
        "lon": "-79.4215",
        "type": "neighbourhood",
    },
]


def test_search_places_parses_nominatim_results(tmp_path):
    fetch = FakeFetch(payload=NOMINATIM_PAYLOAD)
    api = make_api(tmp_path, fetch_json=fetch)

    result = api.search_places("Tokyo Tower")

    assert result == {
        "ok": True,
        "data": [
            {
                "name": NOMINATIM_PAYLOAD[0]["display_name"],
                "latitude": 35.658581,
                "longitude": 139.745433,
                "type": "attraction",
            },
            {
                "name": NOMINATIM_PAYLOAD[1]["display_name"],
                "latitude": 43.6412,
                "longitude": -79.4215,
                "type": "neighbourhood",
            },
        ],
    }


def test_search_places_builds_the_policy_compliant_request(tmp_path):
    fetch = FakeFetch(payload=[])
    api = make_api(tmp_path, fetch_json=fetch)

    api.search_places("Main Street & Co")

    request = fetch.requests[0]
    assert request["url"].startswith("https://nominatim.openstreetmap.org/search?")
    # The query must be urlencoded: spaces as +, the ampersand escaped.
    assert "q=Main+Street+%26+Co" in request["url"]
    assert "format=json" in request["url"]
    assert "limit=5" in request["url"]
    # Nominatim requires a identifying User-Agent.
    assert request["headers"]["User-Agent"] == (
        "set-geo-loc/0.1 (open-source testing tool)"
    )


def test_search_places_network_error_returns_readable_failure(tmp_path):
    fetch = FakeFetch(error=OSError("network is down"))
    api = make_api(tmp_path, fetch_json=fetch)

    result = api.search_places("Tokyo")

    assert result["ok"] is False
    assert "network is down" in result["error"]


def test_search_places_rejects_blank_query_without_fetching(tmp_path):
    # A blank query must fail locally: sending it to Nominatim would
    # spend a policy-limited request on input that cannot match.
    fetch = FakeFetch(payload=[])
    api = make_api(tmp_path, fetch_json=fetch)

    for blank in ("", "   "):
        result = api.search_places(blank)

        assert result["ok"] is False
        assert result["error"]

    assert fetch.requests == []


# --- reverse geocoding ------------------------------------------------

# A POI reply names the amenity and its neighbourhood; a plain address
# reply has only a road and a city; an unnamed point falls back to the
# display name; open ocean answers with an error and no name.
NOMINATIM_REVERSE_POI = {
    "name": "Tokyo Tower",
    "display_name": "Tokyo Tower, 4-2-8 Shibakoen, Minato City, Tokyo, Japan",
    "address": {
        "amenity": "Tokyo Tower",
        "suburb": "Shibakoen",
        "city": "Minato City",
        "state": "Tokyo",
    },
}
NOMINATIM_REVERSE_ROAD = {
    "display_name": "10 Downing Street, Westminster, London, England, UK",
    "address": {
        "road": "Downing Street",
        "suburb": "Westminster",
        "city": "London",
    },
}
NOMINATIM_REVERSE_DISPLAY_ONLY = {
    "display_name": "Somewhere, A Region, A Country",
    "address": {},
}
NOMINATIM_REVERSE_OCEAN = {"error": "Unable to geocode"}


def test_reverse_geocode_formats_a_poi_and_its_locality(tmp_path):
    fetch = FakeFetch(payload=NOMINATIM_REVERSE_POI)
    api = make_api(tmp_path, fetch_json=fetch)

    result = api.reverse_geocode("35.658581", "139.745433")

    assert result == {
        "ok": True,
        "data": {
            "name": "Tokyo Tower, Shibakoen",
            "display_name": NOMINATIM_REVERSE_POI["display_name"],
        },
    }


def test_reverse_geocode_formats_a_road_and_its_city(tmp_path):
    fetch = FakeFetch(payload=NOMINATIM_REVERSE_ROAD)
    api = make_api(tmp_path, fetch_json=fetch)

    result = api.reverse_geocode(51.5034, -0.1276)

    assert result["ok"] is True
    assert result["data"]["name"] == "Downing Street, Westminster"
    assert result["data"]["display_name"] == (
        NOMINATIM_REVERSE_ROAD["display_name"]
    )


def test_reverse_geocode_falls_back_to_the_display_name(tmp_path):
    fetch = FakeFetch(payload=NOMINATIM_REVERSE_DISPLAY_ONLY)
    api = make_api(tmp_path, fetch_json=fetch)

    result = api.reverse_geocode(1.0, 2.0)

    assert result["ok"] is True
    assert result["data"]["name"] == "Somewhere, A Region"


def test_reverse_geocode_open_ocean_is_a_successful_empty_answer(tmp_path):
    fetch = FakeFetch(payload=NOMINATIM_REVERSE_OCEAN)
    api = make_api(tmp_path, fetch_json=fetch)

    result = api.reverse_geocode(0.0, -140.0)

    assert result == {
        "ok": True,
        "data": {"name": None, "display_name": None},
    }


def test_reverse_geocode_builds_the_policy_compliant_request(tmp_path):
    fetch = FakeFetch(payload=NOMINATIM_REVERSE_POI)
    api = make_api(tmp_path, fetch_json=fetch)

    api.reverse_geocode(35.658581, 139.745433)

    request = fetch.requests[0]
    assert request["url"].startswith(
        "https://nominatim.openstreetmap.org/reverse?"
    )
    assert "lat=35.658581" in request["url"]
    assert "lon=139.745433" in request["url"]
    assert "format=jsonv2" in request["url"]
    assert "zoom=16" in request["url"]
    assert request["headers"]["User-Agent"] == (
        "set-geo-loc/0.1 (open-source testing tool)"
    )


def test_reverse_geocode_caches_repeat_lookups(tmp_path):
    fetch = FakeFetch(payload=NOMINATIM_REVERSE_POI)
    api = make_api(tmp_path, fetch_json=fetch)

    first = api.reverse_geocode(35.658581, 139.745433)
    # The same spot within the cache's ~11 m rounding is served from
    # memory, so Nominatim is asked only once.
    second = api.reverse_geocode(35.658584, 139.745431)

    assert first == second
    assert len(fetch.requests) == 1


def test_reverse_geocode_caches_the_ocean_answer(tmp_path):
    fetch = FakeFetch(payload=NOMINATIM_REVERSE_OCEAN)
    api = make_api(tmp_path, fetch_json=fetch)

    api.reverse_geocode(0.0, -140.0)
    api.reverse_geocode(0.0, -140.0)

    # A legitimate "no name here" answer is cached too.
    assert len(fetch.requests) == 1


def test_reverse_geocode_rejects_bad_coordinates_without_fetching(tmp_path):
    fetch = FakeFetch(payload=NOMINATIM_REVERSE_POI)
    api = make_api(tmp_path, fetch_json=fetch)

    out_of_range = api.reverse_geocode(95.0, 139.0)
    not_a_number = api.reverse_geocode("east", 139.0)

    assert out_of_range["ok"] is False
    assert "Latitude" in out_of_range["error"]
    assert not_a_number["ok"] is False
    assert fetch.requests == []


def test_reverse_geocode_network_error_is_not_cached(tmp_path):
    fetch = FakeFetch(error=OSError("network is down"))
    api = make_api(tmp_path, fetch_json=fetch)

    first = api.reverse_geocode(35.658581, 139.745433)
    second = api.reverse_geocode(35.658581, 139.745433)

    assert first["ok"] is False
    assert "network is down" in first["error"]
    # A transient failure must be retried, not remembered.
    assert second["ok"] is False
    assert len(fetch.requests) == 2


class FakeMovementSimulation:
    """Records calls; status() returns whatever the test arranges."""

    def __init__(self):
        self.calls = []
        self.start_options = {"dest": None, "loop": False}
        self.status_result = {
            "running": False,
            "start": None,
            "current": None,
            "distance_m": 0.0,
            "elapsed_s": 0.0,
            "speed_kmh": None,
            "error": None,
        }

    def start(self, udid, latitude, longitude, speed_kmh, dest=None, loop=False):
        self.calls.append(("start", udid, latitude, longitude, speed_kmh))
        self.start_options = {"dest": dest, "loop": loop}
        self.status_result = {**self.status_result, "running": True}

    def stop(self):
        self.calls.append(("stop",))

    def pause(self):
        self.calls.append(("pause",))
        self.status_result = {**self.status_result, "paused": True}

    def resume(self):
        self.calls.append(("resume",))
        self.status_result = {**self.status_result, "paused": False}

    def set_speed(self, speed_kmh):
        self.calls.append(("set_speed", speed_kmh))
        self.status_result = {**self.status_result, "speed_kmh": speed_kmh}

    def status(self):
        return dict(self.status_result)


def test_movement_simulation_status_before_any_run_is_idle(tmp_path):
    api = make_api(tmp_path)

    result = api.movement_simulation_status()

    assert result == {
        "ok": True,
        "data": {
            "running": False,
            "start": None,
            "current": None,
            "distance_m": 0.0,
            "elapsed_s": 0.0,
            "speed_kmh": None,
            "following_roads": False,
            "paused": False,
            "planned_path": [],
            "destination": None,
            "waypoints": [],
            "route_waypoints": [],
            "route_index": None,
            "error": None,
            "udid": None,
            "step_seconds": 3.0,
            "remaining_m": None,
            "eta_s": None,
        },
    }


# The device marker on the map shows the position the app last set;
# devicectl cannot report a device's active position, so the api's own
# record is the only source.

def test_device_position_is_null_until_a_location_is_set(tmp_path):
    api = make_api(tmp_path)

    assert api.device_position() == {"ok": True, "data": None}


def test_device_position_reports_the_last_set_location(tmp_path):
    api = make_api(tmp_path)
    set_a_location(api, lat="35.6762", lon="139.6503")

    assert api.device_position() == {
        "ok": True,
        "data": {"latitude": 35.6762, "longitude": 139.6503},
    }


def test_device_position_is_null_again_after_clearing(tmp_path):
    api = make_api(tmp_path)
    set_a_location(api)

    cleared = api.clear_location(UDID)

    assert cleared["ok"] is True
    assert api.device_position() == {"ok": True, "data": None}


# External links open in the system browser so the pywebview never
# navigates away (there is no back button once it does).

def test_open_external_opens_http_links_through_the_injected_opener(tmp_path):
    opened = []

    def opener(url):
        opened.append(url)
        return True

    api = make_api(tmp_path, opener=opener)

    https = api.open_external("https://example.com/page?x=1")
    http = api.open_external("http://example.com/")

    assert https == {"ok": True, "data": None}
    assert http["ok"] is True
    assert opened == ["https://example.com/page?x=1", "http://example.com/"]


def test_open_external_rejects_other_schemes_without_calling_the_opener(tmp_path):
    opened = []
    api = make_api(tmp_path, opener=opened.append)

    for url in (
        "file:///etc/passwd",
        "javascript:alert(1)",
        "mailto:someone@example.com",
        "ftp://example.com/file",
        "about:blank",
    ):
        result = api.open_external(url)
        assert result["ok"] is False, url
        assert result["error"], url

    assert opened == []


def test_open_external_reports_a_failed_open(tmp_path):
    api = make_api(tmp_path, opener=lambda url: False)

    result = api.open_external("https://example.com/")

    assert result["ok"] is False
    assert result["error"]


def test_start_movement_simulation_without_a_set_location_fails(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)

    result = api.start_movement_simulation(UDID, "10")

    assert result["ok"] is False
    assert "Set a location first" in result["error"]
    assert movement_simulation.calls == []


def set_a_location(api, name="Tokyo", lat="35.0", lon="139.0"):
    """Add a saved location and apply it, so the api remembers the position."""
    location_id = api.add_location(name, lat, lon)["data"]["id"]
    applied = api.set_location(UDID, location_id)
    assert applied["ok"] is True


def test_start_movement_simulation_passes_parsed_values_to_the_player(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api, lat="35.6762", lon="139.6503")

    result = api.start_movement_simulation(UDID, "12.5")

    assert result["ok"] is True
    assert [c for c in movement_simulation.calls if c[0] == "start"] == [
        ("start", UDID, 35.6762, 139.6503, 12.5)
    ]
    assert result["data"]["running"] is True


def test_start_movement_simulation_rejects_speed_out_of_range(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api)

    for bad in ("0", "0.4", "161", "-3", "abc"):
        result = api.start_movement_simulation(UDID, bad)
        assert result["ok"] is False, bad
        assert "Speed" in result["error"], bad

    assert [c for c in movement_simulation.calls if c[0] == "start"] == []


def test_get_log_text_reads_the_given_path(tmp_path):
    log = tmp_path / "set_geo_loc.log"
    log.write_text("2026-12-14 10:00:00,000 INFO x: hello\n", encoding="utf-8")
    api = make_api(tmp_path)
    result = api.get_log_text(path=str(log))
    assert result["ok"] is True
    assert result["data"]["text"] == "2026-12-14 10:00:00,000 INFO x: hello\n"


def test_get_log_text_is_empty_when_the_file_is_missing(tmp_path):
    api = make_api(tmp_path)
    result = api.get_log_text(path=str(tmp_path / "nope.log"))
    assert result["ok"] is True
    assert result["data"]["text"] == ""


def test_open_log_window_asks_for_selectable_text(tmp_path, monkeypatch):
    # pywebview disables text selection unless the window asks for it;
    # the log window must allow highlight and Cmd-C copying.
    import sys
    from types import SimpleNamespace

    calls = {}

    class FakeWindow:
        def show(self):
            calls["shown"] = True

    def fake_create_window(title, url, **kwargs):
        calls["title"] = title
        calls.update(kwargs)
        return FakeWindow()

    monkeypatch.setitem(
        sys.modules, "webview", SimpleNamespace(create_window=fake_create_window)
    )
    api = make_api(tmp_path)
    result = api.open_log_window()
    assert result["ok"] is True
    assert calls["shown"] is True
    assert calls["text_select"] is True


def test_set_coordinates_stops_an_active_movement_run(tmp_path):
    movement_simulation = FakeMovementSimulation()

    def offline(url, headers):
        raise RuntimeError("offline")

    api = make_api(tmp_path, movement_simulation=movement_simulation, fetch_json=offline)
    api.set_coordinates("udid-1", 35.0, 139.0)
    assert movement_simulation.calls == [("stop",)]
    # Searching only moves the map; the run keeps going.
    result = api.search_places("tokyo")
    assert result["ok"] is False
    assert movement_simulation.calls == [("stop",)]


def test_set_location_stops_an_active_movement_run(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    location_id = api.add_location("spot", "35.0", "139.0")["data"]["id"]
    result = api.set_location(UDID, location_id)
    assert result["ok"] is True
    assert movement_simulation.calls == [("stop",)]


def test_clear_stops_an_active_movement_run_first(tmp_path):
    log = []

    class LoggingRunner(FakeRunner):
        def __call__(self, argv):
            log.append(argv)
            return FakeRunner.__call__(self, argv)

    class LoggingMovementSimulation(FakeMovementSimulation):
        def stop(self):
            log.append("stop")
            FakeMovementSimulation.stop(self)

    api = make_api(tmp_path, runner=LoggingRunner(), movement_simulation=LoggingMovementSimulation())
    api.set_coordinates("udid-1", 35.0, 139.0)
    api.start_movement_simulation("udid-1", 10)
    result = api.clear_location("udid-1")
    assert result["ok"]
    assert log[-2] == "stop"
    assert log[-1][5] == "clear"


def test_clear_location_forgets_the_last_applied_position(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api)

    cleared = api.clear_location(UDID)
    assert cleared["ok"] is True

    result = api.start_movement_simulation(UDID, "10")
    assert result["ok"] is False
    assert "Set a location first" in result["error"]
    # The setup apply and the clear each stop the idle player once; the
    # failed start must not add anything.
    assert movement_simulation.calls == [("stop",), ("stop",)]


def test_stop_movement_simulation_stops_the_player_and_returns_its_status(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)

    result = api.stop_movement_simulation()

    assert result["ok"] is True
    assert movement_simulation.calls == [("stop",)]
    assert result["data"] == movement_simulation.status()


def test_movement_simulation_with_a_real_player_reports_live_status(tmp_path):
    calls = []
    player = MovementSimulation(
        set_position=lambda udid, lat, lon: calls.append((udid, lat, lon)),
        rng=random.Random(9),
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
    )
    api = make_api(tmp_path, movement_simulation=player)
    set_a_location(api)

    started = api.start_movement_simulation(UDID, "10")
    assert started["ok"] is True
    assert started["data"]["running"] is True
    assert started["data"]["start"] == {"lat": 35.0, "lon": 139.0}

    stopped = api.stop_movement_simulation()
    assert stopped["ok"] is True
    assert stopped["data"]["running"] is False
    assert stopped["data"]["error"] is None
    assert calls[0] == (UDID, 35.0, 139.0)


def test_default_movement_simulation_wires_sets_through_the_injected_runner(tmp_path):
    # The default Api (no movement_simulation injected) must route the run's position
    # sets through devicectl via the injected runner, and its leg planning
    # through the injected fetch seam; a dropped runner= or fetch_json=
    # seam here would fire real xcrun or a real OSRM request from the
    # test suite.
    runner = FakeRunner()
    osrm_route = {
        "routes": [
            {"geometry": {"coordinates": [[139.0, 35.0], [139.001, 35.0005]]}}
        ]
    }
    api = make_api(
        tmp_path, runner=runner, fetch_json=FakeFetch(payload=osrm_route)
    )  # movement_simulation=None -> default player
    set_a_location(api)
    set_calls = len(runner.calls)

    started = api.start_movement_simulation(UDID, "10")
    assert started["ok"] is True

    stopped = api.stop_movement_simulation()
    assert stopped["ok"] is True
    assert stopped["data"]["running"] is False

    # stop() joins the thread, so the initial set has executed by now.
    # The default player sleeps one real STEP_SECONDS (3 s); that is the
    # only real-sleep test. Do not assert the call count: a stalled machine
    # could allow a second step before the stop flag is seen.
    assert len(runner.calls) > set_calls
    argv = runner.calls[set_calls]
    assert argv[:6] == [
        "xcrun", "devicectl", "device", "simulate", "location", "coordinate",
    ]
    assert argv[argv.index("--device") + 1] == UDID
    assert "--latitude=35.000000" in argv
    assert "--longitude=139.000000" in argv


def test_start_movement_simulation_accepts_speed_at_the_range_boundaries(tmp_path):
    # The range is inclusive: 0.5 and 40 km/h are valid speeds. Only the
    # rejections are covered elsewhere; an exclusive-bound off-by-one in
    # the validation would silently reject real running speeds.
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api)

    for edge in ("0.5", "40"):
        result = api.start_movement_simulation(UDID, edge)
        assert result["ok"] is True, edge

    assert [c for c in movement_simulation.calls if c[0] == "start"] == [
        ("start", UDID, 35.0, 139.0, 0.5),
        ("start", UDID, 35.0, 139.0, 40.0),
    ]


def test_set_coordinates_sends_the_raw_point_and_marks_it_applied(tmp_path):
    runner = FakeRunner()
    api = make_api(tmp_path, runner=runner)

    result = api.set_coordinates(UDID, "35.68", "139.76")

    assert result["ok"] is True
    argv = runner.calls[-1]
    assert "--latitude=35.680000" in argv
    assert "--longitude=139.760000" in argv
    assert api.device_position()["data"] == {
        "latitude": 35.68, "longitude": 139.76,
    }


def test_set_coordinates_rejects_bad_numbers_without_running_devicectl(tmp_path):
    runner = FakeRunner()
    api = make_api(tmp_path, runner=runner)

    assert api.set_coordinates(UDID, "91", "0")["ok"] is False
    assert api.set_coordinates(UDID, "abc", "0")["ok"] is False

    assert runner.calls == []


def test_timed_out_movement_simulation_step_cannot_overwrite_cleared_position(tmp_path):
    import threading

    entered = threading.Event()
    release = threading.Event()

    class SlowStepRunner(FakeRunner):
        def __call__(self, argv):
            if "coordinate" in argv and not entered.is_set():
                entered.set()
                release.wait(timeout=5.0)
            return super().__call__(argv)

    runner = SlowStepRunner()
    api = Api(runner=runner, store_path=tmp_path / "locations.db")
    api._movement_simulation = MovementSimulation(
        set_position=api._set_simulated_position,
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
        join_timeout=0.05,
    )
    with api._position_lock:
        api._last_applied = {UDID: (35.0, 139.0)}
        api._last_udid = UDID

    api.start_movement_simulation(UDID, "10")
    assert entered.wait(timeout=2.0)

    # clear_location times out waiting on the blocked devicectl call, then clears.
    cleared = api.clear_location(UDID)
    assert cleared["ok"] is True
    assert api.device_position()["data"] is None

    # Now the old thread's devicectl call finishes; it must not restore _last_applied.
    release.set()
    api._movement_simulation._thread.join(timeout=2.0)
    assert api.device_position()["data"] is None


def test_search_places_handles_nominatim_error_object(tmp_path):
    fetch = FakeFetch(payload={"error": {"code": 429, "message": "Rate limited"}})
    api = make_api(tmp_path, fetch_json=fetch)

    result = api.search_places("Tokyo")

    assert result["ok"] is False
    assert "Rate limited" in result["error"]


def test_open_log_window_reuses_existing_open_window(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    created = []
    shown = []

    class FakeWindow:
        def show(self):
            shown.append(self)

    def fake_create_window(title, url, **kwargs):
        win = FakeWindow()
        created.append(win)
        fake_webview.windows.append(win)
        return win

    fake_webview = SimpleNamespace(create_window=fake_create_window, windows=[])
    monkeypatch.setitem(sys.modules, "webview", fake_webview)

    api = make_api(tmp_path)
    assert api.open_log_window()["ok"] is True
    assert api.open_log_window()["ok"] is True
    assert len(created) == 1
    assert len(shown) == 2


def test_start_movement_simulation_passes_destination_and_loop_to_the_player(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api, lat="35.0", lon="139.0")

    result = api.start_movement_simulation(UDID, "10", "35.6762", "139.6503", True)

    assert result["ok"] is True
    assert movement_simulation.start_options == {"dest": (35.6762, 139.6503), "loop": True}


def test_start_movement_simulation_without_destination_keeps_the_plain_call_shape(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api, lat="35.0", lon="139.0")

    result = api.start_movement_simulation(UDID, "10")

    assert result["ok"] is True
    assert movement_simulation.start_options == {"dest": None, "loop": False}


def test_start_movement_simulation_rejects_a_half_given_destination(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api)

    for kwargs in ({"dest_latitude": "35.6"}, {"dest_longitude": "139.6"}):
        result = api.start_movement_simulation(UDID, "10", **kwargs)

        assert result["ok"] is False
        assert "Destination" in result["error"]

    assert not any(call[0] == "start" for call in movement_simulation.calls)


def test_start_movement_simulation_rejects_an_invalid_destination(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api)

    result = api.start_movement_simulation(UDID, "10", "95", "139.0")

    assert result["ok"] is False
    assert not any(call[0] == "start" for call in movement_simulation.calls)


def test_start_movement_simulation_needs_the_position_of_the_same_device(tmp_path):
    # Another device's position must not start a run for this device.
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    location_id = api.add_location("spot", "35.0", "139.0")["data"]["id"]
    assert api.set_location("udid-other", location_id)["ok"] is True

    result = api.start_movement_simulation(UDID, "10")

    assert result["ok"] is False
    assert "Set a location first" in result["error"]


def test_start_movement_simulation_from_waypoint_one_without_a_set_location(tmp_path):
    # With no location set on the device, a route starts at its first
    # waypoint and walks the rest from there. A real player proves the
    # first devicectl push is that waypoint and that the app's own
    # device_position() tracks the run.
    import threading

    entered = threading.Event()
    release = threading.Event()

    class BlockingRunner(FakeRunner):
        def __call__(self, argv):
            result = super().__call__(argv)
            if "coordinate" in argv and not entered.is_set():
                entered.set()
                release.wait(timeout=5.0)
            return result

    runner = BlockingRunner()
    api = make_api(tmp_path, runner=runner)
    api._movement_simulation = MovementSimulation(
        set_position=api._set_simulated_position,
        rng=random.Random(9),
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
    )

    started = api.start_movement_simulation(
        UDID, "10",
        waypoints=[[35.0, 139.0], [35.1, 139.1], [35.2, 139.2]],
    )

    assert started["ok"] is True
    assert started["data"]["running"] is True
    assert started["data"]["start"] == {"lat": 35.0, "lon": 139.0}
    # Waypoint #1 stays in the route (it is the run's start) and the run
    # walks toward #2, so the map and the panel keep the stops' original
    # 1-based numbers instead of renumbering #2 as #1.
    assert started["data"]["route_waypoints"] == [
        {"lat": 35.0, "lon": 139.0},
        {"lat": 35.1, "lon": 139.1},
        {"lat": 35.2, "lon": 139.2},
    ]
    assert started["data"]["route_index"] == 1
    # The remaining-only view drops the reached stop and keeps #2 and #3.
    assert started["data"]["waypoints"] == [
        {"lat": 35.1, "lon": 139.1},
        {"lat": 35.2, "lon": 139.2},
    ]

    # The run's very first devicectl push is waypoint #1.
    assert entered.wait(timeout=2.0)
    argv = runner.calls[-1]
    assert "--latitude=35.000000" in argv
    assert "--longitude=139.000000" in argv

    release.set()
    api.stop_movement_simulation()
    # The push recorded the device, so the no-udid lookup tracks the run.
    assert api._last_udid == UDID
    assert api.device_position()["data"] is not None


def test_start_movement_simulation_from_a_lone_destination_without_a_set_location(tmp_path):
    # A lone destination is a route of one: with no location set it
    # becomes the start and no dest option is forwarded.
    movement_simulation = KwargsMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)

    result = api.start_movement_simulation(UDID, "10", "35.0", "139.0")

    assert result["ok"] is True
    assert movement_simulation.start_calls == [(UDID, 35.0, 139.0, 10.0)]
    assert movement_simulation.kwargs == {}


def test_start_movement_simulation_with_waypoints_keeps_the_current_start(tmp_path):
    # A set location stays the start and every waypoint (including the
    # first) is kept, so the run travels from the current location to
    # point 1 and on.
    movement_simulation = KwargsMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api, lat="34.0", lon="138.0")

    result = api.start_movement_simulation(
        UDID, "10", waypoints=[[35.0, 139.0], [35.1, 139.1]]
    )

    assert result["ok"] is True
    assert movement_simulation.start_calls == [(UDID, 34.0, 138.0, 10.0)]
    assert movement_simulation.kwargs == {
        "waypoints": [(35.0, 139.0), (35.1, 139.1)],
    }


def test_start_movement_simulation_without_a_location_or_route_still_fails(tmp_path):
    # No set location and no waypoints or destination: there is nowhere
    # to start, so the original failure stands.
    movement_simulation = KwargsMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)

    no_route = api.start_movement_simulation(UDID, "10")
    empty_route = api.start_movement_simulation(UDID, "10", waypoints=[])

    assert no_route["ok"] is False
    assert "Set a location first" in no_route["error"]
    assert empty_route["ok"] is False
    assert "Set a location first" in empty_route["error"]
    assert movement_simulation.start_calls == []


def test_device_position_is_per_device(tmp_path):
    api = make_api(tmp_path)
    location_a = api.add_location("A", "35.0", "139.0")["data"]["id"]
    location_b = api.add_location("B", "34.0", "138.0")["data"]["id"]
    api.set_location("udid-a", location_a)
    api.set_location("udid-b", location_b)

    assert api.device_position("udid-a")["data"] == {
        "latitude": 35.0, "longitude": 139.0}
    assert api.device_position("udid-b")["data"] == {
        "latitude": 34.0, "longitude": 138.0}
    # Without a udid: the most recently set device.
    assert api.device_position()["data"] == {"latitude": 34.0, "longitude": 138.0}
    assert api.device_position("udid-unknown")["data"] is None


def test_clear_location_only_forgets_that_device(tmp_path):
    api = make_api(tmp_path)
    location_a = api.add_location("A", "35.0", "139.0")["data"]["id"]
    location_b = api.add_location("B", "34.0", "138.0")["data"]["id"]
    api.set_location("udid-a", location_a)
    api.set_location("udid-b", location_b)

    api.clear_location("udid-b")

    assert api.device_position("udid-b")["data"] is None
    assert api.device_position("udid-a")["data"] == {
        "latitude": 35.0, "longitude": 139.0}
    # The no-argument record moved to the device that still has a position.
    assert api.device_position()["data"] == {"latitude": 35.0, "longitude": 139.0}


def test_pause_and_resume_movement_simulation_delegate_to_the_player(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)

    paused = api.pause_movement_simulation()
    assert paused["ok"] is True
    assert movement_simulation.calls[-1] == ("pause",)

    resumed = api.resume_movement_simulation()
    assert resumed["ok"] is True
    assert movement_simulation.calls[-1] == ("resume",)


def test_set_movement_simulation_speed_validates_and_delegates(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)

    result = api.set_movement_simulation_speed("20")
    assert result["ok"] is True
    assert movement_simulation.calls[-1] == ("set_speed", 20.0)

    for bad in ("0", "161", "abc"):
        result = api.set_movement_simulation_speed(bad)
        assert result["ok"] is False, bad
        assert "Speed" in result["error"], bad


# --- Section 2: movement options, GPX import/export, routing endpoint ---

class KwargsMovementSimulation:
    """Records the full start call, including every keyword argument."""

    def __init__(self):
        self.start_calls = []
        self.kwargs = None

    def start(self, udid, latitude, longitude, speed_kmh, **kwargs):
        self.start_calls.append((udid, latitude, longitude, speed_kmh))
        self.kwargs = kwargs

    def stop(self):
        pass

    def pause(self):
        pass

    def resume(self):
        pass

    def status(self):
        return {"running": True, "error": None}


def test_start_movement_simulation_passes_no_extra_options_by_default(tmp_path):
    # The default call shape stays start(udid, latitude, longitude, speed):
    # optional behaviour is only forwarded when the user sets it.
    movement_simulation = KwargsMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api, lat="35.6762", lon="139.6503")

    result = api.start_movement_simulation(UDID, "12.5")

    assert result["ok"] is True
    assert movement_simulation.start_calls == [(UDID, 35.6762, 139.6503, 12.5)]
    assert movement_simulation.kwargs == {}


def test_start_movement_simulation_forwards_movement_options(tmp_path):
    movement_simulation = KwargsMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api, lat="35.0", lon="139.0")

    result = api.start_movement_simulation(
        UDID, "10",
        natural_motion=True,
        stationary_drift=True,
        gpx_points=[[35.0, 139.0], [35.001, 139.001]],
    )

    assert result["ok"] is True
    assert movement_simulation.kwargs == {
        "natural_motion": True,
        "stationary_drift": True,
        "gpx_points": [(35.0, 139.0), (35.001, 139.001)],
    }


def test_start_movement_simulation_forwards_waypoints(tmp_path):
    # A multi-stop route reaches the player as a list of tuples; an empty
    # list is no route at all, so the default call shape is untouched.
    movement_simulation = KwargsMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api, lat="35.0", lon="139.0")

    result = api.start_movement_simulation(
        UDID, "10", waypoints=[[35.001, 139.0], [35.002, 139.001]]
    )

    assert result["ok"] is True
    assert movement_simulation.kwargs == {
        "waypoints": [(35.001, 139.0), (35.002, 139.001)],
    }

    result = api.start_movement_simulation(UDID, "10", waypoints=[])

    assert result["ok"] is True
    assert movement_simulation.kwargs == {}


def test_start_movement_simulation_rejects_bad_waypoints(tmp_path):
    # A malformed, half-given or out-of-range waypoint fails the whole
    # start; no run is begun with a partial route.
    movement_simulation = KwargsMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api, lat="35.0", lon="139.0")

    for waypoints in (
        "35.0,139.0",
        [[35.0]],
        [["north", 139.0]],
        [[35.0, 190.0]],
        [[[35.0, 139.0]]],
    ):
        result = api.start_movement_simulation(UDID, "10", waypoints=waypoints)

        assert result["ok"] is False, waypoints

    assert "pair" in api.start_movement_simulation(
        UDID, "10", waypoints=[[35.0]]
    )["error"]
    assert movement_simulation.kwargs is None


def test_export_gpx_handles_string_dialog_result_on_macos(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    out = tmp_path / "dialog-trail.gpx"

    class FakeWindow:
        def create_file_dialog(self, *args, **kwargs):
            return str(out)

    monkeypatch.setitem(
        sys.modules,
        "webview",
        SimpleNamespace(SAVE_DIALOG=1, windows=[FakeWindow()]),
    )
    api = make_api(tmp_path)
    result = api.export_gpx([[35.0, 139.0], [35.001, 139.001]])

    assert result == {"ok": True, "data": {"path": str(out), "count": 2}}
    assert out.is_file()


def test_start_movement_simulation_rejects_bad_gpx_points(tmp_path):
    movement_simulation = KwargsMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api)

    out_of_range = api.start_movement_simulation(
        UDID, "10", gpx_points=[[999.0, 0.0], [0.0, 0.0]]
    )
    assert out_of_range["ok"] is False
    assert movement_simulation.start_calls == []

    too_few = api.start_movement_simulation(UDID, "10", gpx_points=[[35.0, 139.0]])
    assert too_few["ok"] is False


def gpx_document(tag, pairs, version="1.1"):
    """A minimal GPX document with the given point tag and coordinates."""
    namespace = f"http://www.topografix.com/GPX/{'1/1' if version == '1.1' else '1/0'}"
    rows = [f'<gpx version="{version}" creator="test" xmlns="{namespace}">']
    for lat, lon in pairs:
        rows.append(f'<{tag} lat="{lat}" lon="{lon}"></{tag}>')
    rows.append("</gpx>")
    return "\n".join(rows)


def test_import_gpx_parses_track_points(tmp_path):
    api = make_api(tmp_path)

    result = api.import_gpx(gpx_document(
        "trkpt",
        [("35.0", "139.0"), ("35.001", "139.001"), ("35.002", "139.002")],
    ))

    assert result["ok"] is True
    assert result["data"]["count"] == 3
    assert result["data"]["points"] == [
        [35.0, 139.0], [35.001, 139.001], [35.002, 139.002],
    ]


def test_import_gpx_parses_route_and_waypoint_tags(tmp_path):
    api = make_api(tmp_path)

    # Point tags match by local name, so GPX 1.0 documents import too.
    route = api.import_gpx(gpx_document(
        "rtept", [("35.0", "139.0"), ("35.1", "139.1")], version="1.0",
    ))
    assert route["ok"] is True
    assert route["data"]["points"] == [[35.0, 139.0], [35.1, 139.1]]

    waypoints = api.import_gpx(gpx_document(
        "wpt", [("35.0", "139.0"), ("35.1", "139.1")],
    ))
    assert waypoints["ok"] is True
    assert waypoints["data"]["count"] == 2


def test_import_gpx_rejects_bad_documents(tmp_path):
    api = make_api(tmp_path)

    invalid_xml = api.import_gpx("<gpx><trkpt")
    assert invalid_xml["ok"] is False
    assert "not valid XML" in invalid_xml["error"]

    empty = api.import_gpx("")
    assert empty["ok"] is False
    assert empty["error"] == "The GPX file is empty."

    non_string = api.import_gpx(None)
    assert non_string["ok"] is False

    too_few = api.import_gpx(gpx_document("trkpt", [("35.0", "139.0")]))
    assert too_few["ok"] is False
    assert "at least two points" in too_few["error"]

    out_of_range = api.import_gpx(gpx_document(
        "trkpt", [("95.0", "139.0"), ("35.0", "139.0")],
    ))
    assert out_of_range["ok"] is False
    assert "outside the coordinate ranges" in out_of_range["error"]

    non_numeric = api.import_gpx(gpx_document(
        "trkpt", [("abc", "139.0"), ("35.0", "139.0")],
    ))
    assert non_numeric["ok"] is False
    assert "non-numeric" in non_numeric["error"]

    missing_attribute = api.import_gpx(
        '<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">'
        '<trkpt lat="35.0"></trkpt><trkpt lat="35.1" lon="139.1"></trkpt>'
        "</gpx>"
    )
    assert missing_attribute["ok"] is False
    assert "missing its lat or lon" in missing_attribute["error"]

    nan = api.import_gpx(gpx_document(
        "trkpt", [("nan", "139.0"), ("35.0", "139.0")],
    ))
    assert nan["ok"] is False
    assert "non-finite" in nan["error"]


def test_build_gpx_writes_a_round_trippable_document(tmp_path):
    import xml.etree.ElementTree as ET

    api = make_api(tmp_path)
    points = [(35.0, 139.0), (35.001, 139.001)]

    text = api.build_gpx(points)

    assert isinstance(text, str)
    assert 'xmlns="http://www.topografix.com/GPX/1/1"' in text
    assert 'version="1.1"' in text
    assert 'creator="set-geo-loc"' in text
    assert text.count("<trkpt ") == 2

    # The document parses back to the same coordinates.
    root = ET.fromstring(text)
    parsed = [
        (float(pt.attrib["lat"]), float(pt.attrib["lon"]))
        for pt in root.iter()
        if pt.tag.rpartition("}")[-1] == "trkpt"
    ]
    assert parsed == points


def test_export_gpx_writes_an_importable_file(tmp_path):
    api = make_api(tmp_path)
    points = [(35.0, 139.0), (35.001, 139.001), (35.002, 139.002)]
    target = tmp_path / "trail.gpx"

    result = api.export_gpx(points, path=target)

    assert result["ok"] is True
    assert result["data"]["count"] == 3
    assert result["data"]["path"] == str(target)
    assert target.exists()

    # What was written imports back as the same points.
    reimported = api.import_gpx(target.read_text(encoding="utf-8"))
    assert reimported["ok"] is True
    assert reimported["data"]["points"] == [list(p) for p in points]


def test_export_gpx_rejects_bad_points(tmp_path):
    api = make_api(tmp_path)

    too_few = api.export_gpx([(35.0, 139.0)], path=tmp_path / "x.gpx")
    assert too_few["ok"] is False

    not_pairs = api.export_gpx("ab", path=tmp_path / "x.gpx")
    assert not_pairs["ok"] is False


def test_set_routing_url_accepts_http_endpoints(tmp_path):
    api = make_api(tmp_path)

    local = api.set_routing_url("http://localhost:5000/route/v1/driving")
    assert local["ok"] is True
    assert local["data"]["url"] == "http://localhost:5000/route/v1/driving"
    assert api._routing_url == "http://localhost:5000/route/v1/driving"

    secure = api.set_routing_url("https://osrm.example.com/route/v1/driving")
    assert secure["ok"] is True
    assert api._routing_url == "https://osrm.example.com/route/v1/driving"


def test_set_routing_url_rejects_other_urls(tmp_path):
    api = make_api(tmp_path)

    for bad in ["ftp://x", "", None, "not a url"]:
        result = api.set_routing_url(bad)
        assert result["ok"] is False, bad
        assert "must start with http:// or https://" in result["error"]
    assert api._routing_url == "https://router.project-osrm.org/route/v1/driving"


def test_live_movement_simulation_settings_endpoints(tmp_path):
    class LiveFakeMovementSimulation(FakeMovementSimulation):
        def set_destination(self, dest):
            self.calls.append(("set_destination", dest))

        def set_loop(self, loop):
            self.calls.append(("set_loop", loop))

        def set_natural_motion(self, enabled):
            self.calls.append(("set_natural_motion", enabled))

        def set_stationary_drift(self, enabled):
            self.calls.append(("set_stationary_drift", enabled))

    movement_simulation = LiveFakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)

    assert api.set_movement_simulation_destination("35.5", "139.5")["ok"] is True
    assert api.set_movement_simulation_destination(None, None)["ok"] is True
    assert api.set_movement_simulation_destination("35.5", None)["ok"] is False
    assert api.set_movement_simulation_loop(True)["ok"] is True
    assert api.set_movement_simulation_natural_motion(True)["ok"] is True
    assert api.set_movement_simulation_stationary_drift(True)["ok"] is True

    assert movement_simulation.calls == [
        ("set_destination", (35.5, 139.5)),
        ("set_destination", None),
        ("set_loop", True),
        ("set_natural_motion", True),
        ("set_stationary_drift", True),
    ]


def test_live_waypoint_and_gpx_clear_endpoints(tmp_path):
    # The route of an active run is replaced live, and an imported GPX
    # route can be dropped without stopping the run.
    class LiveFakeMovementSimulation(FakeMovementSimulation):
        def set_waypoints(self, waypoints):
            self.calls.append(("set_waypoints", waypoints))

        def clear_gpx(self):
            self.calls.append(("clear_gpx",))

    movement_simulation = LiveFakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)

    result = api.set_movement_simulation_waypoints(
        [[35.001, 139.0], [35.002, 139.001]]
    )

    assert result["ok"] is True
    assert result["data"] == movement_simulation.status_result
    assert movement_simulation.calls == [
        ("set_waypoints", [(35.001, 139.0), (35.002, 139.001)]),
    ]

    # An empty route clears it; a malformed one is refused and never
    # reaches the player.
    assert api.set_movement_simulation_waypoints([])["ok"] is True
    assert api.set_movement_simulation_waypoints([[35.0]])["ok"] is False
    assert api.clear_movement_simulation_gpx()["ok"] is True

    assert movement_simulation.calls == [
        ("set_waypoints", [(35.001, 139.0), (35.002, 139.001)]),
        ("set_waypoints", []),
        ("clear_gpx",),
    ]


# --- startup environment check -----------------------------------------

def test_check_environment_reports_available(tmp_path):
    api = make_api(tmp_path)

    result = api.check_environment()

    assert result == {"ok": True, "data": {
        "available": True, "message": None, "push_enabled": False,
    }}


def test_check_environment_reports_a_missing_devicectl_with_a_hint(tmp_path):
    runner = FakeRunner(
        returncode=1,
        stderr="xcode-select: error: unable to find utility devicectl",
    )
    api = make_api(tmp_path, runner=runner)

    result = api.check_environment()

    assert result["ok"] is True
    assert result["data"]["available"] is False
    assert "xcode-select --install" in result["data"]["message"]


def test_default_movement_simulation_cancels_in_flight_calls_on_stop(tmp_path):
    # The default player must wire devicectl.cancel_active so a stop
    # unblocks an in-flight devicectl call right away instead of hitting
    # the join timeout.
    api = Api(runner=FakeRunner(), store_path=tmp_path / "locations.db")

    assert api._movement_simulation._cancel_position is devicectl.cancel_active


# --- backend event push -------------------------------------------------

class FakeWindow:
    """Records the scripts the backend evaluates in the page."""

    def __init__(self):
        self.scripts = []

    def evaluate_js(self, script):
        self.scripts.append(script)


def test_check_environment_reports_push_enabled_with_an_emit_seam(tmp_path):
    api = make_api(tmp_path, emit_event=lambda name, payload: None)

    result = api.check_environment()

    assert result["data"]["push_enabled"] is True


def test_a_running_simulation_pushes_movement_status_events(tmp_path, monkeypatch):
    # The default player is wired to the emit seam: its status changes
    # must reach the seam as movement_status events. Shorten the real
    # step sleep so the test does not sleep real seconds.
    monkeypatch.setattr("set_geo_loc.movement.STEP_SECONDS", 0.05)
    events = []
    osrm_route = {
        "routes": [
            {"geometry": {"coordinates": [[139.0, 35.0], [139.001, 35.0005]]}}
        ]
    }
    api = make_api(
        tmp_path,
        fetch_json=FakeFetch(payload=osrm_route),
        emit_event=lambda name, payload: events.append((name, payload)),
    )  # movement_simulation=None -> default player
    set_a_location(api)

    started = api.start_movement_simulation(UDID, "10")
    assert started["ok"] is True
    try:
        deadline = time.monotonic() + 5.0
        event = None
        while event is None:
            for name, payload in events:
                if name == "movement_status" and payload["running"]:
                    event = payload
                    break
            if event is None:
                if time.monotonic() > deadline:
                    raise AssertionError(
                        "no running movement_status event within the timeout"
                    )
                time.sleep(0.01)
        # The first event carries the run the test just started.
        assert event["start"] == {"lat": 35.0, "lon": 139.0}
        assert event["current"] == {"lat": 35.0, "lon": 139.0}
        assert event["speed_kmh"] == 10.0
    finally:
        api.stop_movement_simulation()


def test_an_attached_window_receives_pushed_scripts(tmp_path, monkeypatch):
    # With a window attached, events go to window.evaluate_js as a
    # __onBackendEvent script: the page receives them without polling.
    monkeypatch.setattr("set_geo_loc.movement.STEP_SECONDS", 0.05)
    monkeypatch.setattr("set_geo_loc.api.STORE_WATCH_SECONDS", 0.05)
    window = FakeWindow()
    osrm_route = {
        "routes": [
            {"geometry": {"coordinates": [[139.0, 35.0], [139.001, 35.0005]]}}
        ]
    }
    api = make_api(tmp_path, fetch_json=FakeFetch(payload=osrm_route))
    api.attach_window(window)
    try:
        assert api.check_environment()["data"]["push_enabled"] is True
        set_a_location(api)
        started = api.start_movement_simulation(UDID, "10")
        assert started["ok"] is True
        deadline = time.monotonic() + 5.0
        while not any("movement_status" in s for s in window.scripts):
            if time.monotonic() > deadline:
                raise AssertionError("no movement_status script reached the window")
            time.sleep(0.01)
    finally:
        api.stop_movement_simulation()
        api.detach_window()

    script = next(s for s in window.scripts if "movement_status" in s)
    assert script.startswith("window.__onBackendEvent && window.__onBackendEvent(")
    assert '"movement_status"' in script
    assert '"running": true' in script


def test_the_store_watcher_pushes_locations_changed(tmp_path, monkeypatch):
    # An edit of the store file must reach the page without a frontend
    # poll; shortening the watch interval keeps the test fast.
    monkeypatch.setattr("set_geo_loc.api.STORE_WATCH_SECONDS", 0.05)
    window = FakeWindow()
    api = make_api(tmp_path)
    api.attach_window(window)
    watcher = api._store_watcher
    try:
        # Keep changing the store until the watcher reports a change:
        # whenever the watcher records its baseline token, a later pass
        # sees a different one and pushes the event.
        deadline = time.monotonic() + 5.0
        changed = False
        spot = 0
        while time.monotonic() < deadline and not changed:
            api.add_location(f"spot-{spot}", "35.0", "139.0")
            spot += 1
            time.sleep(0.02)
            changed = any("locations_changed" in s for s in window.scripts)
        assert changed, "the store watcher never pushed locations_changed"
    finally:
        api.detach_window()

    assert not watcher.is_alive()
    assert api.check_environment()["data"]["push_enabled"] is False


# --- saved locations import/export ---------------------------------------

def test_import_locations_adds_new_records_and_reports_counts(tmp_path):
    import json

    api = make_api(tmp_path)
    api.add_location("Tokyo", "35.6762", "139.6503")

    result = api.import_locations(json.dumps([
        {"name": "Tokyo", "latitude": 35.6762, "longitude": 139.6503},
        {"name": "Dublin", "latitude": 53.3498, "longitude": -6.2603},
        {"name": "Osaka", "latitude": 34.6812, "longitude": 135.5674},
    ]))

    assert result == {"ok": True, "data": {"added": 2, "skipped": 1}}
    names = [r["name"] for r in api.list_locations()["data"]]
    assert names == ["Tokyo", "Dublin", "Osaka"]


def test_import_locations_rejects_empty_or_invalid_json(tmp_path):
    api = make_api(tmp_path)

    for text in ("", "   ", "{not json", "42", '"text"', "null"):
        result = api.import_locations(text)
        assert result["ok"] is False, text

    assert api.list_locations()["data"] == []


def test_import_locations_rejects_malformed_records_atomically(tmp_path):
    import json

    api = make_api(tmp_path)
    api.add_location("Tokyo", "35.6762", "139.6503")

    result = api.import_locations(json.dumps([
        {"name": "Dublin", "latitude": 53.3498, "longitude": -6.2603},
        {"name": "Nowhere", "latitude": 99.0, "longitude": 0.0},
    ]))

    assert result["ok"] is False
    assert [r["name"] for r in api.list_locations()["data"]] == ["Tokyo"]


def test_export_locations_writes_pretty_json(tmp_path):
    import json

    api = make_api(tmp_path)
    api.add_location("Tokyo", "35.6762", "139.6503")
    api.add_location("Dublin", "53.3498", "-6.2603")
    target = tmp_path / "exported.json"

    result = api.export_locations(path=target)

    assert result["ok"] is True
    assert result["data"] == {"path": str(target), "count": 2}
    text = target.read_text(encoding="utf-8")
    records = json.loads(text)
    assert [r["name"] for r in records] == ["Tokyo", "Dublin"]
    assert set(records[0]) == {"id", "name", "latitude", "longitude"}
    # Pretty-printed with two-space indentation, ready to re-import.
    assert text == json.dumps(records, indent=2)
    assert '\n    "name"' in text


def test_exported_locations_file_reimports_as_all_duplicates(tmp_path):
    api = make_api(tmp_path)
    api.add_location("Tokyo", "35.6762", "139.6503")
    target = tmp_path / "export.json"

    exported = api.export_locations(path=target)
    result = api.import_locations(target.read_text(encoding="utf-8"))

    assert exported["ok"] is True
    assert result == {"ok": True, "data": {"added": 0, "skipped": 1}}


def test_export_locations_fails_when_there_is_nothing_to_export(tmp_path):
    api = make_api(tmp_path)

    result = api.export_locations(path=tmp_path / "out.json")

    assert result["ok"] is False
    assert "No saved locations" in result["error"]


def test_export_locations_handles_string_dialog_result_on_macos(tmp_path, monkeypatch):
    import json
    import sys
    from types import SimpleNamespace

    out = tmp_path / "dialog-locations.json"

    class FakeWindow:
        def create_file_dialog(self, *args, **kwargs):
            # macOS Cocoa returns a plain string path.
            return str(out)

    monkeypatch.setitem(
        sys.modules,
        "webview",
        SimpleNamespace(SAVE_DIALOG=1, windows=[FakeWindow()]),
    )
    api = make_api(tmp_path)
    api.add_location("Tokyo", "35.6762", "139.6503")
    result = api.export_locations()

    assert result == {"ok": True, "data": {"path": str(out), "count": 1}}
    assert json.loads(out.read_text(encoding="utf-8"))[0]["name"] == "Tokyo"


def test_export_locations_accepts_a_tuple_dialog_result(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    out = tmp_path / "dialog-locations.json"

    class FakeWindow:
        def create_file_dialog(self, *args, **kwargs):
            # Other platforms return a one-element tuple or list.
            return (str(out),)

    monkeypatch.setitem(
        sys.modules,
        "webview",
        SimpleNamespace(SAVE_DIALOG=1, windows=[FakeWindow()]),
    )
    api = make_api(tmp_path)
    api.add_location("Tokyo", "35.6762", "139.6503")
    result = api.export_locations()

    assert result == {"ok": True, "data": {"path": str(out), "count": 1}}
    assert out.is_file()


def test_export_locations_reports_a_cancelled_dialog(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    class FakeWindow:
        def create_file_dialog(self, *args, **kwargs):
            return None

    monkeypatch.setitem(
        sys.modules,
        "webview",
        SimpleNamespace(SAVE_DIALOG=1, windows=[FakeWindow()]),
    )
    api = make_api(tmp_path)
    api.add_location("Tokyo", "35.6762", "139.6503")
    result = api.export_locations()

    assert result["ok"] is False
    assert "cancelled" in result["error"]


# --- routes --------------------------------------------------------------


def test_list_routes_is_empty_before_any_add(tmp_path):
    api = make_api(tmp_path)

    assert api.list_routes() == {"ok": True, "data": []}


def test_add_route_and_list_routes(tmp_path):
    api = make_api(tmp_path)

    added = api.add_route("Morning loop", [[35.6762, 139.6503], [35.68, 139.66]])

    assert added["ok"] is True
    assert added["data"]["name"] == "Morning loop"
    assert added["data"]["waypoints"] == [[35.6762, 139.6503], [35.68, 139.66]]
    listing = api.list_routes()
    assert listing["ok"] is True
    assert listing["data"] == [added["data"]]


def test_add_route_accepts_numeric_strings_from_the_js_bridge(tmp_path):
    api = make_api(tmp_path)

    result = api.add_route("Loop", [["35.6762", "139.6503"], [35.68, "139.66"]])

    assert result["ok"] is True
    assert result["data"]["waypoints"] == [[35.6762, 139.6503], [35.68, 139.66]]


def test_add_route_rejects_empty_waypoints(tmp_path):
    api = make_api(tmp_path)

    for waypoints in ([], ()):
        result = api.add_route("Loop", waypoints)
        assert result["ok"] is False
        assert "at least one waypoint" in result["error"]
    assert api.list_routes()["data"] == []


def test_add_route_rejects_bad_input(tmp_path):
    api = make_api(tmp_path)

    blank = api.add_route("   ", [[1.0, 2.0]])
    malformed = api.add_route("Loop", [[1.0]])
    out_of_range = api.add_route("Loop", [["91", "0"]])
    not_a_number = api.add_route("Loop", [["abc", "0"]])
    not_a_list = api.add_route("Loop", "35.0,139.0")

    assert blank["ok"] is False
    assert "Route name" in blank["error"]
    assert malformed["ok"] is False
    assert out_of_range["ok"] is False
    assert "Latitude" in out_of_range["error"]
    assert not_a_number["ok"] is False
    assert "number" in not_a_number["error"]
    assert not_a_list["ok"] is False
    assert api.list_routes()["data"] == []


def test_update_route_renames_and_replaces_waypoints(tmp_path):
    api = make_api(tmp_path)
    route_id = api.add_route("Loop", [[1.0, 2.0]])["data"]["id"]

    renamed = api.update_route(route_id, "  Renamed  ")
    replaced = api.update_route(route_id, "Renamed", [["3.0", "4.0"], [5.0, 6.0]])

    assert renamed["ok"] is True
    assert renamed["data"]["name"] == "Renamed"
    assert renamed["data"]["waypoints"] == [[1.0, 2.0]]
    assert replaced["ok"] is True
    assert replaced["data"]["waypoints"] == [[3.0, 4.0], [5.0, 6.0]]
    assert api.list_routes()["data"][0]["waypoints"] == [[3.0, 4.0], [5.0, 6.0]]


def test_update_route_rejects_bad_input(tmp_path):
    api = make_api(tmp_path)
    route_id = api.add_route("Loop", [[1.0, 2.0]])["data"]["id"]

    blank = api.update_route(route_id, "   ")
    empty = api.update_route(route_id, "Loop", [])
    bad_point = api.update_route(route_id, "Loop", [[1.0]])
    missing = api.update_route("no-such-id", "Loop")

    assert blank["ok"] is False
    assert "Route name" in blank["error"]
    assert empty["ok"] is False
    assert "at least one waypoint" in empty["error"]
    assert bad_point["ok"] is False
    assert missing["ok"] is False
    assert "not found" in missing["error"]
    assert api.list_routes()["data"][0]["waypoints"] == [[1.0, 2.0]]


def test_remove_route(tmp_path):
    api = make_api(tmp_path)
    route_id = api.add_route("Loop", [[1.0, 2.0]])["data"]["id"]

    removed = api.remove_route(route_id)

    assert removed == {"ok": True, "data": None}
    assert api.list_routes()["data"] == []


def test_remove_unknown_route_fails(tmp_path):
    api = make_api(tmp_path)

    result = api.remove_route("no-such-id")

    assert result["ok"] is False
    assert "not found" in result["error"]


# --- favorites, tags and recent history ----------------------------------


def test_add_location_stores_favorite_and_tags(tmp_path):
    api = make_api(tmp_path)

    added = api.add_location("Tokyo", "35.6762", "139.6503",
                             tags=" JP , asia ", favorite=True)

    assert added["ok"] is True
    assert added["data"]["favorite"] is True
    assert added["data"]["tags"] == ["jp", "asia"]
    listed = api.list_locations()["data"][0]
    assert listed["favorite"] is True
    assert listed["tags"] == ["jp", "asia"]


def test_update_location_keeps_and_replaces_favorite_and_tags(tmp_path):
    api = make_api(tmp_path)
    location_id = api.add_location("Tokyo", "35.6762", "139.6503",
                                   tags="jp", favorite=True)["data"]["id"]

    kept = api.update_location(location_id, "Osaka", "34.6812", "135.5674")
    replaced = api.update_location(location_id, "Osaka", "34.6812", "135.5674",
                                   tags="asia", favorite=False)

    assert kept["data"]["favorite"] is True
    assert kept["data"]["tags"] == ["jp"]
    assert replaced["data"]["favorite"] is False
    assert replaced["data"]["tags"] == ["asia"]


def test_set_favorite_and_set_tags(tmp_path):
    api = make_api(tmp_path)
    location_id = api.add_location("Tokyo", "35.6762", "139.6503")["data"]["id"]

    starred = api.set_favorite(location_id, True)
    tagged = api.set_tags(location_id, ["JP", "asia"])

    assert starred["ok"] is True
    assert starred["data"]["favorite"] is True
    assert tagged["ok"] is True
    assert tagged["data"]["favorite"] is True
    assert tagged["data"]["tags"] == ["jp", "asia"]
    assert api.set_favorite("no-such-id", True)["ok"] is False
    assert api.set_tags("no-such-id", "jp")["ok"] is False


def test_list_tags_reports_tags_in_use(tmp_path):
    api = make_api(tmp_path)
    api.add_location("Tokyo", "35.0", "139.0", tags="jp, asia")
    api.add_location("Osaka", "34.0", "135.0", tags=["jp"])

    assert api.list_tags() == {"ok": True, "data": ["asia", "jp"]}


def test_query_locations_filters_by_tag_and_favorites(tmp_path):
    api = make_api(tmp_path)
    api.add_location("Tokyo", "35.0", "139.0", tags="jp")
    api.add_location("JPN", "36.0", "140.0", tags="jpn", favorite=True)
    api.add_location("Dublin", "53.0", "-6.0", tags="jp", favorite=True)

    tagged = api.query_locations(tag="jp")
    favorites = api.query_locations(favorites_only=True)
    first = api.query_locations(favorites_first=True)

    assert [r["name"] for r in tagged["data"]["items"]] == ["Tokyo", "Dublin"]
    assert [r["name"] for r in favorites["data"]["items"]] == ["JPN", "Dublin"]
    assert [r["name"] for r in first["data"]["items"]] == [
        "JPN", "Dublin", "Tokyo",
    ]
    assert first["data"]["total"] == 3


def test_export_and_import_round_trip_favorites_and_tags(tmp_path):
    import json

    api = make_api(tmp_path)
    api.add_location("Tokyo", "35.6762", "139.6503", tags="jp", favorite=True)
    api.add_location("Dublin", "53.3498", "-6.2603")
    target = tmp_path / "export.json"

    api.export_locations(path=target)
    exported = json.loads(target.read_text(encoding="utf-8"))

    # The plain record keeps its four base keys; only the tagged record
    # carries favorite and tags.
    assert set(exported[0]) == {
        "id", "name", "latitude", "longitude", "favorite", "tags",
    }
    assert exported[0]["favorite"] is True
    assert exported[0]["tags"] == ["jp"]
    assert set(exported[1]) == {"id", "name", "latitude", "longitude"}

    fresh = make_api(tmp_path / "other")
    result = fresh.import_locations(target.read_text(encoding="utf-8"))

    assert result == {"ok": True, "data": {"added": 2, "skipped": 0}}
    records = {r["name"]: r for r in fresh.list_locations()["data"]}
    assert records["Tokyo"]["favorite"] is True
    assert records["Tokyo"]["tags"] == ["jp"]
    assert records["Dublin"]["favorite"] is False
    assert records["Dublin"]["tags"] == []


def test_list_history_is_empty_before_any_apply(tmp_path):
    api = make_api(tmp_path)

    assert api.list_history() == {"ok": True, "data": []}


def test_set_location_records_history(tmp_path):
    api = make_api(tmp_path)
    location_id = api.add_location("Tokyo", "35.6762", "139.6503")["data"]["id"]

    api.set_location(UDID, location_id)

    history = api.list_history()["data"]
    assert [entry["name"] for entry in history] == ["Tokyo"]
    assert history[0]["latitude"] == 35.6762


def test_set_coordinates_records_history_with_a_coordinate_name(tmp_path):
    api = make_api(tmp_path)

    api.set_coordinates(UDID, "35.68", "139.76")

    history = api.list_history()["data"]
    assert [entry["name"] for entry in history] == ["35.6800, 139.7600"]


def test_clear_history(tmp_path):
    api = make_api(tmp_path)
    api.set_coordinates(UDID, "35.68", "139.76")

    cleared = api.clear_history()

    assert cleared == {"ok": True, "data": None}
    assert api.list_history() == {"ok": True, "data": []}


def test_a_history_failure_does_not_break_applying_a_location(tmp_path, monkeypatch):
    api = make_api(tmp_path)
    location_id = api.add_location("Tokyo", "35.6762", "139.6503")["data"]["id"]

    def boom(*args, **kwargs):
        raise RuntimeError("history is unavailable")

    monkeypatch.setattr(api._store, "record_history", boom)

    result = api.set_location(UDID, location_id)

    assert result["ok"] is True
    assert result["data"] == {"name": "Tokyo"}


# --- Section 3: routing profiles, step interval, multi-device APIs -----


class ReplanMovementSimulation(FakeMovementSimulation):
    """Fake player that records replan() calls from a routing switch."""

    def __init__(self):
        super().__init__()
        self.replanned = 0

    def replan(self):
        self.replanned += 1


class StepMovementSimulation(FakeMovementSimulation):
    """Fake player that supports the live step-interval setter."""

    def set_step_seconds(self, seconds):
        self.calls.append(("set_step_seconds", seconds))
        self.status_result = {**self.status_result, "step_seconds": seconds}


class SelectiveFailRunner(FakeRunner):
    """Runner that fails devicectl for the named devices only."""

    def __init__(self, fail_udids=()):
        super().__init__()
        self.fail_udids = set(fail_udids)

    def __call__(self, argv):
        self.calls.append(list(argv))
        device = argv[argv.index("--device") + 1] if "--device" in argv else ""
        if device in self.fail_udids:
            return subprocess.CompletedProcess(argv, 1, "", "ERROR: no such device")
        return subprocess.CompletedProcess(argv, 0, "", "")


def _device_payload(*devices):
    """A devicectl list-devices payload from (udid, boot_state, connection)."""
    return {
        "result": {
            "devices": [
                {
                    "identifier": f"core-{udid}",
                    "properties": {
                        "state": {"name": udid, "bootState": boot_state},
                        "hardware": {"udid": udid, "reality": "physical"},
                        "connection": {"state": connection},
                    },
                }
                for udid, boot_state, connection in devices
            ]
        }
    }


def test_set_routing_profile_switches_between_named_profiles(tmp_path):
    movement_simulation = ReplanMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)

    for profile, url in (
        ("driving", "https://router.project-osrm.org/route/v1/driving"),
        ("foot", "https://routing.openstreetmap.de/routed-foot/route/v1/foot"),
        ("bike", "https://routing.openstreetmap.de/routed-bike/route/v1/bike"),
    ):
        result = api.set_routing_profile(profile)

        assert result == {"ok": True, "data": {"profile": profile, "url": url}}
        assert api._routing_url == url
        assert api._routing_profile == profile

    # Case and surrounding whitespace are ignored.
    assert api.set_routing_profile("  FOOT  ")["data"]["profile"] == "foot"
    assert movement_simulation.replanned == 4


def test_set_routing_profile_rejects_unknown_profiles(tmp_path):
    movement_simulation = ReplanMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)

    for bad in ("walking", "", None, 42):
        result = api.set_routing_profile(bad)

        assert result["ok"] is False, bad
        assert "routing profile" in result["error"], bad

    assert api._routing_url == "https://router.project-osrm.org/route/v1/driving"
    assert api._routing_profile == "driving"
    assert movement_simulation.replanned == 0


def test_set_routing_url_labels_named_and_custom_profiles(tmp_path):
    api = make_api(tmp_path)

    api.set_routing_url("https://routing.openstreetmap.de/routed-foot/route/v1/foot")
    assert api._routing_profile == "foot"

    api.set_routing_url("http://localhost:5000/route/v1/driving")
    assert api._routing_profile == "custom"


def test_start_movement_simulation_forwards_step_seconds(tmp_path):
    movement_simulation = KwargsMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    set_a_location(api, lat="35.0", lon="139.0")

    result = api.start_movement_simulation(UDID, "10", step_seconds="2.5")

    assert result["ok"] is True
    assert movement_simulation.kwargs == {"step_seconds": 2.5}

    result = api.start_movement_simulation(UDID, "10", step_seconds="11")

    assert result["ok"] is False
    assert "Step interval" in result["error"]
    assert movement_simulation.kwargs == {"step_seconds": 2.5}  # unchanged


def test_set_movement_simulation_step_seconds_validates_and_delegates(tmp_path):
    movement_simulation = StepMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)

    result = api.set_movement_simulation_step_seconds("2.5")

    assert result["ok"] is True
    assert movement_simulation.calls[-1] == ("set_step_seconds", 2.5)
    assert result["data"]["step_seconds"] == 2.5

    for bad in ("0", "11", "abc"):
        result = api.set_movement_simulation_step_seconds(bad)

        assert result["ok"] is False, bad
        assert "Step interval" in result["error"], bad


def test_device_statuses_reports_applied_positions_and_active_device(tmp_path):
    movement_simulation = FakeMovementSimulation()
    api = make_api(tmp_path, movement_simulation=movement_simulation)
    location_a = api.add_location("A", "35.0", "139.0")["data"]["id"]
    location_b = api.add_location("B", "34.0", "138.0")["data"]["id"]
    api.set_location("udid-a", location_a)
    api.set_location("udid-b", location_b)

    result = api.device_statuses()

    assert result == {"ok": True, "data": {
        "udid-a": {"latitude": 35.0, "longitude": 139.0, "simulating": False},
        "udid-b": {"latitude": 34.0, "longitude": 138.0, "simulating": False},
    }}

    movement_simulation.status_result = {
        **movement_simulation.status_result, "running": True, "udid": "udid-a",
    }
    result = api.device_statuses()

    assert result["data"]["udid-a"]["simulating"] is True
    assert result["data"]["udid-b"]["simulating"] is False


def test_device_statuses_includes_an_active_device_not_yet_applied(tmp_path):
    movement_simulation = FakeMovementSimulation()
    movement_simulation.status_result = {
        **movement_simulation.status_result,
        "running": True,
        "udid": "udid-x",
        "current": {"lat": 35.5, "lon": 139.5},
    }
    api = make_api(tmp_path, movement_simulation=movement_simulation)

    result = api.device_statuses()

    assert result == {"ok": True, "data": {
        "udid-x": {"latitude": 35.5, "longitude": 139.5, "simulating": True},
    }}


def test_set_location_all_applies_to_the_given_devices(tmp_path):
    movement_simulation = FakeMovementSimulation()
    runner = FakeRunner()
    api = make_api(tmp_path, runner=runner, movement_simulation=movement_simulation)
    location_id = api.add_location("Tokyo", "35.0", "139.0")["data"]["id"]

    result = api.set_location_all(location_id, ["udid-a", "udid-b", "udid-a"])

    assert result == {"ok": True, "data": {
        "name": "Tokyo", "applied": ["udid-a", "udid-b"], "errors": {},
    }}
    devices = [
        argv[argv.index("--device") + 1]
        for argv in runner.calls if "coordinate" in argv
    ]
    assert devices == ["udid-a", "udid-b"]  # deduplicated, order kept
    assert movement_simulation.calls.count(("stop",)) == 1
    assert api.device_position("udid-a")["data"] == {
        "latitude": 35.0, "longitude": 139.0,
    }
    assert api.device_position("udid-b")["data"] == {
        "latitude": 35.0, "longitude": 139.0,
    }
    assert [entry["name"] for entry in api.list_history()["data"]] == ["Tokyo"]


def test_set_location_all_reports_partial_failures(tmp_path):
    runner = SelectiveFailRunner(fail_udids={"udid-bad"})
    api = make_api(tmp_path, runner=runner)
    location_id = api.add_location("Tokyo", "35.0", "139.0")["data"]["id"]

    result = api.set_location_all(location_id, ["udid-ok", "udid-bad"])

    assert result["ok"] is True
    assert result["data"]["applied"] == ["udid-ok"]
    assert "no such device" in result["data"]["errors"]["udid-bad"]
    assert api.device_position("udid-ok")["data"] is not None
    assert api.device_position("udid-bad")["data"] is None


def test_set_location_all_fails_when_every_device_fails(tmp_path):
    runner = FakeRunner(returncode=1, stderr="ERROR: nope")
    api = make_api(tmp_path, runner=runner)
    location_id = api.add_location("Tokyo", "35.0", "139.0")["data"]["id"]

    result = api.set_location_all(location_id, ["udid-a", "udid-b"])

    assert result["ok"] is False
    assert "Could not set the location on any device" in result["error"]
    assert api.device_position("udid-a")["data"] is None


def test_set_location_all_fails_without_target_devices(tmp_path):
    runner = FakeRunner(payload=_device_payload())
    api = make_api(tmp_path, runner=runner)
    location_id = api.add_location("Tokyo", "35.0", "139.0")["data"]["id"]

    result = api.set_location_all(location_id)

    assert result == {"ok": False, "error": "No connected devices found."}


def test_set_location_all_discovers_connected_booted_devices(tmp_path):
    payload = _device_payload(
        ("udid-connected", "booted", "connected"),
        ("udid-offline", "booted", "disconnected"),
        ("udid-shut", "shutdown", "connected"),
    )
    runner = FakeRunner(payload=payload)
    api = make_api(tmp_path, runner=runner)
    location_id = api.add_location("Tokyo", "35.0", "139.0")["data"]["id"]

    result = api.set_location_all(location_id)

    assert result["data"]["applied"] == ["udid-connected"]


def test_set_location_all_falls_back_to_booted_devices(tmp_path):
    payload = _device_payload(("udid-booted", "booted", "disconnected"))
    runner = FakeRunner(payload=payload)
    api = make_api(tmp_path, runner=runner)
    location_id = api.add_location("Tokyo", "35.0", "139.0")["data"]["id"]

    result = api.set_location_all(location_id)

    assert result["data"]["applied"] == ["udid-booted"]


def test_set_coordinates_all_applies_to_the_given_devices(tmp_path):
    runner = FakeRunner()
    api = make_api(tmp_path, runner=runner)

    result = api.set_coordinates_all(
        "35.68", "139.76", ["udid-a", "udid-b"], label="Picked",
    )

    assert result == {"ok": True, "data": {
        "applied": ["udid-a", "udid-b"], "errors": {},
    }}
    argv = runner.calls[-1]
    assert "--latitude=35.680000" in argv
    assert "--longitude=139.760000" in argv
    assert api.device_position("udid-a")["data"] == {
        "latitude": 35.68, "longitude": 139.76,
    }
    assert [entry["name"] for entry in api.list_history()["data"]] == ["Picked"]


def test_set_coordinates_all_reports_partial_failures(tmp_path):
    runner = SelectiveFailRunner(fail_udids={"udid-bad"})
    api = make_api(tmp_path, runner=runner)

    result = api.set_coordinates_all("35.0", "139.0", ["udid-ok", "udid-bad"])

    assert result["ok"] is True
    assert result["data"]["applied"] == ["udid-ok"]
    assert "no such device" in result["data"]["errors"]["udid-bad"]


def test_set_coordinates_all_fails_when_every_device_fails(tmp_path):
    runner = FakeRunner(returncode=1, stderr="ERROR: nope")
    api = make_api(tmp_path, runner=runner)

    result = api.set_coordinates_all("35.0", "139.0", ["udid-a"])

    assert result["ok"] is False
    assert "Could not set the location on any device" in result["error"]


def test_set_coordinates_all_fails_without_target_devices(tmp_path):
    runner = FakeRunner(payload=_device_payload())
    api = make_api(tmp_path, runner=runner)

    result = api.set_coordinates_all("35.0", "139.0")

    assert result == {"ok": False, "error": "No connected devices found."}


def test_set_coordinates_all_rejects_bad_coordinates(tmp_path):
    runner = FakeRunner()
    api = make_api(tmp_path, runner=runner)

    assert api.set_coordinates_all("91", "0", ["udid-a"])["ok"] is False
    assert api.set_coordinates_all("abc", "0", ["udid-a"])["ok"] is False

    assert runner.calls == []
