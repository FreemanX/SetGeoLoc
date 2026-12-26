"""Tests for the command line interface and its app.main dispatch.

Everything runs offline: the devicectl runner is a fake that writes the
JSON files devicectl would, and the store is a real SQLite database in
tmp_path with a deterministic timezone lookup.
"""

import io
import json
import re
import subprocess
from pathlib import Path

from set_geo_loc import cli
from set_geo_loc.store import LocationStore, StoreError

TOKYO = {
    "name": "Tokyo", "latitude": 35.6762, "longitude": 139.6503,
    "tags": ["japan", "asia"], "favorite": True,
}

SYDNEY = {
    "name": "Sydney", "latitude": -33.8688, "longitude": 151.2093,
    "tags": ["australia"], "favorite": False,
}


def make_store(tmp_path, records=()):
    """A real store in tmp_path, with a fixed timezone for every point."""
    store = LocationStore(
        tmp_path / "locations.db", tz_lookup=lambda lat, lon: "Etc/UTC"
    )
    for record in records:
        store.add(
            record["name"], record["latitude"], record["longitude"],
            tags=record.get("tags"), favorite=record.get("favorite", False),
        )
    return store


class FakeStore:
    """A store that fails where a test needs it to."""

    def __init__(self, records=(), history_error=None):
        self._records = list(records)
        self._history_error = history_error

    def list(self):
        return list(self._records)

    def record_history(self, name, latitude, longitude):
        if self._history_error is not None:
            raise self._history_error
        return {"name": name}


def raw_device(udid, name="Test iPhone", connection="connected", boot="booted",
               simulator=False, model="iPhone 17 Pro Max"):
    """One device in the shape devicectl writes to --json-output."""
    return {
        "identifier": udid,
        "properties": {
            "state": {
                "name": name,
                "bootState": boot,
                "visibilityClass": "simulators" if simulator else None,
            },
            "hardware": {
                "udid": udid,
                "platform": "iOS",
                "productType": "iPhone18,2",
                "marketingName": model,
                "reality": "simulated" if simulator else "physical",
            },
            "software": {"osVersionNumber": {"stringValue": "27.2.1"}},
            "connection": {"state": connection, "pairingState": "paired"},
        },
    }


class FakeRunner:
    """Imitates devicectl: records argv, writes the JSON list, can fail."""

    def __init__(self, devices=(), fail_udids=(), list_error=None):
        self.calls = []
        self.devices = list(devices)
        self.fail_udids = set(fail_udids)
        self.list_error = list_error

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[2:4] == ["list", "devices"]:
            if self.list_error is not None:
                return subprocess.CompletedProcess(argv, 1, "", self.list_error)
            payload = {"result": {"devices": self.devices}}
            Path(argv[argv.index("--json-output") + 1]).write_text(
                json.dumps(payload), encoding="utf-8"
            )
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "details" in argv:
            # The live connection probe: no payload, so the listed state stays.
            return subprocess.CompletedProcess(argv, 0, "", "")
        udid = argv[argv.index("--device") + 1] if "--device" in argv else ""
        if udid in self.fail_udids:
            return subprocess.CompletedProcess(
                argv, 1, "", "ERROR: device not connected"
            )
        return subprocess.CompletedProcess(argv, 0, "", "")


