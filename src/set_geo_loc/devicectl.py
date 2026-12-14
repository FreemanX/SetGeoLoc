"""Wrapper around the ``xcrun devicectl`` command line.

The command runner is injectable so tests can fake subprocess execution and
a future route-playback feature can reuse these commands unchanged.
"""

import json
import subprocess
import tempfile
from pathlib import Path

COMMAND_TIMEOUT_SECONDS = 30


class DeviceCtlError(RuntimeError):
    """A devicectl command failed or produced unreadable output."""


def _run(argv):
    """Default runner: execute argv and capture its output."""
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_SECONDS
    )


def _resolve(runner):
    """Allow callers to pass runner=None to mean the real subprocess."""
    return runner if runner is not None else _run


def _run_checked(argv, runner):
    """Run one devicectl command; raise DeviceCtlError on any failure."""
    try:
        proc = runner(list(argv))
    except subprocess.TimeoutExpired as exc:
        raise DeviceCtlError(
            f"devicectl timed out after {COMMAND_TIMEOUT_SECONDS} seconds"
        ) from exc
    except OSError as exc:
        raise DeviceCtlError(f"could not run devicectl: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise DeviceCtlError(detail or f"devicectl exited with code {proc.returncode}")
    return proc


def list_devices(runner=_run):
    """Return the devices devicectl knows about, as plain dicts.

    Each dict has: udid, name, model, product_type, platform, os_version,
    connection_state, boot_state, simulator.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        out_path = Path(tmp_dir) / "devices.json"
        argv = [
            "xcrun", "devicectl", "list", "devices",
            "--json-output", str(out_path),
        ]
        _run_checked(argv, _resolve(runner))
        try:
            payload = json.loads(out_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DeviceCtlError(f"could not read devicectl output: {exc}") from exc
    raw_devices = (payload.get("result") or {}).get("devices") or []
    return [_device_entry(raw) for raw in raw_devices]


def _device_entry(raw):
    props = raw.get("properties") or {}
    state = props.get("state") or {}
    hardware = props.get("hardware") or {}
    software = props.get("software") or {}
    connection = props.get("connection") or {}
    # devicectl marks simulators either way depending on version.
    simulator = (
        hardware.get("reality") == "simulated"
        or state.get("visibilityClass") == "simulators"
    )
    return {
        "udid": hardware.get("udid") or raw.get("identifier", ""),
        "name": state.get("name") or "",
        "model": hardware.get("marketingName") or "",
        "product_type": hardware.get("productType") or "",
        "platform": hardware.get("platform") or "",
        "os_version": (software.get("osVersionNumber") or {}).get("stringValue") or "",
        "connection_state": connection.get("state") or "",
        "boot_state": state.get("bootState") or "",
        "simulator": simulator,
    }


def set_location(udid, latitude, longitude, runner=_run):
    """Simulate the GPS location of the device with the given UDID."""
    argv = [
        "xcrun", "devicectl", "device", "simulate", "location", "coordinate",
        "--device", udid,
        f"--latitude={latitude:.6f}",
        f"--longitude={longitude:.6f}",
    ]
    _run_checked(argv, _resolve(runner))


def clear_location(udid, runner=_run):
    """Remove the simulated GPS location of the device with the given UDID."""
    argv = [
        "xcrun", "devicectl", "device", "simulate", "location", "clear",
        "--device", udid,
    ]
    _run_checked(argv, _resolve(runner))
