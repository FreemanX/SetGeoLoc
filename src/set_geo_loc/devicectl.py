"""Wrapper around the ``xcrun devicectl`` command line.

The command runner is injectable so tests can fake subprocess execution and
a future route-playback feature can reuse these commands unchanged.
"""

import json
import subprocess
import tempfile
import threading
import time
from pathlib import Path

COMMAND_TIMEOUT_SECONDS = 30
CANCEL_GRACE_SECONDS = 2.0
LIVE_PROBE_TIMEOUT_SECONDS = 5


class DeviceCtlError(RuntimeError):
    """A devicectl command failed or produced unreadable output."""


class _ActiveRun:
    """One in-flight default-runner subprocess, with its cancel flag."""

    __slots__ = ("proc", "cancelled")

    def __init__(self, proc):
        self.proc = proc
        self.cancelled = False


# The default runner tracks its process here so cancel_active() can end it.
# One slot is enough: the app serialises devicectl work through the UI busy
# flag and the movement simulation's stop flag.
_ACTIVE_LOCK = threading.Lock()
_ACTIVE_RUN = None


def _run(argv):
    """Default runner: execute argv and capture its output.

    The process is tracked as active so cancel_active() can terminate it;
    a cancelled run raises DeviceCtlError("devicectl cancelled").
    """
    global _ACTIVE_RUN
    argv = list(argv)
    run = _ActiveRun(subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    ))
    with _ACTIVE_LOCK:
        _ACTIVE_RUN = run
    try:
        stdout, stderr = run.proc.communicate(timeout=COMMAND_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        _terminate(run.proc)
        run.proc.communicate()  # drain the pipes now that the child is dead
        raise
    finally:
        with _ACTIVE_LOCK:
            if _ACTIVE_RUN is run:
                _ACTIVE_RUN = None
    if run.cancelled:
        raise DeviceCtlError("devicectl cancelled")
    return subprocess.CompletedProcess(argv, run.proc.returncode, stdout, stderr)


def _terminate(proc):
    """Terminate proc, escalating to kill when the signal is ignored.

    Polls instead of waiting: the runner's communicate() may be reaping the
    same child from another thread, and wait() there would race.
    """
    proc.terminate()
    deadline = time.monotonic() + CANCEL_GRACE_SECONDS
    while proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    if proc.poll() is None:
        proc.kill()


def cancel_active():
    """Terminate the in-flight devicectl subprocess, if any.

    Returns True when a process was signalled. The cancelled runner raises
    DeviceCtlError("devicectl cancelled") so callers can tell a cancel from
    a real failure.
    """
    with _ACTIVE_LOCK:
        run = _ACTIVE_RUN
        if run is None:
            return False
        run.cancelled = True
    _terminate(run.proc)
    return True


def _resolve(runner):
    """Allow callers to pass runner=None to mean the real subprocess."""
    return runner if runner is not None else _run


# Plain-English hints for devicectl failures people actually hit. Markers
# are matched against the lowercased error detail.
_ERROR_HINTS = (
    (("developer mode",),
     "Enable Developer Mode on the device: Settings > Privacy & Security > "
     "Developer Mode, then reconnect it and try again."),
    (("locked", "passcode", "remoteservice", "remote process"),
     "The device looks locked or asleep: unlock it, keep it awake, and keep "
     "it connected during the run."),
    (("trust", "unpaired", "pairing"),
     "The device may not trust this computer: unlock it, tap Trust on the "
     "pairing prompt, and reconnect the cable."),
    (("unable to find utility", "xcode-select", "no developer tools"),
     "Xcode or the Command Line Tools are missing: install Xcode, or run "
     "'xcode-select --install', then try again."),
)


def friendly_error(detail):
    """Append plain-English guidance to a devicectl error detail.

    Returns the detail unchanged when no known failure matches, or an empty
    string for an empty detail.
    """
    text = str(detail or "").strip()
    if not text:
        return ""
    lowered = text.lower()
    hints = [
        hint for markers, hint in _ERROR_HINTS
        if any(marker in lowered for marker in markers)
    ]
    if not hints:
        return text
    return text + "\n" + "\n".join(hints)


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
        raise DeviceCtlError(
            friendly_error(detail) or f"devicectl exited with code {proc.returncode}"
        )
    return proc


def check_available(runner=_run):
    """Check that xcrun can reach devicectl on this machine.

    Returns (True, None) when the tool is usable, otherwise
    (False, message) with a plain-English hint for the failure.
    """
    try:
        proc = _resolve(runner)(["xcrun", "--find", "devicectl"])
    except subprocess.TimeoutExpired:
        return False, f"devicectl timed out after {COMMAND_TIMEOUT_SECONDS} seconds"
    except OSError as exc:
        return False, friendly_error(f"could not run devicectl: {exc}")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        return False, friendly_error(
            detail or f"xcrun --find devicectl exited with code {proc.returncode}"
        )
    return True, None


def _run_json(argv, runner):
    """Run a devicectl command that writes JSON to --json-output."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        out_path = Path(tmp_dir) / "output.json"
        full_argv = list(argv) + ["--json-output", str(out_path)]
        _run_checked(full_argv, _resolve(runner))
        try:
            return json.loads(out_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DeviceCtlError(f"could not read devicectl output: {exc}") from exc


def _live_connection_state(udid, runner):
    """Return a device's live connection state, or None when unreadable.

    list devices reports a cached tunnel state: a paired, attached device
    shows "disconnected" until a CoreDevice tunnel is open. device info
    details opens a tunnel and reports the real state.
    """
    argv = [
        "xcrun", "devicectl", "device", "info", "details",
        "--device", udid,
        "--timeout", str(LIVE_PROBE_TIMEOUT_SECONDS),
    ]
    try:
        payload = _run_json(argv, runner)
    except DeviceCtlError:
        return None
    if not isinstance(payload, dict):
        return None
    result = payload.get("result")
    if not isinstance(result, dict):
        return None
    properties = result.get("properties")
    if not isinstance(properties, dict):
        return None
    connection = properties.get("connection")
    if not isinstance(connection, dict):
        return None
    return connection.get("state") or None


def list_devices(runner=_run):
    """Return the devices devicectl knows about, as plain dicts.

    Each dict has: udid, name, model, product_type, platform, os_version,
    connection_state, boot_state, simulator.
    """
    payload = _run_json(["xcrun", "devicectl", "list", "devices"], runner)
    raw_devices = (payload.get("result") or {}).get("devices") or []
    devices = [_device_entry(raw) for raw in raw_devices]
    for device in devices:
        if (device["simulator"] or device["boot_state"] != "booted"
                or not device["udid"]):
            continue
        state = _live_connection_state(device["udid"], runner)
        if state:
            device["connection_state"] = state
    return devices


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
