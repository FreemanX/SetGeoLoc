"""City-run player: moves a simulated GPS position as if a person were
running through a city.

Movement model ("city-block random walk"): every step the runner advances
STEP_SECONDS worth of travel along a heading. The heading drifts by small
random noise each step, and every TURN_MIN_M..TURN_MAX_M meters a turn of
a random multiple of ~90 degrees (plus jitter) mimics a corner between
city blocks.

Position math uses the short-distance approximation on a sphere with
R = EARTH_RADIUS_M: dLat = d * cos(bearing) / R and
dLon = d * sin(bearing) / (R * cos(lat)), all in radians. The
approximation degrades near the poles (cos(lat) approaches 0) and over
transcontinental distances; a city run stays far inside both limits.

The devicectl set callable, the random generator, the sleep function and
the clock are injectable, so tests run deterministically and instantly.
"""

import math
import random
import threading
import time

# A devicectl set takes about a second; the step interval must exceed it
# so the device is never asked to move while a previous set still runs.
STEP_SECONDS = 3.0

EARTH_RADIUS_M = 6371000.0
HEADING_NOISE_RAD = math.radians(3.0)
TURN_MIN_M = 200.0
TURN_MAX_M = 500.0
TURN_BASE_DEG = 90.0
TURN_JITTER_DEG = 15.0

# Long enough for a stop request that arrives during a sleep, plus one
# devicectl set that is still in flight when the request is made.
JOIN_TIMEOUT_SECONDS = STEP_SECONDS + 5.0

# Sane running speeds; validated at the API edge (api.start_city_run).
SPEED_MIN_KMH = 0.5
SPEED_MAX_KMH = 40.0


class CityRun:
    """Plays one city run at a time; start() replaces any active run."""

    def __init__(self, set_position, rng=None, sleep=time.sleep, clock=time.monotonic,
                 join_timeout=JOIN_TIMEOUT_SECONDS):
        self._set_position = set_position
        self._rng = rng if rng is not None else random.Random()
        self._sleep = sleep
        self._clock = clock
        self._join_timeout = join_timeout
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
                "error": self._error,
            }

    def _run(self, stop_flag, udid, latitude, longitude):
        try:
            self._run_steps(stop_flag, udid, latitude, longitude)
        except Exception as exc:
            # A bug in the step math must not leave the run marked active.
            self._finish(stop_flag, f"city run stopped unexpectedly: {exc}")

    def _run_steps(self, stop_flag, udid, latitude, longitude):
        try:
            self._set_position(udid, latitude, longitude)
        except Exception as exc:
            self._finish(stop_flag, str(exc))
            return
        while True:
            self._sleep(STEP_SECONDS)
            if stop_flag.is_set():
                break
            lat, lon = self._advance()
            try:
                self._set_position(udid, lat, lon)
            except Exception as exc:
                self._finish(stop_flag, str(exc))
                return
        self._finish(stop_flag, None)

    def _advance(self):
        """Apply one step of the movement model; return the new position."""
        with self._lock:
            step_m = self._speed_kmh / 3.6 * STEP_SECONDS
            self._distance_m += step_m
            self._distance_since_turn += step_m
            self._heading += self._rng.uniform(-HEADING_NOISE_RAD, HEADING_NOISE_RAD)
            if self._distance_since_turn >= self._next_turn_m:
                turn_deg = (
                    self._rng.randint(-1, 1) * TURN_BASE_DEG
                    + self._rng.uniform(-TURN_JITTER_DEG, TURN_JITTER_DEG)
                )
                self._heading += math.radians(turn_deg)
                self._distance_since_turn = 0.0
                self._next_turn_m = self._rng.uniform(TURN_MIN_M, TURN_MAX_M)
            # Short-distance approximation on a sphere; see module docstring.
            lat_rad = math.radians(self._lat)
            new_lat = self._lat + math.degrees(
                step_m * math.cos(self._heading) / EARTH_RADIUS_M
            )
            new_lon = self._lon + math.degrees(
                step_m * math.sin(self._heading)
                / (EARTH_RADIUS_M * math.cos(lat_rad))
            )
            self._lat = new_lat
            self._lon = new_lon
            return new_lat, new_lon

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
            self._error = error
            self._ended_at = self._clock()
