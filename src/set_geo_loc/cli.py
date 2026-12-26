"""Command line interface for set-geo-loc.

The same operations the window offers, for scripts and terminals: list the
devices devicectl knows about, list the saved locations, apply a saved
location or raw coordinates, and clear the simulated location.

Everything the command touches is injectable (the store, the devicectl
runner, the output streams), so tests drive the whole interface offline
without a device or a database file.
"""

import argparse
import functools
import importlib.metadata
import json
import math
import re
import sys

from . import devicectl
from .store import (
    MAX_PAGE_SIZE,
    LocationStore,
    StoreError,
    validate_coordinates,
)

PROG = "set-geo-loc"

# U+2605 BLACK STAR marks a favorite, the same glyph the window shows.
# Written as an escape so this source file stays ASCII.
FAVORITE_MARKER = "\u2605"

_NO_DEVICES = "No connected devices found."
_UNKNOWN_TARGET = (
    "Unknown location {target!r}. Use a saved name or id, or \"lat,lon\"."
)

# argparse reads any -<number> token as an option unless it looks like a
# negative number. The pattern is widened to "lat,lon" so a negative
# coordinate target such as "-33.8688,151.2093" stays a positional.
_NEGATIVE_TARGET = re.compile(r"^-\d*\.?\d+(?:,\s*-?\d*\.?\d+)?$")


class _ArgumentParser(argparse.ArgumentParser):
    """An ArgumentParser that reports through the injected streams.

    argparse writes usage and errors straight to sys.stderr, which would
    bypass the caller's err stream; routing here keeps run() testable.
    """

    def __init__(self, *args, out=None, err=None, **kwargs):
        self._out = out if out is not None else sys.stdout
        self._err = err if err is not None else sys.stderr
        super().__init__(*args, **kwargs)
        self._negative_number_matcher = _NEGATIVE_TARGET

    def _print_message(self, message, file=None):
        if not message:
            return
        stream = self._out if file is sys.stdout else self._err
        stream.write(message)


def _package_version():
    """The installed distribution version, or "unknown" when not installed."""
    try:
        return importlib.metadata.version("set-geo-loc")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _build_parser(out, err):
    """Build the argument parser; its errors and help go to out and err."""
    parser = _ArgumentParser(
        prog=PROG,
        description="Set and clear the simulated GPS location of a connected iPhone.",
        out=out,
        err=err,
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="print the version and exit",
    )
    # Subparsers inherit the stream-routing parser class.
    subparsers = parser.add_subparsers(
        dest="command",
        metavar="command",
        parser_class=functools.partial(_ArgumentParser, out=out, err=err),
    )

    devices = subparsers.add_parser(
        "devices", help="list the devices devicectl knows about"
    )
    devices.add_argument(
        "--json", action="store_true", help="print the devices as JSON"
    )

    listing = subparsers.add_parser("list", help="list saved locations")
    listing.add_argument(
        "--filter", default="", metavar="TEXT",
        help="only locations matching TEXT in the name, timezone or tags",
    )
    listing.add_argument(
        "--tag", default="", metavar="TAG", help="only locations with this tag"
    )
    listing.add_argument(
        "--favorites", action="store_true", help="only starred locations"
    )
    listing.add_argument(
        "--json", action="store_true", help="print the records as JSON"
    )

    setter = subparsers.add_parser(
        "set", help="apply a saved location or raw coordinates"
    )
    setter.add_argument(
        "target", help="a saved location name or id, or \"lat,lon\""
    )
    setter.add_argument(
        "--device", metavar="UDID", help="apply to this device only"
    )
    setter.add_argument(
        "--all", action="store_true",
        help="apply to every connected booted device",
    )

    clear = subparsers.add_parser(
        "clear", help="clear the simulated location"
    )
    clear.add_argument(
        "--device", metavar="UDID", help="clear this device only"
    )
    clear.add_argument(
        "--all", action="store_true",
        help="clear every connected booted device",
    )

    return parser


