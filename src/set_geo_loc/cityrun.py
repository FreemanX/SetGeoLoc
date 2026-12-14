"""City-run player: moves a simulated GPS position as if a person were
running through a city.

Movement model: the run is a sequence of legs. With a route planner
injected, each leg follows a planned road polyline (see routing.py):
every step advances speed * STEP_SECONDS meters along the path, and
turns happen naturally at the waypoints. When no planner is injected,
or when planning a leg fails, the leg falls back to the "city-block
random walk": every step the runner advances STEP_SECONDS worth of
travel along a heading. The heading drifts by small random noise each
step, and every TURN_MIN_M..TURN_MAX_M meters a turn of a random
multiple of ~90 degrees (plus jitter) mimics a corner between city
blocks.

Position math uses the short-distance approximation on a sphere with
R = EARTH_RADIUS_M: dLat = d * cos(bearing) / R and
dLon = d * sin(bearing) / (R * cos(lat)), all in radians. The
approximation degrades near the poles (cos(lat) approaches 0) and over
transcontinental distances; a city run stays far inside both limits.

The devicectl set callable, the route planner, the random generator,
the sleep function and the clock are injectable, so tests run
deterministically, offline and instantly.
"""

import logging
import math
import random
import threading
import time

from .devicectl import DeviceCtlError

_LOGGER = logging.getLogger(__name__)

# A device connection can drop for a moment (locked screen, Wi-Fi blip);
# retry a push a couple of times before giving up on the whole run.
POSITION_PUSH_RETRIES = 2
POSITION_PUSH_RETRY_SECONDS = 2.0
CONNECTION_ERROR_MARKERS = ("remoteService", "remote process")
CONNECTION_HINT = (" The iPhone may be locked or asleep; keep it unlocked "
                   "and awake during a run.")

# A devicectl set takes about a second; the step interval must exceed it
# so the device is never asked to move while a previous set still runs.
STEP_SECONDS = 3.0

EARTH_RADIUS_M = 6371000.0
HEADING_NOISE_RAD = math.radians(3.0)
TURN_MIN_M = 200.0
TURN_MAX_M = 500.0
TURN_BASE_DEG = 90.0
TURN_JITTER_DEG = 15.0

# A fallback (free-wandering) leg lasts this long before the planner is
# asked again; keeps OSRM retries sequential and spaced out.
WANDER_LEG_M = 400.0

# Long enough for a stop request that arrives during a sleep, plus one
# devicectl set that is still in flight when the request is made.
JOIN_TIMEOUT_SECONDS = STEP_SECONDS + 5.0

# Sane running speeds; validated at the API edge (api.start_city_run).
SPEED_MIN_KMH = 0.5
SPEED_MAX_KMH = 40.0


def destination_point(latitude, longitude, bearing_rad, distance_m):
    """Destination given a start, a bearing and a distance.

    Short-distance approximation on a sphere; see the module docstring
    for its limits.
    """
    lat_rad = math.radians(latitude)
    new_lat = latitude + math.degrees(
        distance_m * math.cos(bearing_rad) / EARTH_RADIUS_M
    )
    cos_lat = max(math.cos(lat_rad), 1e-12)
    new_lon = longitude + math.degrees(
        distance_m * math.sin(bearing_rad) / (EARTH_RADIUS_M * cos_lat)
    )
    new_lat = max(-90.0, min(90.0, new_lat))
    if new_lon > 180.0 or new_lon < -180.0:
        new_lon = ((new_lon + 180.0) % 360.0) - 180.0
    return new_lat, new_lon


def haversine_m(point_a, point_b):
    """Great-circle distance in meters between two (lat, lon) points."""
    lat1, lon1 = math.radians(point_a[0]), math.radians(point_a[1])
    lat2, lon2 = math.radians(point_b[0]), math.radians(point_b[1])
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(min(1.0, h)))


class RoadPath:
    """A planned polyline to follow, with cumulative segment distances."""

    def __init__(self, points):
        self.points = list(points)
        self.cumulative = [0.0]
        for index in range(1, len(self.points)):
            step = haversine_m(self.points[index - 1], self.points[index])
            self.cumulative.append(self.cumulative[-1] + step)
        self.total_m = self.cumulative[-1]

    def point_at(self, distance_m):
        """Position at distance_m along the path.

        Linear interpolation within a segment; road segments are short,
        so the curvature error is negligible.
        """
        if distance_m <= 0.0:
            return self.points[0]
        if distance_m >= self.total_m:
            return self.points[-1]
        index = 1
        while self.cumulative[index] < distance_m:
            index += 1
        before, after = self.points[index - 1], self.points[index]
        span = self.cumulative[index] - self.cumulative[index - 1]
        t = (distance_m - self.cumulative[index - 1]) / span
        return (
            before[0] + (after[0] - before[0]) * t,
            before[1] + (after[1] - before[1]) * t,
        )


