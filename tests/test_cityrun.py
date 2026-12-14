"""Tests for the city-run player: movement math, lifecycle, errors.

All collaborators (set callable, random generator, sleep, clock) are
injected, so every test is deterministic and runs instantly.
"""

import math
import random
import threading
import time

import pytest

from set_geo_loc.cityrun import CityRun, STEP_SECONDS


class RecordingSetter:
    """Fake devicectl set callable: records (udid, lat, lon) calls."""

    def __init__(self, fail_on_call=None, error_text="devicectl boom"):
        self.calls = []
        self.fail_on_call = fail_on_call
        self.error_text = error_text

    def __call__(self, udid, latitude, longitude):
        self.calls.append((udid, latitude, longitude))
        if self.fail_on_call is not None and len(self.calls) >= self.fail_on_call:
            raise RuntimeError(self.error_text)


class FakeClock:
    """Injectable clock: a counter that only the test moves forward."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def wait_until_stopped(player, timeout=5.0):
    deadline = time.monotonic() + timeout
    while player.status()["running"]:
        if time.monotonic() > deadline:
            raise AssertionError("city run did not stop within the timeout")
        time.sleep(0.01)


def wait_for_call(setter, udid, timeout=5.0):
    """Block until the setter recorded a call for the given udid."""
    deadline = time.monotonic() + timeout
    while not any(c[0] == udid for c in setter.calls):
        if time.monotonic() > deadline:
            raise AssertionError(f"no set call for {udid} within the timeout")
        time.sleep(0.01)


class StopAfter:
    """Sleep fake: lets `step_count` steps pass, then stops the run.

    The interrupted sleep does not advance the clock, so elapsed time
    covers exactly the completed steps.
    """

    def __init__(self, step_count, clock=None):
        self.step_count = step_count
        self.clock = clock
        self.sleeps = 0
        self.player = None

    def __call__(self, seconds):
        if self.sleeps >= self.step_count:
            self.player.request_stop()
            return
        self.sleeps += 1
        if self.clock is not None:
            self.clock.advance(seconds)


# Pinned with random.Random(42): start (35.6762, 139.6503), speed 25 km/h
# (20.833 m steps), 30 steps. The first block turn lands between index 9
# and 10: longitude switches from decreasing to increasing. These values
# pin the exact heading-noise, turn and sphere math.
PINNED_POSITIONS = [
    (35.6762, 139.6503),
    (35.67607669667997, 139.65012634332544),
    (35.675949356890094, 139.64995715893255),
    (35.67582545907745, 139.64978414522122),
    (35.67570418294185, 139.6496083393098),
    (35.675588872572284, 139.64942655228228),
    (35.67546728443682, 139.64925107377522),
    (35.675344534869005, 139.6490768252009),
    (35.6752149671405, 139.64891022552482),
    (35.675081468703276, 139.64874839728913),
    (35.674945724692165, 139.64890736921637),
    (35.67480728845422, 139.6490627828283),
    (35.67466992112523, 139.64921962688246),
    (35.6745332334102, 139.64937736785828),
    (35.674399558700784, 139.64953897405675),
    (35.6742609082241, 139.64969409692253),
    (35.674118893844614, 139.64984453732865),
    (35.673981324327734, 139.6500011112587),
    (35.673844790058425, 139.6501590521245),
    (35.67371127694635, 139.65032085923497),
    (35.673581741224545, 139.65048749321397),
    (35.67344852014575, 139.65064966413138),
    (35.673320900867466, 139.65081852352137),
    (35.67319501645055, 139.650989344587),
    (35.67307119495282, 139.65116243509826),
    (35.672949687600244, 139.65133799284266),
    (35.67283173363801, 139.6515171849519),
    (35.67272087139276, 139.65170311132897),
    (35.67261065191432, 139.65188961562734),
    (35.67250646845609, 139.65208130489737),
    (35.672654352291, 139.65222291339458),
]


def test_positions_follow_the_movement_model_exactly():
    setter = RecordingSetter()
    stopper = StopAfter(30)
    player = CityRun(
        set_position=setter,
        rng=random.Random(42),
        sleep=stopper,
        clock=lambda: 0.0,
    )
    stopper.player = player

    player.start("UDID", 35.6762, 139.6503, 25.0)
    wait_until_stopped(player)

    positions = [(lat, lon) for _, lat, lon in setter.calls]
    assert positions == PINNED_POSITIONS


def test_distance_and_elapsed_use_the_injected_clock():
    setter = RecordingSetter()
    clock = FakeClock()
    stopper = StopAfter(5, clock=clock)
    player = CityRun(
        set_position=setter,
        rng=random.Random(3),
        sleep=stopper,
        clock=clock,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0)  # 36 km/h = 10 m/s, 30 m steps
    wait_until_stopped(player)

    status = player.status()
    assert status["running"] is False
    assert status["distance_m"] == pytest.approx(5 * 30.0)
    assert status["elapsed_s"] == 5 * STEP_SECONDS
    assert status["start"] == {"lat": 35.0, "lon": 139.0}
    assert status["speed_kmh"] == 36.0
    assert status["error"] is None
    # Elapsed is frozen at _ended_at once the run ends; the UI status line
    # must stop ticking after the run stops.
    clock.advance(60.0)
    assert player.status()["elapsed_s"] == 5 * STEP_SECONDS


def test_stop_ends_the_thread_promptly():
    setter = RecordingSetter()
    player = CityRun(
        set_position=setter,
        rng=random.Random(1),
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
    )

    player.start("UDID", 35.0, 139.0, 10.0)
    assert player.status()["running"] is True

    started_at = time.monotonic()
    player.stop()

    assert time.monotonic() - started_at < 5.0
    assert player.status()["running"] is False
    calls_after_stop = len(setter.calls)
    time.sleep(0.05)
    assert len(setter.calls) == calls_after_stop


def test_failing_set_stops_the_run_and_records_the_error():
    setter = RecordingSetter(fail_on_call=3)
    player = CityRun(
        set_position=setter,
        rng=random.Random(7),
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
    )

    player.start("UDID", 35.0, 139.0, 10.0)
    wait_until_stopped(player)

    status = player.status()
    assert status["running"] is False
    assert "devicectl boom" in status["error"]
    assert len(setter.calls) == 3


def test_start_while_running_replaces_the_previous_run():
    setter = RecordingSetter()
    player = CityRun(
        set_position=setter,
        rng=random.Random(11),
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
    )

    player.start("UDID-A", 35.0, 139.0, 10.0)
    assert player.status()["running"] is True
    wait_for_call(setter, "UDID-A")

    player.start("UDID-B", 34.0, 138.0, 12.0)

    status = player.status()
    assert status["running"] is True
    assert status["start"] == {"lat": 34.0, "lon": 138.0}
    assert status["speed_kmh"] == 12.0
    # start() joins the first run's thread before spawning the second, so
    # the first run can never set another position once start() returned.
    calls_from_first = len([c for c in setter.calls if c[0] == "UDID-A"])
    assert calls_from_first >= 1
    time.sleep(0.05)
    assert len([c for c in setter.calls if c[0] == "UDID-A"]) == calls_from_first
    assert any(c[0] == "UDID-B" for c in setter.calls)
    player.stop()


def test_stale_run_cannot_clobber_the_replacement_run():
    # Regression: when start()'s join of the old run times out (its set
    # call hangs), the old thread still exits later; that exit must not
    # overwrite the replacement run's state with running=False.
    setter = RecordingSetter()
    gate = threading.Event()

    def gated_sleep(seconds):
        gate.wait()

    player = CityRun(
        set_position=setter,
        rng=random.Random(5),
        sleep=gated_sleep,
        clock=lambda: 0.0,
        join_timeout=0.05,
    )
    player.start("UDID-A", 35.0, 139.0, 10.0)
    wait_for_call(setter, "UDID-A")  # A is parked in its first gated sleep

    player.start("UDID-B", 34.0, 138.0, 12.0)  # A's join times out; B starts

    gate.set()  # A wakes, sees its stop flag, and tries to finish
    time.sleep(0.05)

    status = player.status()
    assert status["running"] is True
    assert status["start"] == {"lat": 34.0, "lon": 138.0}
    assert status["speed_kmh"] == 12.0
    assert status["error"] is None
    player.stop()


def test_idle_status_shape():
    player = CityRun(set_position=RecordingSetter())

    assert player.status() == {
        "running": False,
        "start": None,
        "current": None,
        "distance_m": 0.0,
        "elapsed_s": 0.0,
        "speed_kmh": None,
        "following_roads": False,
        "error": None,
    }


# --- road following -----------------------------------------------------

# A leg is a planned polyline; the player advances along it and plans the
# next leg from the end point. These tests inject a planner returning a
# fixed path, so positions pin the interpolation, the clamp at the leg
# end, the rollover and the distance accounting.


def haversine_m(a, b):
    """Great-circle distance in meters between two (lat, lon) points."""
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371000.0 * math.asin(math.sqrt(h))


def test_road_leg_positions_distance_and_rollover():
    plan_calls = []

    def planner(latitude, longitude, rng, speed_kmh):
        plan_calls.append((latitude, longitude))
        return [(35.0, 139.0), (35.001, 139.0)]

    setter = RecordingSetter()
    stopper = StopAfter(5)
    player = CityRun(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_leg=planner,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0)  # 36 km/h = 30 m steps
    wait_until_stopped(player)

    total = haversine_m((35.0, 139.0), (35.001, 139.0))

    def along(distance):
        # Linear interpolation between the two leg points.
        return pytest.approx(35.0 + 0.001 * (distance / total), abs=1e-9)

    positions = [(lat, lon) for _, lat, lon in setter.calls]
    assert len(positions) == 6  # the start position plus five steps
    assert positions[0] == (35.0, 139.0)
    assert positions[1][0] == along(30.0)
    assert positions[1][1] == 139.0
    assert positions[2][0] == along(60.0)
    assert positions[3][0] == along(90.0)
    # Step 4: 30 m to go vs ~21 m of leg left, so the run settles at the
    # leg end (the overshoot is discarded)...
    assert positions[4] == (35.001, 139.0)
    # ...and the next leg is planned from that end point.
    assert plan_calls == [(35.0, 139.0), (35.001, 139.0)]
    # Step 5 follows the freshly planned (same) leg from its start.
    assert positions[5][0] == along(30.0)

    status = player.status()
    assert status["following_roads"] is True
    # 30 + 30 + 30 m along the path, ~21 m to the end (the overshoot is
    # discarded), then 30 m into the next leg.
    assert status["distance_m"] == pytest.approx(total + 30.0)


def test_failed_planning_falls_back_to_wandering_and_retries():
    plan_calls = []

    def planner(latitude, longitude, rng, speed_kmh):
        plan_calls.append((latitude, longitude))
        return None

    setter = RecordingSetter()
    stopper = StopAfter(15)
    player = CityRun(
        set_position=setter,
        rng=random.Random(2),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_leg=planner,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0)  # 30 m steps, 450 m total
    wait_until_stopped(player)

    status = player.status()
    assert status["following_roads"] is False
    assert status["distance_m"] == pytest.approx(15 * 30.0)
    # The fallback leg is WANDER_LEG_M (400 m): after 14 steps of free
    # wandering the planner is asked again (two plans: start + retry).
    assert len(plan_calls) == 2


def test_a_zero_length_route_is_rejected_like_a_failed_plan():
    # OSRM could snap start and destination to the same road point; a
    # degenerate path must not divide by zero in the interpolation.
    def planner(latitude, longitude, rng, speed_kmh):
        return [(35.0, 139.0), (35.0, 139.0)]

    setter = RecordingSetter()
    stopper = StopAfter(3)
    player = CityRun(
        set_position=setter,
        rng=random.Random(3),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_leg=planner,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0)
    wait_until_stopped(player)

    assert player.status()["following_roads"] is False
    assert len(setter.calls) == 4  # the start plus three wander steps


def test_stop_during_retry_sleep_prevents_second_push():
    from set_geo_loc.devicectl import DeviceCtlError

    calls = []
    player_ref = []

    def setter(udid, latitude, longitude):
        calls.append((udid, latitude, longitude))
        raise DeviceCtlError("blip")

    def sleep_and_stop(seconds):
        player_ref[0].request_stop()

    player = CityRun(
        set_position=setter,
        rng=random.Random(1),
        sleep=sleep_and_stop,
        clock=lambda: 0.0,
    )
    player_ref.append(player)
    player.start("UDID", 35.0, 139.0, 10.0)
    wait_until_stopped(player)

    assert len(calls) == 1
    assert player.status()["error"] is None


def test_stop_during_leg_planning_prevents_subsequent_push():
    calls = []
    player_ref = []

    def planner(latitude, longitude, rng, speed_kmh):
        if len(calls) >= 1:
            player_ref[0].request_stop()
        return [(35.0, 139.0), (35.001, 139.0)]

    player = CityRun(
        set_position=lambda udid, lat, lon: calls.append((udid, lat, lon)),
        rng=random.Random(1),
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
        plan_leg=planner,
    )
    player_ref.append(player)
    player.start("UDID", 35.0, 139.0, 10.0)
    wait_until_stopped(player)

    # Stopped during the initial leg plan: only the start position was pushed.
    assert len(calls) == 1
    assert player.status()["running"] is False


def test_destination_point_wraps_antimeridian_and_clamps_poles():
    from set_geo_loc.cityrun import destination_point, haversine_m

    lat, lon = destination_point(0.0, 179.999, math.pi / 2, 1000.0)
    assert -90.0 <= lat <= 90.0
    assert -180.0 <= lon <= 180.0
    assert lon < 0.0

    pole_lat, pole_lon = destination_point(90.0, 0.0, math.pi / 4, 500.0)
    assert -90.0 <= pole_lat <= 90.0
    assert -180.0 <= pole_lon <= 180.0

    # Antipodal points must not raise math domain error.
    dist = haversine_m((0.0, 0.0), (0.0, 180.0))
    assert dist > 0.0
