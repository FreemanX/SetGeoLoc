"""Tests for the devicectl wrapper: parsing, command building, error paths."""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from set_geo_loc import devicectl


def make_device(
    identifier,
    name,
    udid,
    boot_state="booted",
    visibility=None,
    connection_state="connected",
    marketing_name="iPhone 17 Pro Max",
    product_type="iPhone18,2",
    reality="physical",
):
    """Build one raw device record in the shape devicectl writes."""
    return {
        "identifier": identifier,
        "properties": {
            "state": {
                "name": name,
                "bootState": boot_state,
                "visibilityClass": visibility,
            },
            "hardware": {
                "udid": udid,
                "platform": "iOS",
                "productType": product_type,
                "marketingName": marketing_name,
                "reality": reality,
            },
            "software": {"osVersionNumber": {"stringValue": "27.2.1"}},
            "connection": {"state": connection_state, "pairingState": "paired"},
        },
    }


PHYSICAL = make_device(
    identifier="9DBA2BE1-9689-5597-A686-9B3F0634588F",
    name="Test iPhone",
    udid="00008110-0123456789ABCDEF",
)
SIMULATOR = make_device(
    identifier="1C9B254F-C8F9-452F-9054-BD42984B17F3",
    name="iPhone 17 Pro Max",
    udid="1C9B254F-C8F9-452F-9054-BD42984B17F3",
    boot_state="shutdown",
    visibility="simulators",
    connection_state="disconnected",
    marketing_name="iPhone 17 Pro Max",
    product_type="iPhone18,2",
    reality="simulated",
)


class FakeRunner:
    """Records argv and imitates devicectl: JSON goes to the --json-output path."""

    def __init__(self, payload=None, returncode=0, stderr="", error=None,
                 details_payload=None, details_returncode=0,
                 details_stderr=""):
        self.calls = []
        self.payload = payload
        self.returncode = returncode
        self.stderr = stderr
        self.error = error
        self.details_payload = details_payload
        self.details_returncode = details_returncode
        self.details_stderr = details_stderr

    def __call__(self, argv):
        self.calls.append(list(argv))
        if self.error is not None:
            raise self.error
        is_details = "details" in argv
        payload = self.details_payload if is_details else self.payload
        if payload is not None and "--json-output" in argv:
            out_path = Path(argv[argv.index("--json-output") + 1])
            out_path.write_text(json.dumps(payload), encoding="utf-8")
        if is_details:
            return subprocess.CompletedProcess(
                argv, self.details_returncode, "", self.details_stderr
            )
        return subprocess.CompletedProcess(argv, self.returncode, "", self.stderr)


def devices_payload(*devices):
    return {"info": {"outcome": "success"}, "result": {"devices": list(devices)}}


def details_payload(connection_state):
    return {
        "result": {
            "properties": {
                "connection": {
                    "state": connection_state,
                    "pairingState": "paired",
                },
                "state": {"name": "Test iPhone", "bootState": "booted"},
            }
        }
    }


