"""Movement simulation player: moves a simulated GPS position as if a person were
running through a city.

Movement model: the run is a sequence of legs. With a route planner
injected, each leg follows a planned road polyline (see routing.py):
every step advances speed * step interval meters along the path, and
turns happen naturally at the waypoints. When no planner is injected,
or when planning a leg fails, the leg falls back to the "city-block
random walk": every step the runner advances the step interval's worth
of travel along a heading. The heading drifts by small random noise each
step, and every TURN_MIN_M..TURN_MAX_M meters a turn of a random
multiple of ~90 degrees (plus jitter) mimics a corner between city
blocks.

Position math uses the short-distance approximation on a sphere with
R = EARTH_RADIUS_M: dLat = d * cos(bearing) / R and
dLon = d * sin(bearing) / (R * cos(lat)), all in radians. The
approximation degrades near the poles (cos(lat) approaches 0) and over
transcontinental distances; a movement simulation stays far inside both limits.

The devicectl set callable, the route planner, the random generator,
the sleep function, the clock and the status listener are injectable,
so tests run deterministically, offline and instantly.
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

# A devicectl set takes about a second; the default step interval must
# exceed it so the device is never asked to move while a previous set
# still runs. STEP_SECONDS is the default; a run may set any interval in
# [STEP_MIN_SECONDS, STEP_MAX_SECONDS] instead.
STEP_SECONDS = 3.0
STEP_MIN_SECONDS = 1.0
STEP_MAX_SECONDS = 10.0

EARTH_RADIUS_M = 6371000.0
HEADING_NOISE_RAD = math.radians(3.0)
TURN_MIN_M = 200.0
TURN_MAX_M = 500.0
TURN_BASE_DEG = 90.0
TURN_JITTER_DEG = 15.0

# A fallback (free-wandering) leg lasts this long before the planner is
# asked again; keeps OSRM retries sequential and spaced out.
WANDER_LEG_M = 400.0

# A run that reaches its destination within this radius counts as
# arrived: the last planned point can snap to the roadside, and the
# straight-line fallback settles exactly on the target.
ARRIVAL_RADIUS_M = 25.0

# While paused, the step loop re-checks the paused flag this often.
PAUSE_POLL_SECONDS = 0.1

# Long enough for a stop request that arrives during a sleep, plus one
# devicectl set that is still in flight when the request is made.
JOIN_TIMEOUT_SECONDS = STEP_SECONDS + 5.0

# Sane running speeds; validated at the API edge (api.start_movement_simulation).
SPEED_MIN_KMH = 0.5
SPEED_MAX_KMH = 160.0

# Pre-fetch lead time: when the remaining distance on the current leg
# drops below this many seconds of travel, the next leg is planned in
# a background thread so _begin_leg does not stall on OSRM latency.
PREFETCH_LEAD_SECONDS = 15

# Smooth snap-in: when the planned leg starts more than this far from
# the device's current position, the current position is prepended so
# the device interpolates smoothly onto the road instead of jumping.
SNAP_IN_THRESHOLD_M = 1.0
# A plan starting farther than this from the device is not snapped in:
# it is a genuine route start, followed as planned.
SNAP_IN_MAX_M = 100.0

# Natural motion: per-step speed variation and brief pauses at turns.
NATURAL_SPEED_VARIATION = 0.15  # +/-15%
NATURAL_TURN_THRESHOLD_DEG = 45.0
NATURAL_PAUSE_MIN_STEPS = 1
NATURAL_PAUSE_MAX_STEPS = 2

# Stationary drift: the device wanders within this range of the start.
STATIONARY_DRIFT_MIN_M = 5.0
STATIONARY_DRIFT_MAX_M = 15.0
STATIONARY_DRIFT_STEP_M = 1.5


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


def bearing_rad(point_a, point_b):
    """Initial bearing from point_a to point_b, in radians (0 = north)."""
    lat1, lon1 = math.radians(point_a[0]), math.radians(point_a[1])
    lat2, lon2 = math.radians(point_b[0]), math.radians(point_b[1])
    d_lon = lon2 - lon1
    x = math.sin(d_lon) * math.cos(lat2)
    y = (
        math.cos(lat1) * math.sin(lat2)
        - math.sin(lat1) * math.cos(lat2) * math.cos(d_lon)
    )
    return math.atan2(x, y)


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


class MovementSimulation:
    """Plays one movement simulation at a time; start() replaces any active run."""

    def __init__(self, set_position, rng=None, sleep=time.sleep, clock=time.monotonic,
                 join_timeout=JOIN_TIMEOUT_SECONDS, plan_leg=None, plan_dest=None,
                 cancel_position=None, on_status=None):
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
        # Destination runs plan toward a fixed point instead:
        # (latitude, longitude, dest_lat, dest_lon, speed_kmh) -> a list
        # of (lat, lon) points, or None/empty when planning failed (the
        # leg then moves toward the target in a straight line).
        self._plan_dest = plan_dest
        # Cancels an in-flight devicectl call when a stop is requested
        # (the api wires devicectl.cancel_active); None keeps the old
        # behaviour of waiting out the join timeout.
        self._cancel_position = cancel_position
        # Called (with no arguments) whenever the run status may have
        # changed; the api wires it to push the new status to the
        # frontend. None keeps the polling-only behaviour.
        self._on_status = on_status
        self._lock = threading.Lock()
        self._thread = None
        self._stop_flag = None
        self._running = False
        self._start = None
        self._lat = None
        self._lon = None
        self._heading = 0.0
        self._speed_kmh = None
        # The run's step interval (default STEP_SECONDS) and the udid it
        # is moving, reported by status() so a client can tell which
        # device an active simulation belongs to.
        self._step_seconds = STEP_SECONDS
        self._udid = None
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
        # Route mode: the ordered waypoints the run visits (the target
        # it heads for right now is _target), plus the pause
        # bookkeeping (elapsed time excludes paused stretches).
        self._waypoints = []
        self._waypoint_index = 0
        # The route index a run began on: normally 0, but 1 when the
        # device had no position and the route's first waypoint became
        # the start. A looping run returns here instead of always to 0,
        # so the first stop is not walked twice.
        self._start_waypoint_index = 0
        # True while a looping run heads back to its start point; the
        # route restarts from its first waypoint once it gets there.
        self._returning = False
        self._loop = False
        self._target = None
        self._paused = False
        self._pause_started = None
        self._pause_offset = 0.0
        # Background leg pre-fetching: a daemon thread plans the next
        # leg while the current one is nearly done, so _begin_leg can
        # commit the plan without stalling on OSRM latency. Stored
        # results carry (stop_flag, leg_id, points) and are consumed
        # only when the run and the leg id still match.
        self._prefetch_lock = threading.Lock()
        self._prefetch_result = None
        self._prefetch_thread = None
        self._leg_counter = 0
        # The prefetch draws from its own RNG so it never races the
        # step loop's self._rng.
        self._prefetch_rng = random.Random()
        # Natural motion: per-step speed variation and brief pauses at
        # sharp turns; off by default.
        self._natural_motion = False
        self._skip_steps_remaining = 0
        self._prev_bearing = None
        # Stationary drift: the device wanders within a few meters of
        # the drift anchor instead of following a route; off by default.
        self._stationary_drift = False
        self._drift_origin = None
        # GPX mode: the run follows an imported polyline (no planner).
        self._gpx_mode = False
        self._gpx_points = None

    def start(self, udid, latitude, longitude, speed_kmh, dest=None, loop=False,
              natural_motion=False, stationary_drift=False, gpx_points=None,
              waypoints=None, step_seconds=None, start_waypoint_index=0):
        """Start a run from the given position; stops any active run.

        With waypoints (a list of (lat, lon)), the run follows planned
        road legs through them in order (straight-line fallback when
        planning fails) and keeps moving freely once the last one is
        reached, or walks the route again when loop is set. A dest is a
        route of one. Without either, the run wanders as before.

        natural_motion adds per-step speed variation and brief pauses
        at sharp turns. stationary_drift keeps the device wandering
        within a few meters of the start instead of moving. gpx_points
        (a list of (lat, lon)) replaces planning entirely: the run
        follows the imported polyline, stops at its last point, or
        restarts it when loop is set.

        step_seconds overrides the step interval for this run; None uses
        STEP_SECONDS. It must lie within [STEP_MIN_SECONDS,
        STEP_MAX_SECONDS].

        start_waypoint_index is the route index the run begins on: 1 when
        the device had no position and the route's first waypoint became
        the start. The whole route is still reported, so the markers keep
        their original 1-based numbers.
        """
        if step_seconds is None:
            step_seconds = STEP_SECONDS
        elif not STEP_MIN_SECONDS <= step_seconds <= STEP_MAX_SECONDS:
            raise ValueError(
                "Step interval must be between "
                f"{STEP_MIN_SECONDS} and {STEP_MAX_SECONDS} seconds."
            )
        gpx_path = None
        gpx_list = None
        if gpx_points:
            gpx_list = [tuple(point) for point in gpx_points]
            gpx_path = RoadPath(gpx_list)
            if gpx_path.total_m <= 0.0:
                raise ValueError("GPX route has no length.")
        route = self._route(waypoints, dest)
        if route and (
            not isinstance(start_waypoint_index, int)
            or not 0 <= start_waypoint_index < len(route)
        ):
            raise ValueError("Invalid start waypoint index.")
        self.stop()
        with self._lock:
            self._running = True
            self._error = None
            self._start = (latitude, longitude)
            self._lat = latitude
            self._lon = longitude
            self._speed_kmh = speed_kmh
            self._step_seconds = step_seconds
            self._udid = udid
            self._distance_m = 0.0
            self._distance_since_turn = 0.0
            self._heading = self._rng.uniform(0.0, 2.0 * math.pi)
            self._next_turn_m = self._rng.uniform(TURN_MIN_M, TURN_MAX_M)
            self._started_at = self._clock()
            self._ended_at = None
            self._path = None
            self._leg_total = None
            self._leg_traveled = 0.0
            self._waypoints = route
            if self._waypoints:
                self._waypoint_index = start_waypoint_index
                self._start_waypoint_index = start_waypoint_index
                self._target = self._waypoints[self._waypoint_index]
            else:
                self._waypoint_index = 0
                self._start_waypoint_index = 0
                self._target = None
            self._returning = False
            self._loop = bool(loop)
            self._paused = False
            self._pause_started = None
            self._pause_offset = 0.0
            self._natural_motion = bool(natural_motion)
            self._skip_steps_remaining = 0
            self._prev_bearing = None
            self._stationary_drift = bool(stationary_drift)
            self._drift_origin = self._start
            self._prefetch_result = None
            self._prefetch_thread = None
            self._leg_counter = 0
            self._gpx_mode = gpx_path is not None
            self._gpx_points = gpx_list
            if gpx_path is not None:
                # GPX mode: the imported polyline is installed as the
                # first leg; the planner is never called.
                self._path = gpx_path
                self._leg_total = gpx_path.total_m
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
        if flag is None:
            return
        flag.set()
        # Set the flag first so an in-flight push ends as a clean stop,
        # then cancel the devicectl call so stop() is not stuck waiting
        # on the command timeout.
        if self._cancel_position is not None:
            self._cancel_position()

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

    def pause(self):
        """Freeze the active run: no movement, elapsed time stops."""
        with self._lock:
            if not (self._running and not self._paused):
                return
            self._paused = True
            self._pause_started = self._clock()
        self._notify_status()

    def resume(self):
        """Continue a paused run; paused time is excluded from elapsed."""
        with self._lock:
            if not self._paused:
                return
            self._pause_offset += self._clock() - self._pause_started
            self._paused = False
            self._pause_started = None
        self._notify_status()

    def set_speed(self, speed_kmh):
        """Change the run speed live; distance and elapsed time continue."""
        if not SPEED_MIN_KMH <= speed_kmh <= SPEED_MAX_KMH:
            raise ValueError(
                f"Speed must be between {SPEED_MIN_KMH} and {SPEED_MAX_KMH} km/h."
            )
        with self._lock:
            self._speed_kmh = speed_kmh
        self._notify_status()

    def set_step_seconds(self, seconds):
        """Change the run's step interval live; it applies from the next step."""
        if not STEP_MIN_SECONDS <= seconds <= STEP_MAX_SECONDS:
            raise ValueError(
                "Step interval must be between "
                f"{STEP_MIN_SECONDS} and {STEP_MAX_SECONDS} seconds."
            )
        with self._lock:
            self._step_seconds = seconds
        self._notify_status()

    def set_waypoints(self, waypoints):
        """Replace the run's route live and replan the active leg.

        The new waypoints start at the device's current position; an
        empty list drops the route and lets the run wander.
        """
        route = self._route(waypoints, None)
        with self._lock:
            self._waypoints = route
            self._waypoint_index = 0
            self._start_waypoint_index = 0
            self._returning = False
            self._target = route[0] if route else None
            if route:
                self._gpx_mode = False
                self._gpx_points = None
            stop_flag = self._stop_flag if self._running else None
        with self._prefetch_lock:
            self._prefetch_result = None
        if stop_flag is not None:
            self._begin_leg(stop_flag)
        self._notify_status()

    def set_destination(self, dest):
        """Set or clear a single destination live."""
        self.set_waypoints([dest] if dest else [])

    def clear_gpx(self):
        """Drop an imported GPX route and replan the active leg.

        The run keeps its waypoints and falls back to planned roads,
        or wanders freely when it has none.
        """
        with self._lock:
            self._gpx_mode = False
            self._gpx_points = None
            stop_flag = self._stop_flag if self._running else None
        with self._prefetch_lock:
            self._prefetch_result = None
        if stop_flag is not None:
            self._begin_leg(stop_flag)
        self._notify_status()

    @staticmethod
    def _route(waypoints, dest):
        """Normalize start() route arguments into a list of (lat, lon).

        waypoints wins; a dest alone is a route of one; neither is an
        empty route.
        """
        if waypoints:
            return [tuple(point) for point in waypoints]
        if dest:
            return [tuple(dest)]
        return []

    def set_loop(self, loop):
        """Toggle loop-back mode live."""
        with self._lock:
            self._loop = bool(loop)
        with self._prefetch_lock:
            self._prefetch_result = None
        self._notify_status()

    def set_natural_motion(self, enabled):
        """Toggle natural speed variation and turn pauses live."""
        with self._lock:
            self._natural_motion = bool(enabled)
            if not self._natural_motion:
                self._skip_steps_remaining = 0
                self._prev_bearing = None
        self._notify_status()

    def set_stationary_drift(self, enabled):
        """Toggle stationary GPS drift live."""
        enabled = bool(enabled)
        with self._lock:
            was_drift = self._stationary_drift
            self._stationary_drift = enabled
            stop_flag = self._stop_flag if self._running else None
            if enabled and not was_drift:
                if self._lat is not None and self._lon is not None:
                    self._drift_origin = (self._lat, self._lon)
                self._path = None
                self._leg_traveled = 0.0
                self._leg_total = None
        with self._prefetch_lock:
            self._prefetch_result = None
        if not enabled and was_drift and stop_flag is not None:
            self._begin_leg(stop_flag)
        self._notify_status()

    def replan(self):
        """Replan the active leg (e.g. after switching routing server)."""
        with self._lock:
            stop_flag = (
                self._stop_flag
                if self._running and not self._stationary_drift and not self._gpx_mode
                else None
            )
        with self._prefetch_lock:
            self._prefetch_result = None
        if stop_flag is not None:
            self._begin_leg(stop_flag)
        self._notify_status()

    def status(self):
        """Snapshot of the run: positions, distance, elapsed time, error."""
        with self._lock:
            if self._started_at is None:
                elapsed = 0.0
            elif self._ended_at is not None:
                elapsed = self._ended_at - self._started_at - self._pause_offset
            elif self._paused:
                elapsed = self._pause_started - self._started_at - self._pause_offset
            else:
                elapsed = self._clock() - self._started_at - self._pause_offset
            started = self._start is not None
            remaining_m = self._remaining_distance_m()
            eta_s = (
                remaining_m / (self._speed_kmh / 3.6)
                if (remaining_m is not None and self._speed_kmh
                    and self._speed_kmh > 0)
                else None
            )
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
                "paused": self._paused,
                "planned_path": self._planned_path(),
                "destination": (
                    {"lat": self._target[0], "lon": self._target[1]}
                    if self._target is not None
                    else None
                ),
                "waypoints": [
                    {"lat": point[0], "lon": point[1]}
                    for point in self._remaining_waypoints()
                ],
                "route_waypoints": [
                    {"lat": point[0], "lon": point[1]}
                    for point in self._waypoints
                ],
                "route_index": (
                    (-1 if self._returning else self._waypoint_index)
                    if (self._running and self._waypoints)
                    else None
                ),
                "error": self._error,
                "udid": self._udid if self._running else None,
                "step_seconds": self._step_seconds,
                "remaining_m": remaining_m,
                "eta_s": eta_s,
            }

    def _remaining_distance_m(self):
        """Meters still to travel on the active run, or None.

        The run's lock is held by the caller. None means the distance is
        unknown or meaningless: not running, stationary drift, or free
        wandering with no target. A GPX run reports the rest of its
        polyline; a routed run adds the straight-line legs between the
        remaining waypoints after the current target. A looping run on
        its way back to the start has no more waypoints to chain.
        """
        if not self._running or self._stationary_drift:
            return None
        if self._gpx_mode and self._path is not None:
            return max(0.0, self._leg_total - self._leg_traveled)
        if self._target is None:
            return None
        if self._path is not None:
            remaining = max(0.0, self._leg_total - self._leg_traveled)
        else:
            remaining = haversine_m((self._lat, self._lon), self._target)
        if not self._returning:
            points = [self._target] + list(self._waypoints[self._waypoint_index + 1:])
            for before, after in zip(points, points[1:]):
                remaining += haversine_m(before, after)
        return remaining

    def _remaining_waypoints(self):
        """The run's waypoints still ahead, in order.

        The run's lock is held by the caller. A looping run heading
        back to its start point reports the whole route again, because
        the route restarts from its first waypoint once it arrives.
        """
        if self._returning:
            return self._waypoints
        return self._waypoints[self._waypoint_index:]

    def _notify_status(self):
        """Tell the status listener that the run status may have changed.

        Runs outside self._lock so the listener can call status() (which
        takes the lock) without deadlocking, and swallows any listener
        exception so a broken listener never crashes the simulation
        thread.
        """
        if self._on_status is None:
            return
        try:
            self._on_status()
        except Exception:
            _LOGGER.warning("movement status listener failed", exc_info=True)

    def _planned_path(self):
        """The planned route still ahead, as [[lat, lon], ...].

        Empty while wandering: only a following leg has a planned path.
        The list starts at the position the device is at now, so the
        map can draw the route ahead of the device marker.
        """
        if self._path is None or not self._running:
            return []
        traveled = self._leg_traveled
        index = 0
        while (index + 1 < len(self._path.points)
               and self._path.cumulative[index + 1] < traveled):
            index += 1
        ahead = [list(self._path.point_at(traveled))]
        ahead.extend(list(point) for point in self._path.points[index + 1:])
        return ahead

    def _run(self, stop_flag, udid, latitude, longitude):
        _LOGGER.info("movement simulation started")
        try:
            self._run_steps(stop_flag, udid, latitude, longitude)
        except Exception as exc:
            # A bug in the step math must not leave the run marked active.
            self._finish(stop_flag, f"movement simulation stopped unexpectedly: {exc}")

    def _run_steps(self, stop_flag, udid, latitude, longitude):
        try:
            if not self._push(stop_flag, udid, latitude, longitude):
                self._finish(stop_flag, None)
                return
        except Exception as exc:
            self._finish(stop_flag, str(exc))
            return
        self._notify_status()
        if not stop_flag.is_set():
            self._begin_leg(stop_flag)
        while not stop_flag.is_set():
            with self._lock:
                step_seconds = self._step_seconds
            self._sleep(step_seconds)
            self._wait_while_paused(stop_flag)
            if stop_flag.is_set():
                break
            step = self._advance(stop_flag)
            if step is None:
                # This run was replaced; its finish is a no-op (guarded).
                return
            position, leg_ended = step
            arrived = False
            if leg_ended:
                arrived = self._handle_leg_end(stop_flag, position) == "finished"
                if not arrived:
                    self._begin_leg(stop_flag)
                    if stop_flag.is_set():
                        break
            else:
                # Plan the next leg in the background while the current
                # one is nearly done, so _begin_leg never waits on it.
                self._maybe_prefetch(stop_flag)
            try:
                if not self._push(stop_flag, udid, position[0], position[1]):
                    self._finish(stop_flag, None)
                    return
            except Exception as exc:
                self._finish(stop_flag, str(exc))
                return
            self._notify_status()
            if arrived:
                # The destination position was pushed above; the loop
                # exits and _finish closes the run cleanly (no error).
                break
        self._finish(stop_flag, None)

    def _wait_while_paused(self, stop_flag):
        """Block the step loop while the run is paused."""
        with self._lock:
            paused = self._paused
        while paused and not stop_flag.is_set():
            self._sleep(PAUSE_POLL_SECONDS)
            with self._lock:
                paused = self._paused

    def _handle_leg_end(self, stop_flag, position):
        """Decide what a finished leg means for the run.

        Returns "finished" when the run should stop cleanly, or
        "continue" to plan the next leg.
        """
        with self._lock:
            if self._gpx_mode:
                # GPX mode: the imported polyline has no waypoints;
                # a finished route loops or ends the run.
                if self._loop:
                    return "continue"
                _LOGGER.info("gpx route finished")
                return "finished"
            target = self._target
            if target is None or haversine_m(position, target) > ARRIVAL_RADIUS_M:
                return "continue"
            self._advance_waypoint()
            return "continue"

    def _advance_waypoint(self):
        """Point the run at its next target after reaching this one.

        The run's lock is held by the caller. A looping run walks the
        waypoints, then the start point, then the waypoints again; a
        run without loop drops its route and wanders on instead.
        """
        if self._returning:
            self._returning = False
            if not self._loop:
                # Loop was switched off on the way back: the route is
                # over and the run wanders.
                self._end_route()
                return
            self._waypoint_index = self._start_waypoint_index
            self._target = self._waypoints[self._waypoint_index]
            return
        index = self._waypoint_index + 1
        if index < len(self._waypoints):
            self._waypoint_index = index
            self._target = self._waypoints[index]
            return
        if self._loop:
            # Loop back to the run's start point; the route restarts
            # from its first waypoint once the device gets there.
            self._returning = True
            self._target = self._start
            return
        _LOGGER.info("route finished; continuing to a new destination")
        self._end_route()

    def _end_route(self):
        """Drop the run's route so the device keeps moving freely.

        The run's lock is held by the caller.
        """
        self._waypoints = []
        self._waypoint_index = 0
        self._returning = False
        self._target = None

    def _next_target(self):
        """The target of the leg after the current one, or None.

        The run's lock is held by the caller. None means the route
        ends here, so there is no next leg to plan.
        """
        if self._returning:
            return self._waypoints[self._start_waypoint_index]
        index = self._waypoint_index + 1
        if index < len(self._waypoints):
            return self._waypoints[index]
        if self._loop:
            return self._start
        return None

    def _push(self, stop_flag, udid, latitude, longitude):
        """Send one position, retrying transient connection failures.

        Returns True if the position was pushed, False if the run stopped
        (before the push, or when the stop path cancelled it).
        """
        for attempt in range(POSITION_PUSH_RETRIES + 1):
            if stop_flag.is_set():
                return False
            try:
                self._set_position(udid, latitude, longitude)
                return True
            except DeviceCtlError as exc:
                if stop_flag.is_set():
                    # The stop path cancelled this push: a clean stop,
                    # not an error to record.
                    return False
                if attempt >= POSITION_PUSH_RETRIES:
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
        ignored when a replacement run started meanwhile. A matching
        background pre-fetch result is used when one is available, so
        the leg starts without waiting on the network.
        """
        with self._lock:
            if self._stop_flag is not stop_flag:
                return
            if self._gpx_mode:
                # GPX mode: start() installed the imported polyline;
                # a finished lap simply restarts it.
                self._leg_traveled = 0.0
                return
            if self._stationary_drift:
                # Stationary drift: the device wanders around the start
                # point; no route is followed, so nothing is planned.
                self._path = None
                self._leg_traveled = 0.0
                self._leg_total = None
                return
            self._leg_counter += 1
            current_leg = self._leg_counter
            latitude, longitude = self._lat, self._lon
            speed = self._speed_kmh
            target = self._target
        points = self._take_prefetched(stop_flag, current_leg)
        if points is None:
            if target is not None:
                # Destination mode: plan a road route toward the target; a
                # planning failure falls back to the straight-line leg.
                if self._plan_dest is not None:
                    points = self._plan_dest(
                        latitude, longitude, target[0], target[1], speed
                    )
            elif self._plan_leg is not None:
                points = self._plan_leg(latitude, longitude, self._rng, speed)
        path = None
        if points:
            # Smooth snap-in: when the plan starts a short distance from
            # the device (GPS vs road-network offset), prepend the
            # current position so the move onto the road is a smooth
            # interpolation. A plan starting farther away is a genuine
            # route start, followed as planned.
            offset = haversine_m((latitude, longitude), points[0])
            if SNAP_IN_THRESHOLD_M < offset <= SNAP_IN_MAX_M:
                points = [(latitude, longitude)] + list(points)
            candidate = RoadPath(points)
            if candidate.total_m > 0.0:
                path = candidate
        with self._lock:
            if self._stop_flag is not stop_flag:
                return
            self._path = path
            self._leg_traveled = 0.0
            self._leg_total = path.total_m if path is not None else WANDER_LEG_M

    def _maybe_prefetch(self, stop_flag):
        """Start a background plan of the next leg when it is due.

        While a planned leg is active, once the remaining distance
        drops below PREFETCH_LEAD_SECONDS of travel, the next leg is
        planned in a daemon thread so _begin_leg can use the result
        without stalling on the step loop. A leg no longer than the
        lead window is planned synchronously instead: there is no lead
        time to hide. A routed leg is prefetched toward the route's
        next target, and a route that ends here is never prefetched.
        At most one prefetch runs at a time; its result is only
        consumed when the run and the leg id still match.
        """
        with self._lock:
            if self._stop_flag is not stop_flag:
                return
            if self._path is None or self._gpx_mode:
                return
            remaining = self._leg_total - self._leg_traveled
            step_m = self._speed_kmh / 3.6 * self._step_seconds
            # A leg no longer than the lead window is planned
            # synchronously; there is no lead time to hide.
            if self._leg_total <= PREFETCH_LEAD_SECONDS * step_m:
                return
            latitude, longitude = self._lat, self._lon
            speed = self._speed_kmh
            target = self._target
            next_target = self._next_target()
            leg_id = self._leg_counter + 1
        if target is None:
            # Wandering: the next leg starts wherever this one ends.
            plan_from = (latitude, longitude)
            plan_to = None
        elif next_target is None:
            # The route ends here: no next leg exists to pre-fetch.
            return
        else:
            # The next leg runs from this one's target on to the next.
            plan_from = target
            plan_to = next_target
        if step_m <= 0.0 or remaining >= PREFETCH_LEAD_SECONDS * step_m:
            return
        if plan_to is not None:
            if self._plan_dest is None:
                return
        elif self._plan_leg is None:
            return
        with self._prefetch_lock:
            if self._prefetch_result is not None:
                # The next leg is already planned (stored result); the
                # remaining steps would only re-plan the same leg.
                return
            thread = self._prefetch_thread
            if thread is not None and thread.is_alive():
                return
            self._prefetch_thread = threading.Thread(
                target=self._do_prefetch,
                args=(stop_flag, leg_id, plan_from[0], plan_from[1],
                      speed, plan_to),
                daemon=True,
            )
        self._prefetch_thread.start()

    def _do_prefetch(self, stop_flag, leg_id, latitude, longitude, speed, target):
        """Plan the next leg off the step loop's thread.

        The plan runs with the prefetch RNG, never the step loop's
        self._rng, and is stored only while this run is still active;
        a stale result is dropped instead of leaking into a new leg.
        """
        points = None
        try:
            if target is not None:
                if self._plan_dest is not None:
                    points = self._plan_dest(
                        latitude, longitude, target[0], target[1], speed
                    )
            elif self._plan_leg is not None:
                points = self._plan_leg(
                    latitude, longitude, self._prefetch_rng, speed
                )
        except Exception:
            _LOGGER.warning("leg pre-fetch failed", exc_info=True)
            points = None
        if points is None or stop_flag.is_set():
            return
        with self._lock:
            if self._stop_flag is not stop_flag:
                return
        with self._prefetch_lock:
            self._prefetch_result = (stop_flag, leg_id, points)

    def _take_prefetched(self, stop_flag, leg_id):
        """Consume the pre-fetch result for this leg, if it matches.

        A result for another leg or an earlier run is stale and is
        dropped; the slot is cleared either way.
        """
        with self._prefetch_lock:
            result = self._prefetch_result
            if result is None:
                return None
            self._prefetch_result = None
            flag, stored_leg, points = result
            if flag is not stop_flag or stored_leg != leg_id:
                return None
            return points

    def _advance(self, stop_flag):
        """Apply one step of the movement model.

        Returns ((lat, lon), leg_ended), or None when this run was
        replaced and must not move any more.
        """
        with self._lock:
            if self._stop_flag is not stop_flag:
                return None
            if self._stationary_drift:
                # Stationary drift: the device wanders around the start
                # point; no route is followed and no planner is called.
                return self._drift_step(), False
            if self._natural_motion and self._skip_steps_remaining > 0:
                # Paused at a sharp turn: hold position this step.
                self._skip_steps_remaining -= 1
                return (self._lat, self._lon), False
            step_m = self._speed_kmh / 3.6 * self._step_seconds
            if self._natural_motion:
                # Natural motion: human pacing varies from step to step.
                step_m *= self._rng.uniform(
                    1.0 - NATURAL_SPEED_VARIATION,
                    1.0 + NATURAL_SPEED_VARIATION,
                )
            if self._path is not None:
                previous = (self._lat, self._lon)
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
                if self._natural_motion and not leg_ended:
                    self._natural_turn(previous, position)
                return position, leg_ended
            previous = (self._lat, self._lon)
            if self._target is not None:
                # Straight-line fallback toward the target: the planner
                # failed, so cross the city blocks directly. Arrival at
                # the target ends the leg.
                remaining = haversine_m((self._lat, self._lon), self._target)
                if step_m >= remaining:
                    position = self._target
                    self._lat, self._lon = position
                    self._distance_m += remaining
                    return position, True
                heading = bearing_rad((self._lat, self._lon), self._target)
                heading += self._rng.uniform(-HEADING_NOISE_RAD, HEADING_NOISE_RAD)
                position = destination_point(self._lat, self._lon, heading, step_m)
                self._lat, self._lon = position
                self._distance_m += step_m
                if self._natural_motion:
                    self._natural_turn(previous, position)
                return position, False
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
            if self._natural_motion:
                self._natural_turn(previous, position)
            return position, self._leg_traveled >= self._leg_total

    def _natural_turn(self, previous, position):
        """Natural motion: schedule a pause after a sharp heading change.

        A change of more than NATURAL_TURN_THRESHOLD_DEG between two
        consecutive steps schedules a 1..2 step pause, as a runner does
        at a corner or a traffic light.
        """
        heading = bearing_rad(previous, position)
        prev = self._prev_bearing
        self._prev_bearing = heading
        if prev is None:
            return
        delta = math.degrees(abs(
            (heading - prev + math.pi) % (2.0 * math.pi) - math.pi))
        if delta > NATURAL_TURN_THRESHOLD_DEG:
            self._skip_steps_remaining = self._rng.randint(
                NATURAL_PAUSE_MIN_STEPS, NATURAL_PAUSE_MAX_STEPS)

    def _drift_step(self):
        """One stationary drift step around the start point.

        The wander stays inside the drift band: past the outer bound it
        steers back toward the start, inside it takes a random heading.
        """
        anchor = self._drift_origin or self._start
        current = (self._lat, self._lon)
        offset = haversine_m(anchor, current)
        if offset > STATIONARY_DRIFT_MAX_M:
            heading = bearing_rad(current, anchor)
        else:
            heading = self._rng.uniform(0.0, 2.0 * math.pi)
        position = destination_point(
            self._lat, self._lon, heading, STATIONARY_DRIFT_STEP_M)
        self._lat, self._lon = position
        self._distance_m += STATIONARY_DRIFT_STEP_M
        return position

    def _finish(self, stop_flag, error):
        """Close out the run that owns stop_flag.

        A run whose stop() join timed out (a hung set call) may exit after
        a replacement run already started; its finish must be ignored so
        it cannot mark the active run stopped.
        """
        with self._lock:
            if self._stop_flag is not stop_flag:
                return
            now = self._clock()
            if self._paused:
                self._pause_offset += now - self._pause_started
                self._paused = False
                self._pause_started = None
            self._running = False
            if error is not None:
                if any(marker in error for marker in CONNECTION_ERROR_MARKERS):
                    error = error + CONNECTION_HINT
                _LOGGER.error("movement simulation stopped: %s", error)
            else:
                _LOGGER.info("movement simulation stopped")
            self._error = error
            self._ended_at = now
        self._notify_status()