def run_cli(argv, store=None, runner=None):
    """Run cli.run with captured streams; return (code, out, err)."""
    out, err = io.StringIO(), io.StringIO()
    code = cli.run(argv, store=store, runner=runner, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def simulate_calls(runner):
    """The set_location commands the runner saw."""
    return [call for call in runner.calls if "coordinate" in call]


def clear_calls(runner):
    """The clear_location commands the runner saw."""
    return [call for call in runner.calls if "clear" in call]


# --- devices -----------------------------------------------------------


def test_devices_prints_a_line_per_device():
    runner = FakeRunner([raw_device("UDID-1", name="Test iPhone")])

    code, out, err = run_cli(["devices"], runner=runner)

    assert code == 0
    assert err == ""
    assert out.splitlines() == [
        "Test iPhone (iPhone 17 Pro Max) [UDID-1] connected, booted"
    ]


def test_devices_json_prints_the_normalized_list():
    runner = FakeRunner([raw_device("UDID-1")])

    code, out, _ = run_cli(["devices", "--json"], runner=runner)

    assert code == 0
    assert out.startswith("[\n")  # pretty-printed, not one line
    assert json.loads(out) == [
        {
            "udid": "UDID-1",
            "name": "Test iPhone",
            "model": "iPhone 17 Pro Max",
            "product_type": "iPhone18,2",
            "platform": "iOS",
            "os_version": "27.2.1",
            "connection_state": "connected",
            "boot_state": "booted",
            "simulator": False,
        }
    ]


def test_devices_without_devices_says_so():
    code, out, _ = run_cli(["devices"], runner=FakeRunner([]))

    assert code == 0
    assert out == "No devices found.\n"


def test_devices_json_without_devices_prints_an_empty_list():
    code, out, _ = run_cli(["devices", "--json"], runner=FakeRunner([]))

    assert code == 0
    assert json.loads(out) == []


def test_devices_reports_a_devicectl_failure():
    runner = FakeRunner([], list_error="ERROR: no devices connected")

    code, out, err = run_cli(["devices"], runner=runner)

    assert code == 1
    assert "no devices connected" in err


# --- list --------------------------------------------------------------


def test_list_prints_concise_lines(tmp_path):
    store = make_store(tmp_path, [TOKYO, SYDNEY])

    code, out, err = run_cli(["list"], store=store)

    assert code == 0
    assert err == ""
    assert out.splitlines() == [
        "\u2605 Tokyo (35.6762, 139.6503) [Etc/UTC] [japan, asia]",
        "Sydney (-33.8688, 151.2093) [Etc/UTC] [australia]",
    ]


def test_list_json_prints_the_matching_records(tmp_path):
    store = make_store(tmp_path, [TOKYO])

    code, out, _ = run_cli(["list", "--json"], store=store)

    assert code == 0
    assert out.startswith("[\n")  # pretty-printed, not one line
    records = json.loads(out)
    assert [record["name"] for record in records] == ["Tokyo"]
    assert records[0]["favorite"] is True
    assert records[0]["tags"] == ["japan", "asia"]


def test_list_filter_matches_the_name(tmp_path):
    store = make_store(tmp_path, [TOKYO, SYDNEY])

    code, out, _ = run_cli(["list", "--filter", "syd"], store=store)

    assert code == 0
    assert out.splitlines() == [
        "Sydney (-33.8688, 151.2093) [Etc/UTC] [australia]"
    ]


def test_list_tag_matches_a_whole_tag(tmp_path):
    store = make_store(tmp_path, [TOKYO, SYDNEY])

    code, out, _ = run_cli(["list", "--tag", "japan"], store=store)

    assert code == 0
    assert "Tokyo" in out
    assert "Sydney" not in out


def test_list_favorites_only_keeps_starred_records(tmp_path):
    store = make_store(tmp_path, [TOKYO, SYDNEY])

    code, out, _ = run_cli(["list", "--favorites"], store=store)

    assert code == 0
    assert "Tokyo" in out
    assert "Sydney" not in out


def test_list_without_saved_locations_says_so(tmp_path):
    code, out, _ = run_cli(["list"], store=make_store(tmp_path))

    assert code == 0
    assert out == "No saved locations.\n"


def test_list_without_matches_says_no_matching(tmp_path):
    store = make_store(tmp_path, [TOKYO])

    code, out, _ = run_cli(["list", "--filter", "nomatch"], store=store)

    assert code == 0
    assert out == "No matching locations.\n"


# --- set ---------------------------------------------------------------


def test_set_by_saved_name_is_case_insensitive(tmp_path):
    store = make_store(tmp_path, [TOKYO])
    runner = FakeRunner([raw_device("UDID-1")])

    code, out, err = run_cli(["set", "tokyo"], store=store, runner=runner)

    assert code == 0
    assert err == ""
    assert out == "Set Tokyo (35.676200, 139.650300) on UDID-1.\n"
    assert simulate_calls(runner) == [[
        "xcrun", "devicectl", "device", "simulate", "location", "coordinate",
        "--device", "UDID-1",
        "--latitude=35.676200", "--longitude=139.650300",
    ]]


def test_set_by_saved_id(tmp_path):
    store = make_store(tmp_path, [TOKYO, SYDNEY])
    sydney_id = store.list()[1]["id"]
    runner = FakeRunner([raw_device("UDID-1")])

    code, out, _ = run_cli(["set", sydney_id], store=store, runner=runner)

    assert code == 0
    assert "Sydney" in out
    assert simulate_calls(runner)[0][-2:] == [
        "--latitude=-33.868800", "--longitude=151.209300"
    ]


def test_set_by_raw_coordinates(tmp_path):
    store = make_store(tmp_path)
    runner = FakeRunner([raw_device("UDID-1")])

    code, out, _ = run_cli(["set", "35.6762, 139.6503"], store=store, runner=runner)

    assert code == 0
    assert out == "Set (35.676200, 139.650300) on UDID-1.\n"


def test_set_by_negative_raw_coordinates(tmp_path):
    # A leading minus must stay a positional target, not an option.
    store = make_store(tmp_path)
    runner = FakeRunner([raw_device("UDID-1")])

    code, out, _ = run_cli(
        ["set", "-33.8688,151.2093"], store=store, runner=runner
    )

    assert code == 0
    assert simulate_calls(runner)[0][-2:] == [
        "--latitude=-33.868800", "--longitude=151.209300"
    ]


def test_set_with_device_skips_the_device_lookup(tmp_path):
    store = make_store(tmp_path, [TOKYO])
    runner = FakeRunner([])

    code, out, _ = run_cli(
        ["set", "Tokyo", "--device", "CHOSEN"], store=store, runner=runner
    )

    assert code == 0
    assert runner.calls == [[
        "xcrun", "devicectl", "device", "simulate", "location", "coordinate",
        "--device", "CHOSEN",
        "--latitude=35.676200", "--longitude=139.650300",
    ]]


def test_set_default_picks_the_connected_booted_device(tmp_path):
    store = make_store(tmp_path, [TOKYO])
    runner = FakeRunner([
        raw_device("BOOTED-ONLY", connection="disconnected", boot="booted"),
        raw_device("CONNECTED-BOOTED", connection="connected", boot="booted"),
    ])

    code, _, _ = run_cli(["set", "Tokyo"], store=store, runner=runner)

    assert code == 0
    call = simulate_calls(runner)[0]
    assert call[call.index("--device") + 1] == "CONNECTED-BOOTED"


def test_set_default_ignores_a_connected_but_shutdown_device(tmp_path):
    store = make_store(tmp_path, [TOKYO])
    runner = FakeRunner([
        raw_device("CONNECTED-SHUTDOWN", connection="connected", boot="shutdown"),
        raw_device("BOOTED", connection="disconnected", boot="booted"),
    ])

    code, _, _ = run_cli(["set", "Tokyo"], store=store, runner=runner)

    assert code == 0
    call = simulate_calls(runner)[0]
    assert call[call.index("--device") + 1] == "BOOTED"


def test_set_default_falls_back_to_a_booted_device(tmp_path):
    store = make_store(tmp_path, [TOKYO])
    runner = FakeRunner([
        raw_device("FIRST-BOOTED", connection="disconnected", boot="booted"),
        raw_device("SECOND-BOOTED", connection="disconnected", boot="booted"),
    ])

    code, _, _ = run_cli(["set", "Tokyo"], store=store, runner=runner)

    assert code == 0
    call = simulate_calls(runner)[0]
    assert call[call.index("--device") + 1] == "FIRST-BOOTED"


def test_set_all_applies_to_every_connected_booted_device(tmp_path):
    store = make_store(tmp_path, [TOKYO])
    runner = FakeRunner([raw_device("D1"), raw_device("D2")])

    code, out, err = run_cli(["set", "Tokyo", "--all"], store=store, runner=runner)

    assert code == 0
    assert err == ""
    assert out.splitlines() == [
        "Set Tokyo (35.676200, 139.650300) on D1.",
        "Set Tokyo (35.676200, 139.650300) on D2.",
    ]


def test_set_all_succeeds_when_some_devices_fail(tmp_path):
    store = make_store(tmp_path, [TOKYO])
    runner = FakeRunner(
        [raw_device("D1"), raw_device("D2")], fail_udids={"D2"}
    )

    code, out, err = run_cli(["set", "Tokyo", "--all"], store=store, runner=runner)

    assert code == 0
    assert "D1" in out
    assert "error: D2" in err


def test_set_all_fails_when_every_device_fails(tmp_path):
    store = make_store(tmp_path, [TOKYO])
    runner = FakeRunner(
        [raw_device("D1"), raw_device("D2")], fail_udids={"D1", "D2"}
    )

    code, out, err = run_cli(["set", "Tokyo", "--all"], store=store, runner=runner)

    assert code == 1
    assert out == ""
    assert "error: D1" in err and "error: D2" in err


def test_set_records_the_applied_point_in_history(tmp_path):
    store = make_store(tmp_path, [TOKYO])
    runner = FakeRunner([raw_device("UDID-1")])

    run_cli(["set", "Tokyo"], store=store, runner=runner)

    history = store.list_history()
    assert [
        (entry["name"], entry["latitude"], entry["longitude"])
        for entry in history
    ] == [("Tokyo", 35.6762, 139.6503)]


def test_set_raw_coordinates_record_the_coordinates_as_the_label(tmp_path):
    store = make_store(tmp_path)
    runner = FakeRunner([raw_device("UDID-1")])

    run_cli(["set", "35.6762,139.6503"], store=store, runner=runner)

    assert store.list_history()[0]["name"] == "35.6762, 139.6503"


def test_set_survives_a_history_write_failure():
    store = FakeStore(
        [{"id": "id1", "name": "Tokyo", "latitude": 35.6762,
          "longitude": 139.6503}],
        history_error=RuntimeError("database is locked"),
    )
    runner = FakeRunner([raw_device("UDID-1")])

    code, out, err = run_cli(["set", "Tokyo"], store=store, runner=runner)

    assert code == 0
    assert "UDID-1" in out
    assert err == ""


def test_set_unknown_target_is_an_error(tmp_path):
    runner = FakeRunner([raw_device("UDID-1")])

    code, out, err = run_cli(
        ["set", "Nowhere"], store=make_store(tmp_path), runner=runner
    )

    assert code == 1
    assert out == ""
    assert "Unknown location" in err
    assert runner.calls == []


def test_set_out_of_range_coordinates_is_an_error(tmp_path):
    runner = FakeRunner([raw_device("UDID-1")])

    code, out, err = run_cli(
        ["set", "91,0"], store=make_store(tmp_path), runner=runner
    )

    assert code == 1
    assert "Latitude must be between" in err


def test_set_without_connected_devices_is_an_error(tmp_path):
    store = make_store(tmp_path, [TOKYO])

    code, out, err = run_cli(["set", "Tokyo"], store=store, runner=FakeRunner([]))

    assert code == 1
    assert out == ""
    assert err == "No connected devices found.\n"


def test_set_reports_a_store_read_failure():
    class BrokenStore:
        def list(self):
            raise StoreError("Could not read saved locations.")

    code, out, err = run_cli(
        ["set", "Tokyo"], store=BrokenStore(), runner=FakeRunner([])
    )

    assert code == 1
    assert "Could not read saved locations." in err


# --- clear -------------------------------------------------------------


def test_clear_uses_the_default_device():
    runner = FakeRunner([raw_device("UDID-1")])

    code, out, err = run_cli(["clear"], runner=runner)

    assert code == 0
    assert err == ""
    assert out == "Cleared simulated location on UDID-1.\n"
    assert clear_calls(runner) == [[
        "xcrun", "devicectl", "device", "simulate", "location", "clear",
        "--device", "UDID-1",
    ]]


def test_clear_with_device_skips_the_device_lookup():
    runner = FakeRunner([])

    code, out, _ = run_cli(["clear", "--device", "CHOSEN"], runner=runner)

    assert code == 0
    assert runner.calls == [[
        "xcrun", "devicectl", "device", "simulate", "location", "clear",
        "--device", "CHOSEN",
    ]]


def test_clear_all_clears_every_connected_booted_device():
    runner = FakeRunner([raw_device("D1"), raw_device("D2")])

    code, out, _ = run_cli(["clear", "--all"], runner=runner)

    assert code == 0
    assert out.splitlines() == [
        "Cleared simulated location on D1.",
        "Cleared simulated location on D2.",
    ]


def test_clear_all_succeeds_when_some_devices_fail():
    runner = FakeRunner([raw_device("D1"), raw_device("D2")], fail_udids={"D2"})

    code, out, err = run_cli(["clear", "--all"], runner=runner)

    assert code == 0
    assert "D1" in out
    assert "error: D2" in err


def test_clear_without_connected_devices_is_an_error():
    code, out, err = run_cli(["clear"], runner=FakeRunner([]))

    assert code == 1
    assert err == "No connected devices found.\n"


# --- usage and version -------------------------------------------------


def test_version_prints_the_package_version():
    code, out, err = run_cli(["--version"])

    assert code == 0
    assert err == ""
    assert re.fullmatch(r"set-geo-loc \S+\n", out)


def test_unknown_command_is_invalid_usage():
    code, out, err = run_cli(["frobnicate"])

    assert code == 2
    assert "invalid choice" in err


def test_set_without_a_target_is_invalid_usage():
    code, out, err = run_cli(["set"])

    assert code == 2
    assert "required" in err


def test_no_command_is_invalid_usage():
    code, out, err = run_cli([])

    assert code == 2
    assert "a command is required" in err


# --- app.main dispatch -------------------------------------------------


class FakeWindow:
    """A window without an events attribute; app skips the close hook."""


class FakeWebview:
    def __init__(self):
        self.created = []
        self.started = []

    def create_window(self, *args, **kwargs):
        self.created.append((args, kwargs))
        return FakeWindow()

    def start(self, **kwargs):
        self.started.append(kwargs)


class FakeApi:
    def __init__(self):
        self.window = None

    def attach_window(self, window):
        self.window = window

    def detach_window(self):
        self.window = None


def patch_gui(monkeypatch):
    """Replace webview, Api and the logging setup; return the fake webview."""
    from set_geo_loc import app

    fake = FakeWebview()
    monkeypatch.setattr(app, "webview", fake)
    monkeypatch.setattr(app, "Api", FakeApi)
    monkeypatch.setattr(app.applog, "configure", lambda: None)
    return fake


def test_app_main_dispatches_arguments_to_the_cli(monkeypatch):
    from set_geo_loc import app

    seen = []
    monkeypatch.setattr(
        app.cli, "run", lambda argv: seen.append(list(argv)) or 7
    )

    assert app.main(["list"]) == 7
    assert seen == [["list"]]


def test_app_main_without_arguments_launches_the_gui(monkeypatch):
    from set_geo_loc import app

    fake = patch_gui(monkeypatch)
    monkeypatch.setattr(
        app.cli, "run", lambda argv: (_ for _ in ()).throw(
            AssertionError("the CLI must not run")
        )
    )

    assert app.main([]) is None
    assert len(fake.created) == 1
    assert len(fake.started) == 1


def test_app_main_ignores_the_launchservices_psn_argument(monkeypatch):
    from set_geo_loc import app

    fake = patch_gui(monkeypatch)

    assert app.main(["-psn_0_12345"]) is None
    assert len(fake.created) == 1
    assert len(fake.started) == 1