def test_list_devices_normalizes_a_physical_device():
    runner = FakeRunner(payload=devices_payload(PHYSICAL))

    devices = devicectl.list_devices(runner=runner)

    assert devices == [
        {
            "udid": "00008110-0123456789ABCDEF",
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


def test_list_devices_marks_simulators():
    runner = FakeRunner(payload=devices_payload(SIMULATOR))

    devices = devicectl.list_devices(runner=runner)

    assert devices[0]["simulator"] is True
    assert devices[0]["connection_state"] == "disconnected"


def test_list_devices_probes_live_state_for_a_booted_physical_device():
    listed_disconnected = make_device(
        identifier="9DBA2BE1-9689-5597-A686-9B3F0634588F",
        name="Test iPhone",
        udid="00008110-0123456789ABCDEF",
        connection_state="disconnected",
    )
    runner = FakeRunner(
        payload=devices_payload(listed_disconnected),
        details_payload=details_payload("connected"),
    )

    devices = devicectl.list_devices(runner=runner)

    assert devices[0]["connection_state"] == "connected"
    probe = runner.calls[1]
    assert probe[:7] == [
        "xcrun", "devicectl", "device", "info", "details",
        "--device", "00008110-0123456789ABCDEF",
    ]


def test_list_devices_live_probe_overrides_a_stale_connected_state():
    runner = FakeRunner(
        payload=devices_payload(PHYSICAL),
        details_payload=details_payload("disconnected"),
    )

    devices = devicectl.list_devices(runner=runner)

    assert devices[0]["connection_state"] == "disconnected"


def test_list_devices_keeps_listed_state_when_live_probe_fails():
    listed_disconnected = make_device(
        identifier="ID-1",
        name="Test iPhone",
        udid="00008110-0123456789ABCDEF",
        connection_state="disconnected",
    )
    runner = FakeRunner(
        payload=devices_payload(listed_disconnected),
        details_returncode=1,
        details_stderr="ERROR: device not found",
    )

    devices = devicectl.list_devices(runner=runner)

    assert devices[0]["connection_state"] == "disconnected"


def test_list_devices_skips_live_probe_for_a_booted_simulator():
    booted_sim = make_device(
        identifier="1C9B254F-C8F9-452F-9054-BD42984B17F3",
        name="iPhone 17 Pro Max",
        udid="1C9B254F-C8F9-452F-9054-BD42984B17F3",
        boot_state="booted",
        visibility="simulators",
        connection_state="disconnected",
        reality="simulated",
    )
    runner = FakeRunner(
        payload=devices_payload(booted_sim),
        details_payload=details_payload("connected"),
    )

    devices = devicectl.list_devices(runner=runner)

    assert devices[0]["connection_state"] == "disconnected"
    assert len(runner.calls) == 1


def test_list_devices_flags_simulator_by_visibility_class_alone():
    # Older devicectl output may lack hardware.reality; the brief names
    # visibilityClass as the simulator marker.
    legacy = make_device(
        identifier="ID", name="Sim", udid="SIM-UDID",
        visibility="simulators", reality="physical",
    )
    runner = FakeRunner(payload=devices_payload(legacy))

    devices = devicectl.list_devices(runner=runner)

    assert devices[0]["simulator"] is True


def test_list_devices_returns_empty_list_when_no_devices():
    runner = FakeRunner(payload=devices_payload())

    assert devicectl.list_devices(runner=runner) == []


def test_list_devices_reads_json_from_the_output_file():
    runner = FakeRunner(payload=devices_payload(PHYSICAL))

    devicectl.list_devices(runner=runner)

    argv = runner.calls[0]
    assert argv[:5] == ["xcrun", "devicectl", "list", "devices", "--json-output"]
    assert argv[5].endswith(".json")


def test_list_devices_failure_surfaces_stderr():
    runner = FakeRunner(returncode=1, stderr="ERROR: no devices connected\n")

    with pytest.raises(devicectl.DeviceCtlError, match="no devices connected"):
        devicectl.list_devices(runner=runner)


def test_list_devices_surfaces_runner_crash():
    runner = FakeRunner(error=OSError("xcrun not found"))

    with pytest.raises(devicectl.DeviceCtlError, match="could not run devicectl"):
        devicectl.list_devices(runner=runner)


def test_list_devices_rejects_corrupt_json(tmp_path):
    def bad_runner(argv):
        out_path = Path(argv[argv.index("--json-output") + 1])
        out_path.write_text("{not json", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")

    with pytest.raises(devicectl.DeviceCtlError, match="could not read devicectl output"):
        devicectl.list_devices(runner=bad_runner)


def test_set_location_builds_the_coordinate_command():
    runner = FakeRunner()

    devicectl.set_location("00008110-0123456789ABCDEF", 35.6762, 139.6503, runner=runner)

    assert runner.calls == [
        [
            "xcrun", "devicectl", "device", "simulate", "location", "coordinate",
            "--device", "00008110-0123456789ABCDEF",
            "--latitude=35.676200",
            "--longitude=139.650300",
        ]
    ]


def test_set_location_failure_surfaces_stderr():
    runner = FakeRunner(returncode=1, stderr="ERROR: device not connected")

    with pytest.raises(devicectl.DeviceCtlError, match="device not connected"):
        devicectl.set_location("UDID", 1.0, 2.0, runner=runner)


def test_clear_location_builds_the_clear_command():
    runner = FakeRunner()

    devicectl.clear_location("00008110-0123456789ABCDEF", runner=runner)

    assert runner.calls == [
        [
            "xcrun", "devicectl", "device", "simulate", "location", "clear",
            "--device", "00008110-0123456789ABCDEF",
        ]
    ]


def test_clear_location_failure_surfaces_stderr():
    runner = FakeRunner(returncode=1, stderr="ERROR: no simulated location")

    with pytest.raises(devicectl.DeviceCtlError, match="no simulated location"):
        devicectl.clear_location("UDID", runner=runner)


def test_none_runner_falls_back_to_the_default_runner(monkeypatch):
    recorded = []

    def fake_default(argv):
        recorded.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(devicectl, "_run", fake_default)

    devicectl.clear_location("UDID", runner=None)

    assert recorded == [
        [
            "xcrun", "devicectl", "device", "simulate", "location", "clear",
            "--device", "UDID",
        ]
    ]


# --- cancellation: the default runner tracks its subprocess -----------


def wait_for_active_run(timeout=5.0):
    """Block until the default runner has registered an active process."""
    deadline = time.monotonic() + timeout
    while getattr(devicectl, "_ACTIVE_RUN", None) is None:
        if time.monotonic() > deadline:
            raise AssertionError("no active devicectl process was tracked")
        time.sleep(0.01)


def test_cancel_active_terminates_the_in_flight_process():
    # A sleeping python stands in for a slow devicectl call: cancel_active
    # must end it right away, and the runner reports the cancel.
    finished = threading.Event()
    errors = []

    def run():
        try:
            devicectl._run([sys.executable, "-c", "import time; time.sleep(30)"])
        except devicectl.DeviceCtlError as exc:
            errors.append(str(exc))
        except BaseException as exc:  # unexpected path: the test must see it
            errors.append(repr(exc))
        finally:
            finished.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    wait_for_active_run()

    assert devicectl.cancel_active() is True
    assert finished.wait(5.0), "the cancelled run did not finish"
    assert errors == ["devicectl cancelled"]


def test_cancel_active_without_a_process_is_a_no_op():
    assert devicectl._ACTIVE_RUN is None
    assert devicectl.cancel_active() is False


def test_run_terminates_the_process_on_timeout(monkeypatch):
    # The 30-second contract stays: wait with the timeout, then kill the
    # child instead of leaving it running, and surface the timeout.
    monkeypatch.setattr(devicectl, "COMMAND_TIMEOUT_SECONDS", 0.3)
    finished = threading.Event()
    errors = []
    captured = {}

    def run():
        try:
            devicectl._run_checked(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                devicectl._run,
            )
        except devicectl.DeviceCtlError as exc:
            errors.append(str(exc))
        finally:
            finished.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    wait_for_active_run()
    captured["proc"] = devicectl._ACTIVE_RUN.proc

    assert finished.wait(10.0), "the timed-out run did not finish"
    assert errors and "timed out" in errors[0]
    assert captured["proc"].poll() is not None  # killed, not left running
    assert devicectl._ACTIVE_RUN is None


# --- friendly_error: plain-English hints for common failures ----------


def test_friendly_error_adds_a_hint_for_developer_mode():
    message = devicectl.friendly_error(
        "ERROR: Developer Mode is disabled on this device"
    )
    assert message.startswith("ERROR: Developer Mode is disabled")
    assert "Settings" in message


def test_friendly_error_adds_a_hint_for_a_locked_device():
    details = (
        "ERROR: the device is locked",
        "ERROR: enter the passcode to unlock",
        "XPC connection to remoteService was unavailable",
        "A connection to a remote process could not be established",
    )
    for detail in details:
        message = devicectl.friendly_error(detail)
        assert message.startswith(detail)
        assert "unlock" in message.lower()


def test_friendly_error_adds_a_hint_for_pairing_problems():
    message = devicectl.friendly_error("ERROR: device is unpaired")
    assert message.startswith("ERROR: device is unpaired")
    assert "Trust" in message


def test_friendly_error_adds_a_hint_for_missing_xcode():
    message = devicectl.friendly_error(
        "xcode-select: error: unable to find utility devicectl"
    )
    assert "unable to find utility" in message
    assert "xcode-select --install" in message


def test_friendly_error_returns_unmatched_detail_unchanged():
    assert devicectl.friendly_error("ERROR: something else") == "ERROR: something else"
    assert devicectl.friendly_error("") == ""
    assert devicectl.friendly_error(None) == ""


def test_run_checked_failures_carry_a_friendly_hint():
    runner = FakeRunner(returncode=1, stderr="ERROR: Developer Mode is disabled")

    with pytest.raises(devicectl.DeviceCtlError) as excinfo:
        devicectl.list_devices(runner=runner)

    message = str(excinfo.value)
    assert "Developer Mode is disabled" in message
    assert "Settings" in message


# --- check_available: can xcrun reach devicectl at all? ---------------


def test_check_available_is_true_when_xcrun_finds_devicectl():
    runner = FakeRunner()

    available, message = devicectl.check_available(runner=runner)

    assert available is True
    assert message is None
    assert runner.calls == [["xcrun", "--find", "devicectl"]]


def test_check_available_reports_a_missing_tool_with_a_hint():
    runner = FakeRunner(
        returncode=1,
        stderr="xcode-select: error: unable to find utility devicectl",
    )

    available, message = devicectl.check_available(runner=runner)

    assert available is False
    assert "unable to find utility" in message
    assert "xcode-select --install" in message


def test_check_available_reports_a_runner_crash():
    def broken(argv):
        raise OSError("xcrun not found")

    available, message = devicectl.check_available(runner=broken)

    assert available is False
    assert "could not run devicectl" in message


def test_list_devices_handles_null_subobjects():
    raw = {
        "identifier": "ID-1",
        "properties": {
            "state": None,
            "hardware": {"udid": "UDID-1", "marketingName": None},
            "software": {"osVersionNumber": None},
            "connection": None,
        },
    }
    runner = FakeRunner(payload=devices_payload(raw))

    devices = devicectl.list_devices(runner=runner)

    assert devices == [
        {
            "udid": "UDID-1",
            "name": "",
            "model": "",
            "product_type": "",
            "platform": "",
            "os_version": "",
            "connection_state": "",
            "boot_state": "",
            "simulator": False,
        }
    ]
