"""Timezone lookup and local-time math for saved locations.

The timezone is derived from coordinates on every read; it is never stored.
"""

import threading
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from timezonefinder import TimezoneFinder

_finder = None
_finder_lock = threading.Lock()


def default_now():
    """The current UTC moment; a seam for tests that need a fixed clock."""
    return datetime.now(timezone.utc)


def timezone_name(latitude, longitude):
    """Return the IANA timezone name at the coordinates, or None if unknown."""
    global _finder
    with _finder_lock:
        if _finder is None:
            _finder = TimezoneFinder()
        finder = _finder
    return finder.timezone_at(lat=latitude, lng=longitude)


def local_time_info(tz_name, now=None):
    """Return timezone name, UTC offset and local time for a saved location.

    The offset is fixed at the moment of the call; the frontend ticks the
    clock from it, so a DST transition during a session can leave the ticked
    clock off by an hour until the location list reloads and refreshes it.
    """
    if tz_name is None:
        return {
            "timezone": None,
            "utc_offset_minutes": None,
            "local_time": None,
        }
    if now is None:
        now = datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo(tz_name))
    return {
        "timezone": tz_name,
        "utc_offset_minutes": int(local.utcoffset().total_seconds() // 60),
        "local_time": local.strftime("%H:%M:%S"),
    }