def run(argv=None, store=None, runner=None, out=None, err=None):
    """Run the command line interface and return its exit code.

    argv defaults to sys.argv[1:], store to a LocationStore, runner to the
    real devicectl subprocess, and out/err to sys.stdout/sys.stderr.
    Returns 0 on success, 1 on an operational error, 2 on invalid usage.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr

    parser = _build_parser(out, err)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    if args.version:
        print(f"{PROG} {_package_version()}", file=out)
        return 0
    if args.command is None:
        parser.print_usage(err)
        print(f"{PROG}: error: a command is required", file=err)
        return 2

    if store is None:
        store = LocationStore()
    try:
        return _dispatch(args, store, runner, out, err)
    except (StoreError, devicectl.DeviceCtlError) as exc:
        print(f"error: {exc}", file=err)
        return 1


def _dispatch(args, store, runner, out, err):
    """Run the parsed subcommand and return its exit code."""
    if args.command == "devices":
        return _cmd_devices(args, runner, out)
    if args.command == "list":
        return _cmd_list(args, store, out)
    if args.command == "set":
        return _cmd_set(args, store, runner, out, err)
    if args.command == "clear":
        return _cmd_clear(args, runner, out, err)
    # argparse only ever sets the names above.
    raise AssertionError(f"unhandled command {args.command!r}")


# --- devices -----------------------------------------------------------


def _cmd_devices(args, runner, out):
    devices = devicectl.list_devices(runner=runner)
    if args.json:
        print(json.dumps(devices, indent=2, ensure_ascii=False), file=out)
        return 0
    if not devices:
        print("No devices found.", file=out)
        return 0
    for device in devices:
        print(_format_device(device), file=out)
    return 0


def _format_device(device):
    """One human-readable line: name, model, udid, and its states."""
    name = device.get("name") or "Unknown device"
    model = device.get("model") or "unknown model"
    udid = device.get("udid") or "unknown"
    connection = device.get("connection_state") or "unknown"
    boot = device.get("boot_state") or "unknown"
    line = f"{name} ({model}) [{udid}] {connection}, {boot}"
    if device.get("simulator"):
        line += ", simulator"
    return line


# --- list --------------------------------------------------------------


def _cmd_list(args, store, out):
    items = _query_all(store, args.filter, args.tag, args.favorites)
    if args.json:
        print(json.dumps(items, indent=2, ensure_ascii=False), file=out)
        return 0
    if not items:
        filtered = bool(args.filter or args.tag or args.favorites)
        print(
            "No matching locations." if filtered else "No saved locations.",
            file=out,
        )
        return 0
    for record in items:
        print(_format_location(record), file=out)
    return 0


def _query_all(store, filter_text, tag, favorites_only):
    """Every matching record, paging until the last page is read."""
    items = []
    page = 1
    while True:
        result = store.query(
            filter_text=filter_text,
            tag=tag,
            favorites_only=favorites_only,
            page=page,
            page_size=MAX_PAGE_SIZE,
        )
        items.extend(result["items"])
        if page >= result["total_pages"]:
            return items
        page += 1


def _format_location(record):
    """One concise line: star, name, coordinates, timezone and tags."""
    marker = f"{FAVORITE_MARKER} " if record.get("favorite") else ""
    timezone = record.get("timezone") or "unknown"
    line = (
        f"{marker}{record['name']} "
        f"({record['latitude']:.4f}, {record['longitude']:.4f}) [{timezone}]"
    )
    tags = record.get("tags") or []
    if tags:
        line += f" [{', '.join(tags)}]"
    return line


# --- device targeting --------------------------------------------------


def _device_rank(device):
    """Sort priority: connected+booted, then one of the two, then the rest."""
    connected = device.get("connection_state") == "connected"
    booted = device.get("boot_state") == "booted"
    if connected and booted:
        return 0
    if connected or booted:
        return 1
    return 2


def _target_udids(device_arg, all_devices, runner):
    """The udids a set or clear command applies to.

    An explicit --device wins. Otherwise devicectl is asked for the
    devices, sorted connected+booted first (the window's order); --all
    takes every connected booted device, and the default takes the first
    one. When nothing reports connected, booted devices are used instead.
    """
    if device_arg:
        return [device_arg]
    devices = sorted(
        devicectl.list_devices(runner=runner), key=_device_rank
    )
    connected_booted = [
        device for device in devices
        if device.get("connection_state") == "connected"
        and device.get("boot_state") == "booted"
    ]
    candidates = connected_booted or [
        device for device in devices if device.get("boot_state") == "booted"
    ]
    if all_devices:
        return [d["udid"] for d in candidates if d.get("udid")]
    first = candidates[0] if candidates else None
    udid = first.get("udid") if first else ""
    return [udid] if udid else []


# --- set ---------------------------------------------------------------


def _cmd_set(args, store, runner, out, err):
    point = _resolve_target(store, args.target)
    if point is None:
        print(f"error: {_UNKNOWN_TARGET.format(target=args.target)}", file=err)
        return 1
    udids = _target_udids(args.device, args.all, runner)
    if not udids:
        print(_NO_DEVICES, file=err)
        return 1

    applied = []
    for udid in udids:
        try:
            devicectl.set_location(
                udid, point["latitude"], point["longitude"], runner=runner
            )
        except devicectl.DeviceCtlError as exc:
            print(f"error: {udid}: {exc}", file=err)
            continue
        applied.append(udid)
        print(_format_applied(point, udid), file=out)

    if applied:
        _record_history(store, point)
    return 0 if applied else 1


def _resolve_target(store, target):
    """Resolve target to {"name", "latitude", "longitude"}, or None.

    A "lat,lon" target becomes raw coordinates (an empty name); anything
    else is looked up by exact id, then by case-insensitive exact name.
    """
    coordinates = _parse_coordinates(target)
    if coordinates is not None:
        latitude, longitude = coordinates
        validate_coordinates(latitude, longitude)
        return {"name": "", "latitude": latitude, "longitude": longitude}
    record = _find_saved(store, target)
    if record is None:
        return None
    return {
        "name": record["name"],
        "latitude": record["latitude"],
        "longitude": record["longitude"],
    }


def _parse_coordinates(target):
    """Two finite floats separated by a comma, or None."""
    parts = target.split(",")
    if len(parts) != 2:
        return None
    try:
        latitude = float(parts[0].strip())
        longitude = float(parts[1].strip())
    except ValueError:
        return None
    if not math.isfinite(latitude) or not math.isfinite(longitude):
        return None
    return latitude, longitude


def _find_saved(store, target):
    """A saved record by exact id, or case-insensitive exact name."""
    records = store.list()
    for record in records:
        if record["id"] == target:
            return record
    wanted = target.strip().lower()
    for record in records:
        if record["name"].strip().lower() == wanted:
            return record
    return None


def _record_history(store, point):
    """Remember the applied point; a history failure never fails the command."""
    try:
        store.record_history(
            point["name"], point["latitude"], point["longitude"]
        )
    except Exception:  # history is best-effort, the device is already set
        pass


def _format_applied(point, udid):
    """The confirmation line for one device."""
    prefix = f"{point['name']} " if point["name"] else ""
    return (
        f"Set {prefix}({point['latitude']:.6f}, {point['longitude']:.6f})"
        f" on {udid}."
    )


# --- clear -------------------------------------------------------------


def _cmd_clear(args, runner, out, err):
    udids = _target_udids(args.device, args.all, runner)
    if not udids:
        print(_NO_DEVICES, file=err)
        return 1

    cleared = []
    for udid in udids:
        try:
            devicectl.clear_location(udid, runner=runner)
        except devicectl.DeviceCtlError as exc:
            print(f"error: {udid}: {exc}", file=err)
            continue
        cleared.append(udid)
        print(f"Cleared simulated location on {udid}.", file=out)
    return 0 if cleared else 1