class CityRun:
    """Plays one city run at a time; start() replaces any active run."""

    def __init__(self, set_position, rng=None, sleep=time.sleep, clock=time.monotonic,
                 join_timeout=JOIN_TIMEOUT_SECONDS, plan_leg=None):
        self._set_position = set_position
        self._rng = rng if rng is not None else random.Random()
        self._sleep = sleep
        self._clock = clock
        self._join_timeout = join_timeout
        # Plans one leg at a time:
        # (latitude, longitude, rng, speed_kmh) -> a list of (lat, lon)
        # points, or None/empty when planning failed. None disables road
        # following entirely (offline and test use); the api wires the
        # OSRM planner for the real app.
        self._plan_leg = plan_leg
        self._lock = threading.Lock()
        self._thread = None
        self._stop_flag = None
        self._running = False
        self._start = None
        self._lat = None
        self._lon = None
        self._heading = 0.0
        self._speed_kmh = None
        self._distance_m = 0.0
        self._distance_since_turn = 0.0
        self._next_turn_m = 0.0
        self._started_at = None
        self._ended_at = None
        self._error = None
        # The active leg: a RoadPath when following a planned route, and
        # the distance travelled on it (None/0 before the first leg).
        self._path = None
        self._leg_total = None
        self._leg_traveled = 0.0

    def start(self, udid, latitude, longitude, speed_kmh):
        """Start a run from the given position; stops any active run."""
        self.stop()
        with self._lock:
            self._running = True
            self._error = None
            self._start = (latitude, longitude)
            self._lat = latitude
            self._lon = longitude
            self._speed_kmh = speed_kmh
            self._distance_m = 0.0
            self._distance_since_turn = 0.0
            self._heading = self._rng.uniform(0.0, 2.0 * math.pi)
            self._next_turn_m = self._rng.uniform(TURN_MIN_M, TURN_MAX_M)
            self._started_at = self._clock()
            self._ended_at = None
            self._path = None
            self._leg_total = None
            self._leg_traveled = 0.0
            self._stop_flag = threading.Event()
            thread = threading.Thread(
                target=self._run,
                args=(self._stop_flag, udid, latitude, longitude),
                daemon=True,
            )
            self._thread = thread
        thread.start()

    def request_stop(self):
        """Ask the active run to stop; returns without waiting."""
        with self._lock:
            flag = self._stop_flag
        if flag is not None:
            flag.set()

    def stop(self):
        """Stop the active run and wait for its thread to exit."""
        self.request_stop()
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout=self._join_timeout)

    def is_current_thread(self):
        """Return True if called from the active run's thread."""
        with self._lock:
            return self._thread is threading.current_thread()

    def status(self):
        """Snapshot of the run: positions, distance, elapsed time, error."""
        with self._lock:
            if self._started_at is None:
                elapsed = 0.0
            elif self._ended_at is not None:
                elapsed = self._ended_at - self._started_at
            else:
                elapsed = self._clock() - self._started_at
            started = self._start is not None
            return {
                "running": self._running,
                "start": (
                    {"lat": self._start[0], "lon": self._start[1]} if started else None
                ),
                "current": (
                    {"lat": self._lat, "lon": self._lon} if started else None
                ),
                "distance_m": self._distance_m,
                "elapsed_s": elapsed,
                "speed_kmh": self._speed_kmh,
                "following_roads": self._path is not None,
                "error": self._error,
            }

    def _run(self, stop_flag, udid, latitude, longitude):
        _LOGGER.info("city run started")
        try:
            self._run_steps(stop_flag, udid, latitude, longitude)
        except Exception as exc:
            # A bug in the step math must not leave the run marked active.
            self._finish(stop_flag, f"city run stopped unexpectedly: {exc}")

    def _run_steps(self, stop_flag, udid, latitude, longitude):
        try:
            if not self._push(stop_flag, udid, latitude, longitude):
                self._finish(stop_flag, None)
                return
        except Exception as exc:
            self._finish(stop_flag, str(exc))
            return
        if not stop_flag.is_set():
            self._begin_leg(stop_flag)
        while not stop_flag.is_set():
            self._sleep(STEP_SECONDS)
            if stop_flag.is_set():
                break
            step = self._advance(stop_flag)
            if step is None:
                # This run was replaced; its finish is a no-op (guarded).
                return
            position, leg_ended = step
            if leg_ended:
                self._begin_leg(stop_flag)
                if stop_flag.is_set():
                    break
            try:
                if not self._push(stop_flag, udid, position[0], position[1]):
                    self._finish(stop_flag, None)
                    return
            except Exception as exc:
                self._finish(stop_flag, str(exc))
                return
        self._finish(stop_flag, None)

    def _push(self, stop_flag, udid, latitude, longitude):
        """Send one position, retrying transient connection failures.

        Returns True if the position was pushed, False if stop_flag was
        already set before pushing.
        """
        for attempt in range(POSITION_PUSH_RETRIES + 1):
            if stop_flag.is_set():
                return False
            try:
                self._set_position(udid, latitude, longitude)
                return True
            except DeviceCtlError as exc:
                if attempt >= POSITION_PUSH_RETRIES or stop_flag.is_set():
                    raise
                _LOGGER.warning(
                    "position push failed (attempt %d of %d): %s",
                    attempt + 1, POSITION_PUSH_RETRIES + 1, exc)
                self._sleep(POSITION_PUSH_RETRY_SECONDS)
        return False

    def _begin_leg(self, stop_flag):
        """Plan and install the next leg from the current position.

        The plan call (network, up to the fetch timeout) runs without the
        lock so status() never blocks; the commit takes the lock and is
        ignored when a replacement run started meanwhile.
        """
        with self._lock:
            latitude, longitude = self._lat, self._lon
            speed = self._speed_kmh
        path = None
        if self._plan_leg is not None:
            points = self._plan_leg(latitude, longitude, self._rng, speed)
            if points:
                candidate = RoadPath(points)
                if candidate.total_m > 0.0:
                    path = candidate
        with self._lock:
            if self._stop_flag is not stop_flag:
                return
            self._path = path
            self._leg_traveled = 0.0
            self._leg_total = path.total_m if path is not None else WANDER_LEG_M

    def _advance(self, stop_flag):
        """Apply one step of the movement model.

        Returns ((lat, lon), leg_ended), or None when this run was
        replaced and must not move any more.
        """
        with self._lock:
            if self._stop_flag is not stop_flag:
                return None
            step_m = self._speed_kmh / 3.6 * STEP_SECONDS
            if self._path is not None:
                remaining = self._leg_total - self._leg_traveled
                if step_m < remaining:
                    self._leg_traveled += step_m
                    self._distance_m += step_m
                    position = self._path.point_at(self._leg_traveled)
                    leg_ended = False
                else:
                    # End of the leg: settle at the end point. The
                    # overshoot (at most one step, a few tens of meters)
                    # is discarded rather than carried over.
                    self._distance_m += max(remaining, 0.0)
                    position = self._path.points[-1]
                    leg_ended = True
                self._lat, self._lon = position
                return position, leg_ended
            # Free wandering: the original city-block model.
            self._distance_m += step_m
            self._distance_since_turn += step_m
            self._leg_traveled += step_m
            self._heading += self._rng.uniform(-HEADING_NOISE_RAD, HEADING_NOISE_RAD)
            if self._distance_since_turn >= self._next_turn_m:
                turn_deg = (
                    self._rng.randint(-1, 1) * TURN_BASE_DEG
                    + self._rng.uniform(-TURN_JITTER_DEG, TURN_JITTER_DEG)
                )
                self._heading += math.radians(turn_deg)
                self._distance_since_turn = 0.0
                self._next_turn_m = self._rng.uniform(TURN_MIN_M, TURN_MAX_M)
            position = destination_point(self._lat, self._lon, self._heading, step_m)
            self._lat, self._lon = position
            return position, self._leg_traveled >= self._leg_total

    def _finish(self, stop_flag, error):
        """Close out the run that owns stop_flag.

        A run whose stop() join timed out (a hung set call) may exit after
        a replacement run already started; its finish must be ignored so
        it cannot mark the active run stopped.
        """
        with self._lock:
            if self._stop_flag is not stop_flag:
                return
            self._running = False
            if error is not None:
                if any(marker in error for marker in CONNECTION_ERROR_MARKERS):
                    error = error + CONNECTION_HINT
                _LOGGER.error("city run stopped: %s", error)
            else:
                _LOGGER.info("city run stopped")
            self._error = error
            self._ended_at = self._clock()
