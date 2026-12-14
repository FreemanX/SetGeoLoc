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
from pathlib import Path

from . import applog, devicectl, routing, timezones
from .cityrun import SPEED_MAX_KMH, SPEED_MIN_KMH, CityRun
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


# --- Nominatim place search -------------------------------------------

NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_TIMEOUT_S = 10.0
NOMINATIM_LIMIT = 5
LOG_PAGE_PATH = Path(__file__).parent / "web" / "log.html"


def _urllib_fetch_json(url, headers):
    """Default HTTP seam: GET url with headers, parse the JSON body."""
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=NOMINATIM_TIMEOUT_S) as response:
        return json.loads(response.read().decode("utf-8"))


class Api:
    """Methods exposed to the frontend as ``pywebview.api.<method>(...)``."""

    def __init__(self, runner=None, store_path=None, tz_lookup=None, now=None,
                 city_run=None, fetch_json=None, opener=None):
        self._runner = runner
        self._store = LocationStore(store_path) if store_path else LocationStore()
        self._tz_lookup = tz_lookup or timezones.timezone_name
        self._now = now or timezones.default_now
        self._fetch_json = fetch_json or _urllib_fetch_json
        self._opener = opener if opener is not None else webbrowser.open
        # The positions this app last successfully set, per device udid,
        # plus the most recently set device. devicectl cannot report a
        # device's active simulation or real GPS position, so the
        # movement simulation can only start from a position the app set
        # itself (and cleared positions are forgotten).
        self._position_lock = threading.Lock()
        self._last_applied = {}
        self._last_udid = None
        # Guards against a timed-out CityRun thread finishing a devicectl
        # call after set_location/set_coordinates/clear_location stopped it.
        self._accept_sim_position = False
        self._log_window = None
        self._city_run = city_run if city_run is not None else CityRun(
            set_position=self._set_simulated_position,
            plan_leg=lambda lat, lon, rng, speed: routing.plan_leg(
                lat, lon, rng, self._fetch_json, speed_kmh=speed
            ),
            plan_dest=lambda lat, lon, dlat, dlon, speed: routing.plan_route(
                lat, lon, dlat, dlon, self._fetch_json
            ),
        )

    def list_devices(self):
        try:
            return _ok(devicectl.list_devices(runner=self._runner))
        except Exception as exc:
            return _fail(exc)

    def list_locations(self):
        try:
            records = self._store.list()
            return _ok([self._with_local_time(r) for r in records])
        except Exception as exc:
            return _fail(exc)

    def add_location(self, name, latitude, longitude):
        try:
            lat = _to_float(latitude, "Latitude")
            lon = _to_float(longitude, "Longitude")
            record = self._store.add(name, lat, lon)
            return _ok(self._with_local_time(record))
        except Exception as exc:
            return _fail(exc)

    def remove_location(self, location_id):
        try:
            self._store.remove(location_id)
            return _ok()
        except Exception as exc:
            return _fail(exc)

    def update_location(self, location_id, name, latitude, longitude):
        try:
            lat = _to_float(latitude, "Latitude")
            lon = _to_float(longitude, "Longitude")
            record = self._store.update(location_id, name, lat, lon)
            return _ok(self._with_local_time(record))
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
            self._city_run.stop()
            devicectl.set_location(
                udid, record["latitude"], record["longitude"], runner=self._runner
            )
            with self._position_lock:
                self._last_applied[udid] = (record["latitude"], record["longitude"])
                self._last_udid = udid
            return _ok({"name": record["name"]})
        except Exception as exc:
            return _fail(exc)

    def set_coordinates(self, udid, latitude, longitude):
        """Send a raw point - a map click or a search pick - to the device."""
        try:
            lat = _to_float(latitude, "Latitude")
            lon = _to_float(longitude, "Longitude")
            validate_coordinates(lat, lon)
            # A running movement simulation would overwrite the point the
            # user just chose; stop it before sending the new one.
            with self._position_lock:
                self._accept_sim_position = False
            self._city_run.stop()
            devicectl.set_location(
                udid, lat, lon, runner=self._runner
            )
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
            self._city_run.stop()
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

    def start_city_run(self, udid, speed_kmh, dest_latitude=None,
                       dest_longitude=None, loop=False):
        """Start the movement simulation from the last applied position.

        There is no start-from argument on purpose: devicectl cannot report
        the device's active simulation or real GPS position, so the only
        meaningful start is the position this app set last. With a
        destination, the run follows planned roads toward it and stops on
        arrival (or loops back to the start when loop is set).
        """
        with self._position_lock:
            last_applied = self._last_applied.get(udid)
        if last_applied is None:
            return _fail("No location set on the device. Set a location first.")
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
            latitude, longitude = last_applied
            with self._position_lock:
                self._accept_sim_position = True
            if dest is None and not loop:
                self._city_run.start(udid, latitude, longitude, speed)
            else:
                self._city_run.start(
                    udid, latitude, longitude, speed, dest=dest, loop=loop
                )
            return _ok(self._city_run.status())
        except Exception as exc:
            return _fail(exc)

    def pause_city_run(self):
        """Freeze the active run: position and elapsed time stop."""
        try:
            self._city_run.pause()
            return _ok(self._city_run.status())
        except Exception as exc:
            return _fail(exc)

    def resume_city_run(self):
        """Continue a paused run; paused time is not counted."""
        try:
            self._city_run.resume()
            return _ok(self._city_run.status())
        except Exception as exc:
            return _fail(exc)

    def set_city_run_speed(self, speed_kmh):
        """Change the run speed live; distance and elapsed time continue."""
        try:
            speed = _to_ranged_float(
                speed_kmh, "Speed (km/h)", SPEED_MIN_KMH, SPEED_MAX_KMH
            )
            self._city_run.set_speed(speed)
            return _ok(self._city_run.status())
        except Exception as exc:
            return _fail(exc)

    def stop_city_run(self):
        """Stop the active city run; keeps the last status visible."""
        try:
            self._city_run.stop()
            return _ok(self._city_run.status())
        except Exception as exc:
            return _fail(exc)

    def city_run_status(self):
        """Live status of the city run: positions, distance, time, error."""
        try:
            return _ok(self._city_run.status())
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
        """Bridge the city-run player to devicectl (used by the default run)."""
        devicectl.set_location(udid, latitude, longitude, runner=self._runner)
        # The simulation moved the device, so the app's record of the
        # last set position moves with it; the next run continues from
        # there instead of jumping back to its start. Ignore late updates
        # from a thread whose stop timed out or was superseded.
        with self._position_lock:
            if self._accept_sim_position and self._city_run.is_current_thread():
                self._last_applied[udid] = (latitude, longitude)

    def _find_location(self, location_id):
        for record in self._store.list():
            if record["id"] == location_id:
                return record
        raise StoreError(f"Location {location_id!r} not found.")

    def _with_local_time(self, record):
        tz_name = self._tz_lookup(record["latitude"], record["longitude"])
        info = timezones.local_time_info(tz_name, now=self._now())
        return {**record, **info}
