"""Tests for the devicectl wrapper: parsing, command building, error paths."""

import json
import subprocess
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

    def __init__(self, payload=None, returncode=0, stderr="", error=None):
        self.calls = []
        self.payload = payload
        self.returncode = returncode
        self.stderr = stderr
        self.error = error

    def __call__(self, argv):
        self.calls.append(list(argv))
        if self.error is not None:
            raise self.error
        if self.payload is not None and "--json-output" in argv:
            out_path = Path(argv[argv.index("--json-output") + 1])
            out_path.write_text(json.dumps(self.payload), encoding="utf-8")
        return subprocess.CompletedProcess(argv, self.returncode, "", self.stderr)


def devices_payload(*devices):
    return {"info": {"outcome": "success"}, "result": {"devices": list(devices)}}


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
