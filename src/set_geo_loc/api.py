"""pywebview js_api bridge: composes devicectl, the store and timezone lookup.

Every method returns ``{"ok": True, "data": ...}`` or ``{"ok": False,
"error": ...}`` so the frontend has a single result shape. The command
runner, store path, timezone lookup and clock are injectable for tests.
"""

import math

from . import devicectl, timezones
from .store import LocationStore, StoreError


def _ok(data=None):
    return {"ok": True, "data": data}


def _fail(error):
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


class Api:
    """Methods exposed to the frontend as ``pywebview.api.<method>(...)``."""

    def __init__(self, runner=None, store_path=None, tz_lookup=None, now=None):
        self._runner = runner
        self._store = LocationStore(store_path) if store_path else LocationStore()
        self._tz_lookup = tz_lookup or timezones.timezone_name
        self._now = now or timezones.default_now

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

    def set_location(self, udid, location_id):
        try:
            record = self._find_location(location_id)
            devicectl.set_location(
                udid, record["latitude"], record["longitude"], runner=self._runner
            )
            return _ok({"name": record["name"]})
        except Exception as exc:
            return _fail(exc)

    def clear_location(self, udid):
        try:
            devicectl.clear_location(udid, runner=self._runner)
            return _ok()
        except Exception as exc:
            return _fail(exc)

    def store_change_token(self):
        """A token that changes when the locations file changes on disk."""
        try:
            return _ok(self._store.change_token())
        except Exception as exc:
            return _fail(exc)

    def _find_location(self, location_id):
        for record in self._store.list():
            if record["id"] == location_id:
                return record
        raise StoreError(f"Location {location_id!r} not found.")

    def _with_local_time(self, record):
        tz_name = self._tz_lookup(record["latitude"], record["longitude"])
        info = timezones.local_time_info(tz_name, now=self._now())
        return {**record, **info}
