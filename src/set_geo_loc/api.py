"""pywebview js_api bridge: composes devicectl, the store and timezone lookup.

Every method returns ``{"ok": True, "data": ...}`` or ``{"ok": False,
"error": ...}`` so the frontend has a single result shape. The command
runner, store path, timezone lookup and clock are injectable for tests.
"""

import json
import logging
import math
import threading
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from pathlib import Path

from . import applog, devicectl, routing, timezones
from .movement import (
    SPEED_MAX_KMH,
    SPEED_MIN_KMH,
    STEP_MAX_SECONDS,
    STEP_MIN_SECONDS,
    MovementSimulation,
)
from .store import LocationStore, StoreError, validate_coordinates


def _ok(data=None):
    return {"ok": True, "data": data}


_LOGGER = logging.getLogger(__name__)


def _fail(error):
    _LOGGER.error(str(error))
    return {"ok": False, "error": str(error)}


def _to_float(value, label):
    """Convert a value from the JS bridge to a finite float or raise."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise StoreError(f"{label} must be a number.")
    if not math.isfinite(number):
        raise StoreError(f"{label} must be a finite number.")
    return number


def _to_ranged_float(value, label, low, high):
    """Convert a bridge value to a float within [low, high] or raise."""
    number = _to_float(value, label)
    if not low <= number <= high:
        raise StoreError(f"{label} must be between {low} and {high}.")
    return number


def _gpx_coordinates(points):
    """Normalize bridge GPX points to validated (lat, lon) float tuples.

    Raises StoreError on malformed, non-finite or out-of-range input,
    or when fewer than two points are given (a route needs length).
    """
    if not isinstance(points, (list, tuple)):
        raise StoreError("GPX points must be a list of pairs.")
    coordinates = []
    for point in points:
        if isinstance(point, str):
            raise StoreError("GPX points must be pairs, not strings.")
        latitude = _to_float(point[0], "Latitude")
        longitude = _to_float(point[1], "Longitude")
        validate_coordinates(latitude, longitude)
        coordinates.append((latitude, longitude))
    if len(coordinates) < 2:
        raise StoreError("A GPX route needs at least two points.")
    return coordinates


def _waypoint_coordinates(points):
    """Normalize bridge waypoints to validated (lat, lon) float tuples.

    Raises StoreError on malformed, non-finite or out-of-range input. A
    single waypoint is allowed: it is a route of one.
    """
    if not isinstance(points, (list, tuple)):
        raise StoreError("Waypoints must be a list of pairs.")
    coordinates = []
    for point in points:
        if isinstance(point, str):
            raise StoreError("Waypoints must be pairs, not strings.")
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise StoreError("Waypoint must be a [latitude, longitude] pair.")
        latitude = _to_float(point[0], "Waypoint latitude")
        longitude = _to_float(point[1], "Waypoint longitude")
        validate_coordinates(latitude, longitude)
        coordinates.append((latitude, longitude))
    return coordinates


# --- Nominatim place search -------------------------------------------

NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"
NOMINATIM_TIMEOUT_S = 10.0
NOMINATIM_LIMIT = 5
# The reverse-geocode cache is keyed by the coordinate rounded to four
# decimals (~11 m), so this cap bounds how many spots are remembered.
REVERSE_CACHE_MAX = 500
LOG_PAGE_PATH = Path(__file__).parent / "web" / "log.html"

# Address keys that name a place, most specific first, and the wider
# locality keys used to disambiguate it.
_PLACE_PRIMARY_KEYS = (
    "amenity", "tourism", "leisure", "shop", "building", "road",
    "pedestrian", "neighbourhood", "suburb", "quarter",
)
_PLACE_LOCALITY_KEYS = (
    "city", "town", "village", "municipality", "county", "state",
)


def _first_non_empty(*values):
    """The first non-empty string in values, stripped, or None."""
    for value in values:
        if isinstance(value, str):
            text = value.strip()
            if text:
                return text
    return None


def _short_place_name(payload):
    """A concise place name and the full display name from a reverse reply.

    Returns (short_name, display_name); both are None when Nominatim
    cannot name the point (open ocean) or the payload is malformed.
    """
    if not isinstance(payload, dict) or payload.get("error"):
        return (None, None)
    display_name = payload.get("display_name") or None
    address = payload.get("address")
    if not isinstance(address, dict):
        address = {}
    primary = _first_non_empty(
        payload.get("name"),
        *[address.get(key) for key in _PLACE_PRIMARY_KEYS],
    )
    # A suburb equal to the primary name would repeat it; drop it so the
    # next locality key (city, town, ...) can disambiguate instead.
    suburb = _first_non_empty(address.get("suburb"))
    if primary and suburb and suburb.lower() == primary.lower():
        suburb = None
    locality = _first_non_empty(
        suburb,
        *[address.get(key) for key in _PLACE_LOCALITY_KEYS],
    )
    if primary and locality:
        if locality.lower() in primary.lower():
            short_name = primary
        else:
            short_name = f"{primary}, {locality}"
    else:
        short_name = primary or locality
    # Nothing specific in the address: fall back to the first two parts
    # of the display name, which is the most memorable slice of it.
    if not short_name and display_name:
        parts = [part.strip() for part in display_name.split(",") if part.strip()]
        if parts:
            short_name = ", ".join(parts[:2])
    return (short_name, display_name)

# --- GPX import/export -------------------------------------------------

# GPX 1.1 is the format written and accepted; parsing matches point
# tags by local name, so GPX 1.0 and other namespaces import too.
GPX_NAMESPACE = "http://www.topografix.com/GPX/1/1"
GPX_CREATOR = "set-geo-loc"
GPX_POINT_TAGS = ("trkpt", "rtept", "wpt")

# --- backend event push -------------------------------------------------

# With a window attached, run status and store changes are pushed to the
# frontend as they happen; without one, the frontend polls instead.
# The store watcher checks the file token this often.
STORE_WATCH_SECONDS = 2.0


def _urllib_fetch_json(url, headers):
    """Default HTTP seam: GET url with headers, parse the JSON body."""
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=NOMINATIM_TIMEOUT_S) as response:
        return json.loads(response.read().decode("utf-8"))


class Api:
    """Methods exposed to the frontend as ``pywebview.api.<method>(...)``."""

    def __init__(self, runner=None, store_path=None, tz_lookup=None, now=None,
                 movement_simulation=None, fetch_json=None, opener=None,
                 emit_event=None):
        self._runner = runner
        # The store resolves a location's timezone once, on write, so it
        # shares this lookup instead of paying for another one per read.
        self._tz_lookup = tz_lookup or timezones.timezone_name
        self._store = (
            LocationStore(store_path, tz_lookup=self._tz_lookup)
            if store_path else LocationStore(tz_lookup=self._tz_lookup)
        )
        self._now = now or timezones.default_now
        self._fetch_json = fetch_json or _urllib_fetch_json
        self._opener = opener if opener is not None else webbrowser.open
        # The positions this app last successfully set, per device udid,
        # plus the most recently set device. devicectl cannot report a
        # device's active simulation or real GPS position, so the
        # movement simulation starts from a position the app set itself
        # when there is one, and otherwise from a route's first waypoint
        # (cleared positions are forgotten).
        self._position_lock = threading.Lock()
        self._last_applied = {}
        self._last_udid = None
        # Reverse-geocode results, keyed by the coordinate rounded to
        # four decimals; the lock guards the cache for the pywebview
        # worker threads.
        self._reverse_lock = threading.Lock()
        self._reverse_cache = {}
        # Guards against a timed-out MovementSimulation thread finishing a devicectl
        # call after set_location/set_coordinates/clear_location stopped it.
        self._accept_sim_position = False
        self._log_window = None
        # Route-planning endpoint; set_routing_url points it at a custom
        # OSRM-compatible server. Read per request, so a change applies
        # from the next planned leg on. _routing_profile names the
        # endpoint (a ROUTING_PROFILES key, or "custom").
        self._routing_url = routing.OSRM_BASE_URL
        self._routing_profile = "driving"
        # Event push: attach_window(window) pushes to the live page; the
        # emit_event seam (tests) collects events instead. Neither is
        # required: without one, the frontend falls back to polling.
        self._emit_event = emit_event
        self._window = None
        self._store_watcher = None
        self._store_watcher_stop = None
        self._movement_simulation = movement_simulation if movement_simulation is not None else MovementSimulation(
            set_position=self._set_simulated_position,
            plan_leg=lambda lat, lon, rng, speed: routing.plan_leg(
                lat, lon, rng, self._fetch_json, speed_kmh=speed,
                base_url=self._routing_url
            ),
            plan_dest=lambda lat, lon, dlat, dlon, speed: routing.plan_route(
                lat, lon, dlat, dlon, self._fetch_json,
                base_url=self._routing_url
            ),
            cancel_position=devicectl.cancel_active,
            on_status=self._emit_movement_status,
        )

    def list_devices(self):
        try:
            return _ok(devicectl.list_devices(runner=self._runner))
        except Exception as exc:
            return _fail(exc)

    def check_environment(self):
        """Report whether xcrun can reach devicectl, with a hint if not.

        push_enabled tells the frontend that the backend pushes events
        (movement_status, locations_changed) to the attached window, so
        it can stop its polling fallback.
        """
        try:
            available, message = devicectl.check_available(runner=self._runner)
            return _ok({
                "available": bool(available),
                "message": message,
                "push_enabled": bool(
                    self._window is not None or self._emit_event is not None
                ),
            })
        except Exception as exc:
            return _fail(exc)

    def attach_window(self, window):
        """Push backend events to the given pywebview window.

        Also starts the daemon thread that watches the store file for
        changes made outside the app. The app attaches the window once;
        detach_window stops the push and the watcher.
        """
        self._window = window
        self._store_watcher_stop = threading.Event()
        self._store_watcher = threading.Thread(
            target=self._watch_store, name="store-watcher", daemon=True,
        )
        self._store_watcher.start()

    def detach_window(self):
        """Stop pushing events; safe to call with no window attached."""
        stop = self._store_watcher_stop
        watcher = self._store_watcher
        self._window = None
        self._store_watcher = None
        if stop is not None:
            stop.set()
        if watcher is not None:
            # The watcher waits on the stop event, so it exits as soon
            # as it is signalled; the join only bounds the wait.
            watcher.join(timeout=STORE_WATCH_SECONDS + 1.0)

    def _watch_store(self):
        """Emit "locations_changed" when the store file changes on disk.

        The first pass records the baseline token; every later pass
        compares against it. A read error skips the pass without
        updating the token, so the change is still caught next time.
        """
        token = None
        while not self._store_watcher_stop.is_set():
            try:
                current = self._store.change_token()
            except Exception:
                _LOGGER.warning("store change token check failed", exc_info=True)
                current = None
            if current is not None:
                if token is not None and current != token:
                    self._emit("locations_changed", {})
                token = current
            if self._store_watcher_stop.wait(STORE_WATCH_SECONDS):
                break

    def _emit(self, name, payload):
        """Hand one event to the attached window, or to the test seam.

        The default emitter evaluates a script in the page. A window
        that is closing or unloaded raises, which is ignored: the event
        is best effort and the frontend polls as a fallback.
        """
        if self._emit_event is not None:
            try:
                self._emit_event(name, payload)
            except Exception:
                _LOGGER.warning("event emit failed: %s", name, exc_info=True)
            return
        window = self._window
        if window is None:
            return
        script = (
            "window.__onBackendEvent && window.__onBackendEvent("
            f"{json.dumps(name)}, {json.dumps(payload)})"
        )
        try:
            window.evaluate_js(script)
        except Exception:
            # The window is closing or the page is unloaded: drop it.
            pass

    def _emit_movement_status(self):
        """MovementSimulation on_status: push the live run status."""
        self._emit("movement_status", self._movement_simulation.status())

    def list_locations(self):
        try:
            records = self._store.list()
            return _ok([self._with_local_time(r) for r in records])
        except Exception as exc:
            return _fail(exc)

    def query_locations(self, filter_text="", sort_key=None, sort_ascending=True,
                        page=1, page_size=25, tag="", favorites_only=False,
                        favorites_first=False):
        """One page of saved locations, filtered and sorted in SQL.

        Returns the page of records with their local times, plus the
        totals the frontend needs to drive a pager. An unknown sort key
        keeps the insertion order, and a page past the last one comes
        back empty with the real totals.
        """
        try:
            moment = self._now()
            result = self._store.query(
                filter_text=filter_text,
                sort_key=sort_key,
                sort_ascending=sort_ascending,
                page=page,
                page_size=page_size,
                now=moment,
                tag=tag,
                favorites_only=favorites_only,
                favorites_first=favorites_first,
            )
            result["items"] = [
                self._with_local_time(r, now=moment) for r in result["items"]
            ]
            return _ok(result)
        except Exception as exc:
            return _fail(exc)

    def add_location(self, name, latitude, longitude, tags=None, favorite=False):
        try:
            lat = _to_float(latitude, "Latitude")
            lon = _to_float(longitude, "Longitude")
            record = self._store.add(name, lat, lon, tags=tags, favorite=favorite)
            return _ok(self._with_local_time(record))
        except Exception as exc:
            return _fail(exc)

    def remove_location(self, location_id):
        try:
            self._store.remove(location_id)
            return _ok()
        except Exception as exc:
            return _fail(exc)

    def update_location(self, location_id, name, latitude, longitude, tags=None,
                        favorite=None):
        try:
            lat = _to_float(latitude, "Latitude")
            lon = _to_float(longitude, "Longitude")
            record = self._store.update(
                location_id, name, lat, lon, tags=tags, favorite=favorite
            )
            return _ok(self._with_local_time(record))
        except Exception as exc:
            return _fail(exc)

    def set_favorite(self, location_id, favorite):
        """Star or unstar a saved location."""
        try:
            record = self._store.set_favorite(location_id, favorite)
            return _ok(self._with_local_time(record))
        except Exception as exc:
            return _fail(exc)

    def set_tags(self, location_id, tags):
        """Replace a saved location's tags."""
        try:
            record = self._store.set_tags(location_id, tags)
            return _ok(self._with_local_time(record))
        except Exception as exc:
            return _fail(exc)

    def list_tags(self):
        """The sorted unique tags currently in use."""
        try:
            return _ok(self._store.list_tags())
        except Exception as exc:
            return _fail(exc)

    def list_history(self):
        """The recently applied spots, newest first."""
        try:
            return _ok(self._store.list_history())
        except Exception as exc:
            return _fail(exc)

    def clear_history(self):
        """Forget the recently applied spots."""
        try:
            self._store.clear_history()
            return _ok()
        except Exception as exc:
            return _fail(exc)

    def import_locations(self, json_text):
        """Import saved locations from JSON text, skipping duplicates.

        The text must hold a list of {name, latitude, longitude}
        records; entries that duplicate a stored record or repeat an
        earlier imported one are skipped and the rest are appended in
        one write. Returns the added and skipped counts.
        """
        try:
            if not isinstance(json_text, str) or not json_text.strip():
                return _fail("The import file is empty.")
            try:
                records = json.loads(json_text)
            except json.JSONDecodeError:
                return _fail("The import file is not valid JSON.")
            return _ok(self._store.import_records(records))
        except Exception as exc:
            return _fail(exc)

    def export_locations(self, path=None):
        """Write all saved locations to a JSON file.

        With path (tests), the file is written directly; without it, a
        native save dialog picks the location. Returns the saved path
        and the record count.
        """
        try:
            # The export holds the record without its timezone: that value
            # is derived from the coordinates, and an import resolves it.
            # favorite and tags are added only when set, so a record
            # without them still exports with its four base keys.
            records = []
            for record in self._store.list():
                entry = {
                    key: record[key]
                    for key in ("id", "name", "latitude", "longitude")
                }
                if record.get("favorite") is True:
                    entry["favorite"] = True
                if record.get("tags"):
                    entry["tags"] = record["tags"]
                records.append(entry)
            if not records:
                return _fail("No saved locations to export.")
            text = json.dumps(records, indent=2)
            if path is not None:
                target = Path(path)
                target.write_text(text, encoding="utf-8")
                return _ok({"path": str(target), "count": len(records)})
            import webview
            windows = getattr(webview, "windows", None) or []
            if not windows:
                return _fail("No open window to show the save dialog.")
            chosen = windows[0].create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename="locations.json",
                file_types=("JSON files (*.json)",),
            )
            if not chosen:
                return _fail("Locations export cancelled.")
            # macOS Cocoa returns a plain string; other platforms a
            # one-element tuple or list.
            selected = chosen if isinstance(chosen, str) else chosen[0]
            target = Path(selected)
            target.write_text(text, encoding="utf-8")
            return _ok({"path": str(target), "count": len(records)})
        except Exception as exc:
            return _fail(exc)

    def list_routes(self):
        """All saved routes, newest first."""
        try:
            return _ok(self._store.list_routes())
        except Exception as exc:
            return _fail(exc)

    def add_route(self, name, waypoints):
        """Save a named route of one or more [latitude, longitude] points."""
        try:
            route = _waypoint_coordinates(waypoints)
            if not route:
                raise StoreError("A route needs at least one waypoint.")
            return _ok(
                self._store.add_route(name, [[lat, lon] for lat, lon in route])
            )
        except Exception as exc:
            return _fail(exc)

    def update_route(self, route_id, name, waypoints=None):
        """Rename a route and, when given, replace its waypoints."""
        try:
            normalized = None
            if waypoints is not None:
                route = _waypoint_coordinates(waypoints)
                if not route:
                    raise StoreError("A route needs at least one waypoint.")
                normalized = [[lat, lon] for lat, lon in route]
            return _ok(self._store.update_route(route_id, name, normalized))
        except Exception as exc:
            return _fail(exc)

    def remove_route(self, route_id):
        """Delete a saved route by id."""
        try:
            self._store.remove_route(route_id)
            return _ok()
        except Exception as exc:
            return _fail(exc)

    def _on_log_window_closed(self):
        self._log_window = None

    def open_log_window(self):
        """Open the full log in a second window with selectable text."""
        try:
            import webview

            existing = self._log_window
            windows = getattr(webview, "windows", None)
            if existing is not None and (windows is None or existing in windows):
                existing.show()
                return _ok()
            window = webview.create_window(
                "set-geo-loc log", str(LOG_PAGE_PATH),
                js_api=self, width=760, height=560, text_select=True,
            )
            self._log_window = window
            events = getattr(window, "events", None)
            if events is not None and hasattr(events, "closed"):
                events.closed += self._on_log_window_closed
            window.show()
            return _ok()
        except Exception as exc:
            return _fail(exc)

    def get_log_text(self, path=None):
        try:
            target = Path(path) if path else applog.LOG_PATH
            text = target.read_text(encoding="utf-8") if target.exists() else ""
            return _ok({"text": text})
        except Exception as exc:
            return _fail(exc)

    def set_location(self, udid, location_id):
        try:
            record = self._find_location(location_id)
            # An active movement run would overwrite the applied location;
            # stop it fully before sending the new one.
            with self._position_lock:
                self._accept_sim_position = False
            self._movement_simulation.stop()
            devicectl.set_location(
                udid, record["latitude"], record["longitude"], runner=self._runner
            )
            self._record_history(record["name"], record["latitude"],
                                 record["longitude"])
            with self._position_lock:
                self._last_applied[udid] = (record["latitude"], record["longitude"])
                self._last_udid = udid
            return _ok({"name": record["name"]})
        except Exception as exc:
            return _fail(exc)

    def set_coordinates(self, udid, latitude, longitude, label=None):
        """Send a raw point - a map click or a search pick - to the device."""
        try:
            lat = _to_float(latitude, "Latitude")
            lon = _to_float(longitude, "Longitude")
            validate_coordinates(lat, lon)
            # A running movement simulation would overwrite the point the
            # user just chose; stop it before sending the new one.
            with self._position_lock:
                self._accept_sim_position = False
            self._movement_simulation.stop()
            devicectl.set_location(
                udid, lat, lon, runner=self._runner
            )
            self._record_history(label, lat, lon)
            with self._position_lock:
                self._last_applied[udid] = (lat, lon)
                self._last_udid = udid
            return _ok()
        except Exception as exc:
            return _fail(exc)

    def clear_location(self, udid):
        try:
            # An active movement run keeps pushing positions every step;
            # stop it first so the clear is the last devicectl call.
            with self._position_lock:
                self._accept_sim_position = False
            self._movement_simulation.stop()
            devicectl.clear_location(udid, runner=self._runner)
            with self._position_lock:
                self._last_applied.pop(udid, None)
                if self._last_udid == udid:
                    # The no-argument record follows the most recent
                    # device that still has a position.
                    self._last_udid = next(iter(self._last_applied), None)
            return _ok()
        except Exception as exc:
            return _fail(exc)

    def device_statuses(self):
        """Per-device positions and which device is actively simulating.

        Every device the app has set a position on is reported; an
        active simulation whose device is not yet recorded is included
        too, so the frontend sees it as soon as it starts.
        """
        try:
            status = self._movement_simulation.status()
            with self._position_lock:
                snapshot = dict(self._last_applied)
            active_udid = status.get("udid")
            if status.get("running") and active_udid and active_udid not in snapshot:
                current = status.get("current")
                if current is not None:
                    snapshot[active_udid] = (current["lat"], current["lon"])
            simulating = bool(status.get("running"))
            return _ok({
                udid: {
                    "latitude": latitude,
                    "longitude": longitude,
                    "simulating": simulating and active_udid == udid,
                }
                for udid, (latitude, longitude) in snapshot.items()
            })
        except Exception as exc:
            return _fail(exc)

    def set_location_all(self, location_id, udids=None):
        """Apply a saved location to several devices at once.

        Without udids, the target devices are the connected booted ones
        (falling back to booted devices). Per-device failures are
        reported in errors while the successful ones are applied.
        """
        try:
            record = self._find_location(location_id)
            targets = self._resolve_target_udids(udids)
            if not targets:
                return _fail("No connected devices found.")
            # An active movement run would overwrite the applied
            # locations; stop it once before the loop.
            with self._position_lock:
                self._accept_sim_position = False
            self._movement_simulation.stop()
            applied = []
            errors = {}
            for udid in targets:
                try:
                    devicectl.set_location(
                        udid, record["latitude"], record["longitude"],
                        runner=self._runner,
                    )
                    applied.append(udid)
                    with self._position_lock:
                        self._last_applied[udid] = (
                            record["latitude"], record["longitude"]
                        )
                        self._last_udid = udid
                except Exception as exc:
                    errors[udid] = str(exc)
            if not applied:
                return _fail(f"Could not set the location on any device: {errors}")
            self._record_history(
                record["name"], record["latitude"], record["longitude"]
            )
            return _ok({"name": record["name"], "applied": applied,
                        "errors": errors})
        except Exception as exc:
            return _fail(exc)

    def set_coordinates_all(self, latitude, longitude, udids=None, label=None):
        """Send a raw point to several devices at once.

        Without udids, the target devices are the connected booted ones
        (falling back to booted devices). Per-device failures are
        reported in errors while the successful ones are applied.
        """
        try:
            lat = _to_float(latitude, "Latitude")
            lon = _to_float(longitude, "Longitude")
            validate_coordinates(lat, lon)
            targets = self._resolve_target_udids(udids)
            if not targets:
                return _fail("No connected devices found.")
            with self._position_lock:
                self._accept_sim_position = False
            self._movement_simulation.stop()
            applied = []
            errors = {}
            for udid in targets:
                try:
                    devicectl.set_location(udid, lat, lon, runner=self._runner)
                    applied.append(udid)
                    with self._position_lock:
                        self._last_applied[udid] = (lat, lon)
                        self._last_udid = udid
                except Exception as exc:
                    errors[udid] = str(exc)
            if not applied:
                return _fail(f"Could not set the location on any device: {errors}")
            self._record_history(label, lat, lon)
            return _ok({"applied": applied, "errors": errors})
        except Exception as exc:
            return _fail(exc)

    def _resolve_target_udids(self, udids):
        """Target device udids: the given ones, or the connected booted ones.

        A given list is deduplicated preserving order and drops empty
        entries. Without one, devicectl is asked for the connected
        booted devices; when none are connected, the booted devices are
        used instead.
        """
        if udids is not None:
            targets = []
            for udid in udids:
                text = str(udid).strip()
                if text and text not in targets:
                    targets.append(text)
            return targets
        devices = devicectl.list_devices(runner=self._runner)
        connected = [
            device["udid"]
            for device in devices
            if device.get("udid")
            and device.get("connection_state") == "connected"
            and device.get("boot_state") == "booted"
        ]
        if connected:
            return connected
        return [
            device["udid"]
            for device in devices
            if device.get("udid") and device.get("boot_state") == "booted"
        ]

    def store_change_token(self):
        """A token that changes when the locations file changes on disk."""
        try:
            return _ok(self._store.change_token())
        except Exception as exc:
            return _fail(exc)

    def search_places(self, query):
        """Search Nominatim for up to NOMINATIM_LIMIT places by name.

        Nominatim usage policy: at most 1 request per second and an
        identifying User-Agent. This app complies because the frontend
        only searches on an explicit button click and never runs requests
        in parallel.
        """
        try:
            text = query.strip() if isinstance(query, str) else ""
            if not text:
                return _fail("Enter a place to search for.")
            params = urllib.parse.urlencode(
                {"q": text, "format": "json", "limit": NOMINATIM_LIMIT}
            )
            items = self._fetch_json(
                f"{NOMINATIM_SEARCH_URL}?{params}",
                {"User-Agent": routing.USER_AGENT},
            )
            if not isinstance(items, list):
                if isinstance(items, dict) and isinstance(items.get("error"), dict):
                    msg = items["error"].get("message") or str(items["error"])
                    return _fail(f"Place search failed: {msg}")
                return _fail("Place search failed: unexpected response from Nominatim.")
            return _ok([
                {
                    "name": item["display_name"],
                    "latitude": float(item["lat"]),
                    "longitude": float(item["lon"]),
                    "type": item.get("type", ""),
                }
                for item in items
            ])
        except Exception as exc:
            return _fail(f"Place search failed: {exc}")

    def reverse_geocode(self, latitude, longitude):
        """The place name at a point, from Nominatim's reverse endpoint.

        A small in-memory cache keyed by the coordinate rounded to four
        decimals (~11 m) absorbs repeat lookups of the same spot. A
        network failure is reported as a failure; a point Nominatim
        cannot name (open ocean) is a successful empty answer.
        """
        try:
            lat = _to_float(latitude, "Latitude")
            lon = _to_float(longitude, "Longitude")
            validate_coordinates(lat, lon)
        except Exception as exc:
            return _fail(exc)
        key = (round(lat, 4), round(lon, 4))
        with self._reverse_lock:
            cached = self._reverse_cache.get(key)
        if cached is not None:
            return _ok(dict(cached))
        try:
            params = urllib.parse.urlencode({
                "lat": f"{lat:.6f}",
                "lon": f"{lon:.6f}",
                "format": "jsonv2",
                "zoom": "16",
            })
            payload = self._fetch_json(
                f"{NOMINATIM_REVERSE_URL}?{params}",
                {"User-Agent": routing.USER_AGENT},
            )
        except Exception as exc:
            _LOGGER.warning("reverse geocode failed: %s", exc)
            return _fail(f"Reverse geocode failed: {exc}")
        short_name, display_name = _short_place_name(payload)
        result = {"name": short_name, "display_name": display_name}
        with self._reverse_lock:
            if len(self._reverse_cache) >= REVERSE_CACHE_MAX:
                # Dicts keep insertion order, so the oldest key goes first.
                self._reverse_cache.pop(next(iter(self._reverse_cache)))
            self._reverse_cache[key] = result
        return _ok(result)

    def set_routing_profile(self, profile):
        """Point route planning at one of the named routing profiles."""
        key = str(profile).strip().lower() if profile is not None else ""
        if key not in routing.ROUTING_PROFILES:
            return _fail(f"Unknown routing profile {profile!r}.")
        self._routing_profile = key
        self._routing_url = routing.ROUTING_PROFILES[key]
        if hasattr(self._movement_simulation, "replan"):
            self._movement_simulation.replan()
        return _ok({"profile": key, "url": self._routing_url})

    def set_routing_url(self, url):
        """Point route planning at a custom OSRM-compatible endpoint."""
        text = str(url).strip() if url is not None else ""
        if not text.startswith("http://") and not text.startswith("https://"):
            return _fail("The routing URL must start with http:// or https://.")
        self._routing_url = text
        # A URL that matches a named profile keeps that profile; any
        # other custom endpoint is labelled "custom".
        self._routing_profile = "custom"
        for key, value in routing.ROUTING_PROFILES.items():
            if value == text:
                self._routing_profile = key
                break
        if hasattr(self._movement_simulation, "replan"):
            self._movement_simulation.replan()
        return _ok({"url": text})

    def start_movement_simulation(self, udid, speed_kmh, dest_latitude=None,
                       dest_longitude=None, loop=False, natural_motion=False,
                       stationary_drift=False, gpx_points=None, waypoints=None,
                       step_seconds=None):
        """Start the movement simulation, from the last applied position
        when the device has one.

        devicectl cannot report a device's active simulation or real GPS
        position, so when this app has already set a position on the
        device the run starts there. When it has not, the run starts at
        the route's first waypoint (or the lone destination), so a route
        can be walked without setting a location first; with neither
        there is nowhere to start and the start fails. With a
        destination, or a list of waypoints, the run follows planned
        roads through them and keeps moving once the route is done (or
        loops back to the start when loop is set).

        natural_motion adds per-step speed variation and brief pauses at
        sharp turns; stationary_drift keeps the device wandering near the
        start; gpx_points (e.g. from import_gpx) replaces road planning
        with the imported route; step_seconds overrides the step interval
        (within [STEP_MIN_SECONDS, STEP_MAX_SECONDS]).
        """
        try:
            speed = _to_ranged_float(
                speed_kmh, "Speed (km/h)", SPEED_MIN_KMH, SPEED_MAX_KMH
            )
            dest = None
            if dest_latitude is not None or dest_longitude is not None:
                if dest_latitude is None or dest_longitude is None:
                    return _fail("Destination needs both latitude and longitude.")
                dest_lat = _to_float(dest_latitude, "Destination latitude")
                dest_lon = _to_float(dest_longitude, "Destination longitude")
                validate_coordinates(dest_lat, dest_lon)
                dest = (dest_lat, dest_lon)
            gpx = None
            if gpx_points is not None:
                gpx = _gpx_coordinates(gpx_points)
            route = None
            if waypoints:
                route = _waypoint_coordinates(waypoints)
            step = None
            if step_seconds is not None:
                step = _to_ranged_float(
                    step_seconds, "Step interval (s)",
                    STEP_MIN_SECONDS, STEP_MAX_SECONDS,
                )
            with self._position_lock:
                last_applied = self._last_applied.get(udid)
            start_waypoint_index = 0
            if last_applied is not None:
                # The device already has a position: start from it and
                # keep the whole route, so the first leg runs from the
                # current location to point 1.
                latitude, longitude = last_applied
            elif route:
                # No position set yet: the first waypoint is the start.
                # Keep it in the route (it is already reached) and begin
                # on the second stop, so the map and the panel keep the
                # stops' original 1-based numbers.
                latitude, longitude = route[0]
                if len(route) >= 2:
                    start_waypoint_index = 1
                else:
                    # A lone waypoint is a destination: start there and
                    # move freely from there.
                    route = None
            elif dest is not None:
                # A lone destination is a route of one: start on it and
                # move freely from there.
                latitude, longitude = dest
                dest = None
            else:
                return _fail("No location set on the device. Set a location first.")
            with self._position_lock:
                self._accept_sim_position = True
            # Optional behaviour is only passed when set, so the default
            # call shape stays start(udid, latitude, longitude, speed).
            options = {}
            if dest is not None:
                options["dest"] = dest
            if loop:
                options["loop"] = True
            if natural_motion:
                options["natural_motion"] = True
            if stationary_drift:
                options["stationary_drift"] = True
            if gpx is not None:
                options["gpx_points"] = gpx
            if route:
                options["waypoints"] = route
            if start_waypoint_index > 0:
                options["start_waypoint_index"] = start_waypoint_index
            if step is not None:
                options["step_seconds"] = step
            self._movement_simulation.start(udid, latitude, longitude, speed, **options)
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def pause_movement_simulation(self):
        """Freeze the active run: position and elapsed time stop."""
        try:
            self._movement_simulation.pause()
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def resume_movement_simulation(self):
        """Continue a paused run; paused time is not counted."""
        try:
            self._movement_simulation.resume()
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def set_movement_simulation_step_seconds(self, step_seconds):
        """Change the active run's step interval live."""
        try:
            seconds = _to_ranged_float(
                step_seconds, "Step interval (s)",
                STEP_MIN_SECONDS, STEP_MAX_SECONDS,
            )
            self._movement_simulation.set_step_seconds(seconds)
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def set_movement_simulation_speed(self, speed_kmh):
        """Change the run speed live; distance and elapsed time continue."""
        try:
            speed = _to_ranged_float(
                speed_kmh, "Speed (km/h)", SPEED_MIN_KMH, SPEED_MAX_KMH
            )
            self._movement_simulation.set_speed(speed)
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def set_movement_simulation_destination(self, dest_latitude=None, dest_longitude=None):
        """Set or clear the active run destination live."""
        try:
            dest = None
            if dest_latitude is not None or dest_longitude is not None:
                if dest_latitude is None or dest_longitude is None:
                    return _fail("Destination needs both latitude and longitude.")
                dest_lat = _to_float(dest_latitude, "Destination latitude")
                dest_lon = _to_float(dest_longitude, "Destination longitude")
                validate_coordinates(dest_lat, dest_lon)
                dest = (dest_lat, dest_lon)
            self._movement_simulation.set_destination(dest)
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def set_movement_simulation_waypoints(self, waypoints):
        """Replace the active run's route live; an empty list drops it."""
        try:
            route = _waypoint_coordinates(waypoints or [])
            self._movement_simulation.set_waypoints(route)
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def clear_movement_simulation_gpx(self):
        """Drop the imported GPX route on an active run and replan."""
        try:
            self._movement_simulation.clear_gpx()
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def set_movement_simulation_loop(self, loop):
        """Toggle loop-back mode on an active run."""
        try:
            self._movement_simulation.set_loop(bool(loop))
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def set_movement_simulation_natural_motion(self, enabled):
        """Toggle natural motion on an active run."""
        try:
            self._movement_simulation.set_natural_motion(bool(enabled))
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def set_movement_simulation_stationary_drift(self, enabled):
        """Toggle stationary GPS drift on an active run."""
        try:
            self._movement_simulation.set_stationary_drift(bool(enabled))
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def stop_movement_simulation(self):
        """Stop the active movement simulation; keeps the last status visible."""
        try:
            self._movement_simulation.stop()
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def movement_simulation_status(self):
        """Live status of the movement simulation: positions, distance, time, error."""
        try:
            return _ok(self._movement_simulation.status())
        except Exception as exc:
            return _fail(exc)

    def import_gpx(self, gpx_text):
        """Parse GPX track/route/waypoint text into [lat, lon] points.

        Point tags are matched by local name (trkpt, rtept, wpt), so
        GPX 1.0 and 1.1 documents both import. Every coordinate must be
        a finite number in range; at least two points are required.
        """
        try:
            if not isinstance(gpx_text, str) or not gpx_text.strip():
                return _fail("The GPX file is empty.")
            try:
                root = ET.fromstring(gpx_text)
            except ET.ParseError:
                return _fail("The GPX file is not valid XML.")
            points = []
            for elem in root.iter():
                if not isinstance(elem.tag, str):
                    continue
                if elem.tag.rpartition("}")[-1] not in GPX_POINT_TAGS:
                    continue
                lat = elem.attrib.get("lat")
                lon = elem.attrib.get("lon")
                if lat is None or lon is None:
                    return _fail("A GPX point is missing its lat or lon attribute.")
                try:
                    latitude = float(lat)
                    longitude = float(lon)
                except (TypeError, ValueError):
                    return _fail("A GPX point has a non-numeric coordinate.")
                if not math.isfinite(latitude) or not math.isfinite(longitude):
                    return _fail("A GPX point has a non-finite coordinate.")
                if not -90.0 <= latitude <= 90.0 or not -180.0 <= longitude <= 180.0:
                    return _fail("A GPX point is outside the coordinate ranges.")
                points.append([latitude, longitude])
            if len(points) < 2:
                return _fail("The GPX file needs at least two points.")
            return _ok({"points": points, "count": len(points)})
        except Exception as exc:
            return _fail(exc)

    def build_gpx(self, points):
        """Build a GPX 1.1 track document from (lat, lon) pairs. Pure.

        No file is touched; export_gpx uses this to write the trail.
        """
        rows = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            f'<gpx version="1.1" creator="{GPX_CREATOR}"'
            f' xmlns="{GPX_NAMESPACE}">',
            "  <trk>",
            "    <name>set-geo-loc trail</name>",
            "    <trkseg>",
        ]
        for latitude, longitude in points:
            rows.append(
                f'      <trkpt lat="{latitude}" lon="{longitude}"></trkpt>'
            )
        rows.extend(["    </trkseg>", "  </trk>", "</gpx>"])
        return "\n".join(rows) + "\n"

    def export_gpx(self, points, path=None):
        """Write the given trail points to a GPX file.

        With path (tests), the file is written directly; without it, a
        native save dialog picks the location. Returns the saved path.
        """
        try:
            coordinates = _gpx_coordinates(points)
            text = self.build_gpx(coordinates)
            if path is not None:
                target = Path(path)
                target.write_text(text, encoding="utf-8")
                return _ok({"path": str(target), "count": len(coordinates)})
            import webview
            windows = getattr(webview, "windows", None) or []
            if not windows:
                return _fail("No open window to show the save dialog.")
            chosen = windows[0].create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename="set-geo-loc-trail.gpx",
                file_types=("GPX files (*.gpx)",),
            )
            if not chosen:
                return _fail("GPX export cancelled.")
            selected = chosen if isinstance(chosen, str) else chosen[0]
            target = Path(selected)
            target.write_text(text, encoding="utf-8")
            return _ok({"path": str(target), "count": len(coordinates)})
        except Exception as exc:
            return _fail(exc)

    def device_position(self, udid=None):
        """The position this app last set on a device, or None.

        With a udid, that device's own record; without one, the most
        recently set device. devicectl cannot report a device's active
        position, so this is the app's own record: set by set_location and
        set_coordinates, kept moving by the movement simulation, cleared
        by clear_location.
        """
        with self._position_lock:
            if udid is not None:
                last_applied = self._last_applied.get(udid)
            else:
                last_applied = self._last_applied.get(self._last_udid)
        if last_applied is None:
            return _ok(None)
        latitude, longitude = last_applied
        return _ok({"latitude": latitude, "longitude": longitude})

    def open_external(self, url):
        """Open a URL in the system browser; only http(s) is allowed.

        The app view must never navigate away: pywebview has no back
        button, so an in-app navigation would lose the UI.
        """
        scheme = urllib.parse.urlsplit(str(url)).scheme
        if scheme not in ("http", "https"):
            return _fail("Only http and https links can be opened.")
        try:
            if not self._opener(url):
                return _fail("Could not open the link.")
        except Exception as exc:
            return _fail(exc)
        return _ok()

    def _set_simulated_position(self, udid, latitude, longitude):
        """Bridge the movement-simulation player to devicectl (used by the default run)."""
        devicectl.set_location(udid, latitude, longitude, runner=self._runner)
        # The simulation moved the device, so the app's record of the
        # last set position moves with it; the next run continues from
        # there instead of jumping back to its start. Ignore late updates
        # from a thread whose stop timed out or was superseded.
        with self._position_lock:
            if self._accept_sim_position and self._movement_simulation.is_current_thread():
                self._last_applied[udid] = (latitude, longitude)
                self._last_udid = udid

    def _record_history(self, name, latitude, longitude):
        """Remember an applied spot; a failure never breaks the apply."""
        try:
            self._store.record_history(name, latitude, longitude)
        except Exception:
            _LOGGER.warning("could not record applied history", exc_info=True)

    def _find_location(self, location_id):
        for record in self._store.list():
            if record["id"] == location_id:
                return record
        raise StoreError(f"Location {location_id!r} not found.")

    def _with_local_time(self, record, now=None):
        # A record from the store already carries its timezone; the lookup
        # is a fallback for a record built here, not yet saved.
        tz_name = (
            record["timezone"] if "timezone" in record
            else self._tz_lookup(record["latitude"], record["longitude"])
        )
        moment = now if now is not None else self._now()
        info = timezones.local_time_info(tz_name, now=moment)
        return {**record, **info}
