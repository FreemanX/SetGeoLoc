"""Tests for the js_api bridge: composition, result shape, error propagation."""

import subprocess
from datetime import datetime, timezone

from set_geo_loc.api import Api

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


def make_api(tmp_path, runner=None, tz_lookup=None):
    return Api(
        runner=runner or FakeRunner(),
        store_path=tmp_path / "locations.json",
        tz_lookup=tz_lookup or (lambda lat, lon: "Asia/Tokyo"),
        now=lambda: datetime(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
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
    api = Api(runner=FakeRunner(), store_path=tmp_path / "locations.json")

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
