"""Tests for the movement-simulation player: movement math, lifecycle, errors.

All collaborators (set callable, random generator, sleep, clock) are
injected, so every test is deterministic and runs instantly.
"""

import math
import random
import threading
import time

import pytest

from set_geo_loc.devicectl import DeviceCtlError
from set_geo_loc.movement import (
    MovementSimulation,
    PAUSE_POLL_SECONDS,
    STEP_MAX_SECONDS,
    STEP_MIN_SECONDS,
    STEP_SECONDS,
)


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
            raise AssertionError("movement simulation did not stop within the timeout")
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
    player = MovementSimulation(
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
    player = MovementSimulation(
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
    player = MovementSimulation(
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
    player = MovementSimulation(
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
    player = MovementSimulation(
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

    player = MovementSimulation(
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
    player = MovementSimulation(set_position=RecordingSetter())

    assert player.status() == {
        "running": False,
        "start": None,
        "current": None,
        "distance_m": 0.0,
        "elapsed_s": 0.0,
        "speed_kmh": None,
        "following_roads": False,
        "paused": False,
        "planned_path": [],
        "destination": None,
        "waypoints": [],
        "route_waypoints": [],
        "route_index": None,
        "error": None,
        "udid": None,
        "step_seconds": STEP_SECONDS,
        "remaining_m": None,
        "eta_s": None,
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
    player = MovementSimulation(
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
    player = MovementSimulation(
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
    player = MovementSimulation(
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

    player = MovementSimulation(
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

    player = MovementSimulation(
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
    from set_geo_loc.movement import destination_point, haversine_m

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


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met within the timeout")
        time.sleep(0.01)


class GatedSleep:
    """Sleep fake: step sleeps block until the test releases them.

    Pause polling (PAUSE_POLL_SECONDS) never blocks, so pause/resume
    can be driven from the test thread. step_sleeps counts step sleeps.
    """

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.step_sleeps = 0

    def __call__(self, seconds):
        if seconds == PAUSE_POLL_SECONDS:
            return
        self.step_sleeps += 1
        self.entered.set()
        self.release.wait(timeout=5.0)
        self.entered.clear()
        self.release.clear()


def test_destination_run_continues_to_new_destination_on_arrival():
    dest = (35.01, 139.0)
    dest_calls = []
    leg_calls = []

    def dest_planner(latitude, longitude, dest_lat, dest_lon, speed_kmh):
        dest_calls.append((latitude, longitude, dest_lat, dest_lon))
        return [(latitude, longitude), (dest_lat, dest_lon)]

    def leg_planner(latitude, longitude, rng, speed_kmh):
        leg_calls.append((latitude, longitude))
        return [(latitude, longitude), (latitude + 0.002, longitude)]

    setter = RecordingSetter()
    stopper = StopAfter(50)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_leg=leg_planner,
        plan_dest=dest_planner,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0, dest=dest)  # 30 m steps
    wait_until_stopped(player)

    status = player.status()
    assert status["running"] is False
    assert status["error"] is None
    assert status["destination"] is None
    positions = [(lat, lon) for _, lat, lon in setter.calls]
    assert dest in positions
    assert dest_calls == [(35.0, 139.0, dest[0], dest[1])]
    # After reaching dest without loop, it plans a new leg forward.
    assert leg_calls and leg_calls[0] == dest


def test_destination_run_loops_back_and_forth():
    dest = (35.01, 139.0)
    targets = []

    def planner(latitude, longitude, dest_lat, dest_lon, speed_kmh):
        targets.append((dest_lat, dest_lon))
        return [(latitude, longitude), (dest_lat, dest_lon)]

    setter = RecordingSetter()
    stopper = StopAfter(80)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_dest=planner,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0, dest=dest, loop=True)
    wait_until_stopped(player)

    # After arriving at the destination, the next leg targets the start.
    assert targets[0] == dest
    assert targets[1] == (35.0, 139.0)
    assert player.status()["error"] is None


def test_destination_run_moves_in_a_straight_line_when_planning_fails():
    dest = (35.01, 139.0)

    def planner(latitude, longitude, dest_lat, dest_lon, speed_kmh):
        return None

    setter = RecordingSetter()
    stopper = StopAfter(60)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(5),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_dest=planner,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0, dest=dest)
    wait_until_stopped(player)

    positions = [(lat, lon) for _, lat, lon in setter.calls]
    # Every step until arrival moves closer to the destination...
    arrived_idx = positions.index(dest)
    distances = [haversine_m(p, dest) for p in positions[: arrived_idx + 1]]
    assert all(b < a for a, b in zip(distances, distances[1:]))
    # ...and after reaching dest without loop, it keeps moving beyond it.
    assert len(positions) > arrived_idx + 1
    status = player.status()
    assert status["destination"] is None
    assert status["error"] is None
    assert status["following_roads"] is False
    assert status["planned_path"] == []


def test_waypoint_route_visits_every_waypoint_in_order():
    # A multi-stop route: the run walks the waypoints one after another,
    # and status() reports only the stops still ahead. Without loop the
    # route ends at the last waypoint and the run wanders on from there.
    waypoints = [(35.001, 139.0), (35.002, 139.0), (35.003, 139.0)]
    setter = RecordingSetter()
    stopper = StopAfter(60)
    parked = threading.Event()
    released = threading.Event()

    def sleep(seconds):
        # Park the run on its first step, so the test can read the whole
        # route before any of it is walked.
        if not parked.is_set():
            parked.set()
            released.wait(timeout=5.0)
            parked.clear()
        stopper(seconds)

    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=sleep,
        clock=lambda: 0.0,
        plan_dest=lambda lat, lon, dlat, dlon, speed: [(lat, lon), (dlat, dlon)],
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0, waypoints=waypoints)
    assert parked.wait(timeout=2.0)
    status = player.status()
    assert status["waypoints"] == [
        {"lat": lat, "lon": lon} for lat, lon in waypoints
    ]
    assert status["destination"] == {"lat": 35.001, "lon": 139.0}

    released.set()
    wait_until_stopped(player)

    positions = [(lat, lon) for _, lat, lon in setter.calls]
    reached = [positions.index(point) for point in waypoints]
    assert reached == sorted(reached)
    assert player.status()["waypoints"] == []
    assert player.status()["destination"] is None
    assert player.status()["error"] is None


def test_waypoint_route_loops_back_to_the_start_and_restarts():
    # With loop set, a finished route walks back to the run's start
    # point and then starts over from its first waypoint.
    start = (35.0, 139.0)
    waypoints = [(35.001, 139.0), (35.002, 139.0)]
    setter = RecordingSetter()
    stopper = StopAfter(80)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_dest=lambda lat, lon, dlat, dlon, speed: [(lat, lon), (dlat, dlon)],
    )
    stopper.player = player

    player.start("UDID", start[0], start[1], 36.0, waypoints=waypoints, loop=True)
    wait_until_stopped(player)

    positions = [(lat, lon) for _, lat, lon in setter.calls]
    last_stop = positions.index(waypoints[-1])
    back_at_start = positions.index(start, last_stop + 1)
    first_stop_again = positions.index(waypoints[0], back_at_start + 1)
    assert last_stop < back_at_start < first_stop_again
    assert player.status()["error"] is None


def test_status_reports_the_full_route_and_the_active_index():
    # route_waypoints keeps every stop, even after some are visited, and
    # route_index names the stop the run walks toward; a stopped run
    # reports None so the frontend can clear its progress marking.
    waypoints = [(35.001, 139.0), (35.002, 139.0), (35.003, 139.0)]
    parked = threading.Event()
    released = threading.Event()

    def sleep(seconds):
        if not parked.is_set():
            parked.set()
            released.wait(timeout=5.0)
            parked.clear()

    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=sleep,
        clock=lambda: 0.0,
        plan_dest=lambda lat, lon, dlat, dlon, speed: [(lat, lon), (dlat, dlon)],
    )

    player.start("UDID", 35.0, 139.0, 36.0, waypoints=waypoints)
    assert parked.wait(timeout=2.0)
    status = player.status()
    assert status["route_waypoints"] == [
        {"lat": lat, "lon": lon} for lat, lon in waypoints
    ]
    assert status["route_index"] == 0
    # The remaining-only view is unchanged, so existing callers keep
    # their behavior.
    assert status["waypoints"] == [
        {"lat": lat, "lon": lon} for lat, lon in waypoints
    ]

    released.set()
    player.request_stop()
    wait_until_stopped(player)
    assert player.status()["route_index"] is None


def test_route_index_advances_and_loops_back_to_the_start():
    # A looping route walks #1, #2, then back to the start: route_index
    # reads 0, 1, -1, then 0 again as the next lap begins. Each step
    # sleep records the index the run holds just before that step.
    start = (35.0, 139.0)
    waypoints = [(35.0001, 139.0), (35.0002, 139.0)]
    indexes = []
    holder = {}

    def sleep(seconds):
        indexes.append(holder["player"].status()["route_index"])
        if len(indexes) >= 4:
            holder["player"].request_stop()

    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=sleep,
        clock=lambda: 0.0,
        plan_dest=lambda lat, lon, dlat, dlon, speed: [(lat, lon), (dlat, dlon)],
    )
    holder["player"] = player

    player.start("UDID", start[0], start[1], 36.0, waypoints=waypoints, loop=True)
    wait_until_stopped(player)
    assert indexes == [0, 1, -1, 0]
    assert player.status()["route_index"] is None


def test_start_from_waypoint_one_keeps_the_whole_route_and_heads_to_two():
    # A run that begins on waypoint #1 (the device had no position) keeps
    # every stop in route_waypoints and walks toward #2, so the map and
    # the panel keep the stops' original 1-based numbers.
    waypoints = [(35.001, 139.0), (35.002, 139.0), (35.003, 139.0)]
    parked = threading.Event()
    released = threading.Event()

    def sleep(seconds):
        if not parked.is_set():
            parked.set()
            released.wait(timeout=5.0)
            parked.clear()

    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=sleep,
        clock=lambda: 0.0,
        plan_dest=lambda lat, lon, dlat, dlon, speed: [(lat, lon), (dlat, dlon)],
    )

    player.start("UDID", waypoints[0][0], waypoints[0][1], 36.0,
                 waypoints=waypoints, start_waypoint_index=1)
    assert parked.wait(timeout=2.0)
    status = player.status()
    assert status["route_waypoints"] == [
        {"lat": lat, "lon": lon} for lat, lon in waypoints
    ]
    assert status["route_index"] == 1
    assert status["waypoints"] == [
        {"lat": lat, "lon": lon} for lat, lon in waypoints[1:]
    ]
    assert status["destination"] == {"lat": 35.002, "lon": 139.0}

    released.set()
    player.request_stop()
    wait_until_stopped(player)


def test_route_starting_on_waypoint_one_loops_back_to_it_and_on_to_two():
    # A looping route that began on waypoint #1 returns to #1's position
    # and then heads straight to #2, without a redundant zero-length leg
    # to #1: route_index reads 1, 2, -1, 1, 2, never 0 after the loop.
    waypoints = [(35.0, 139.0), (35.0001, 139.0), (35.0002, 139.0)]
    indexes = []
    holder = {}

    def sleep(seconds):
        indexes.append(holder["player"].status()["route_index"])
        if len(indexes) >= 5:
            holder["player"].request_stop()

    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=sleep,
        clock=lambda: 0.0,
        plan_dest=lambda lat, lon, dlat, dlon, speed: [(lat, lon), (dlat, dlon)],
    )
    holder["player"] = player

    player.start("UDID", waypoints[0][0], waypoints[0][1], 36.0,
                 waypoints=waypoints, start_waypoint_index=1, loop=True)
    wait_until_stopped(player)
    assert indexes == [1, 2, -1, 1, 2]
    assert player.status()["route_index"] is None


def test_start_rejects_an_invalid_start_waypoint_index():
    # A start index outside the route is a caller bug, not a silent
    # reset; a run without waypoints ignores the index.
    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
    )
    waypoints = [(35.001, 139.0), (35.002, 139.0)]
    with pytest.raises(ValueError):
        player.start("UDID", 35.0, 139.0, 36.0, waypoints=waypoints,
                     start_waypoint_index=2)
    with pytest.raises(ValueError):
        player.start("UDID", 35.0, 139.0, 36.0, waypoints=waypoints,
                     start_waypoint_index=-1)
    with pytest.raises(ValueError):
        player.start("UDID", 35.0, 139.0, 36.0, waypoints=waypoints,
                     start_waypoint_index="1")
    # No route: there is no index to validate and the run starts free.
    player.start("UDID", 35.0, 139.0, 36.0, start_waypoint_index=3)
    player.request_stop()
    wait_until_stopped(player)
def test_set_waypoints_replaces_the_route_live_during_an_active_run():
    gate = GatedSleep()
    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=gate,
        clock=lambda: 0.0,
        plan_dest=lambda lat, lon, dlat, dlon, speed: [(lat, lon), (dlat, dlon)],
    )

    player.start("UDID", 35.0, 139.0, 36.0, waypoints=[(35.01, 139.0)])
    assert gate.entered.wait(timeout=2.0)

    # A new route replaces the old one and is planned from right here.
    player.set_waypoints([(35.05, 139.05), (35.06, 139.06)])
    status = player.status()
    assert status["destination"] == {"lat": 35.05, "lon": 139.05}
    assert status["waypoints"] == [
        {"lat": 35.05, "lon": 139.05},
        {"lat": 35.06, "lon": 139.06},
    ]
    assert status["planned_path"][-1] == [35.05, 139.05]

    # An empty route drops the destination and lets the run wander.
    player.set_destination(None)
    status = player.status()
    assert status["destination"] is None
    assert status["waypoints"] == []

    player.request_stop()
    gate.release.set()
    wait_until_stopped(player)


def test_clear_gpx_falls_back_to_planned_roads_during_an_active_run():
    # An imported route in force can be dropped mid-run: the run keeps
    # going on planned roads instead of ending at the last point.
    plan_calls = []

    def planner(latitude, longitude, rng, speed_kmh):
        plan_calls.append((latitude, longitude))
        return [(latitude, longitude), (latitude + 0.002, longitude)]

    gate = GatedSleep()
    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=gate,
        clock=lambda: 0.0,
        plan_leg=planner,
    )

    player.start(
        "UDID", 35.0, 139.0, 36.0,
        gpx_points=[(35.0, 139.0), (35.001, 139.0), (35.002, 139.0)],
    )
    assert gate.entered.wait(timeout=2.0)
    assert plan_calls == []  # the imported route needs no planner

    player.clear_gpx()
    assert plan_calls == [(35.0, 139.0)]
    assert player.status()["following_roads"] is True

    player.request_stop()
    gate.release.set()
    wait_until_stopped(player)


def test_pause_freezes_the_run_and_resume_continues():
    clock = FakeClock()
    setter = RecordingSetter()
    gate = GatedSleep()
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=gate,
        clock=clock,
    )

    player.start("UDID", 35.0, 139.0, 36.0)
    assert gate.entered.wait(timeout=2.0)
    player.pause()

    paused = player.status()
    assert paused["paused"] is True
    assert paused["elapsed_s"] == 0.0
    assert paused["distance_m"] == 0.0
    assert paused["current"] == {"lat": 35.0, "lon": 139.0}
    assert len(setter.calls) == 1  # only the start position was pushed

    # Time passes while paused: elapsed, distance and position hold.
    clock.advance(10.0)
    later = player.status()
    assert later["paused"] is True
    assert later["elapsed_s"] == 0.0
    assert later["distance_m"] == 0.0
    assert later["current"] == paused["current"]

    player.resume()
    resumed = player.status()
    assert resumed["paused"] is False
    # The paused stretch is excluded from elapsed time.
    assert resumed["elapsed_s"] == 0.0

    gate.release.set()
    wait_for(lambda: gate.step_sleeps >= 2)  # one step ran after resume
    assert player.status()["distance_m"] == pytest.approx(30.0)

    player.request_stop()
    gate.release.set()
    wait_until_stopped(player)
    assert player.status()["running"] is False


def test_set_speed_changes_the_step_size_live():
    setter = RecordingSetter()
    gate = GatedSleep()
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=gate,
        clock=lambda: 0.0,
    )

    player.start("UDID", 35.0, 139.0, 18.0)  # 15 m steps
    assert gate.entered.wait(timeout=2.0)
    player.set_speed(36.0)  # 30 m steps
    gate.release.set()
    wait_for(lambda: gate.step_sleeps >= 2)

    status = player.status()
    assert status["distance_m"] == pytest.approx(30.0)
    assert status["speed_kmh"] == 36.0

    player.request_stop()
    gate.release.set()
    wait_until_stopped(player)


def test_set_speed_rejects_out_of_range_values():
    player = MovementSimulation(set_position=RecordingSetter())

    for bad in (0.0, 0.4, 160.1, -1.0):
        with pytest.raises(ValueError):
            player.set_speed(bad)

    # The bounds are inclusive, and idle players accept a new speed.
    player.set_speed(0.5)
    player.set_speed(160.0)


def test_planned_path_reports_the_route_ahead_of_the_device():
    def planner(latitude, longitude, rng, speed_kmh):
        return [(35.0, 139.0), (35.001, 139.0)]

    setter = RecordingSetter()
    gate = GatedSleep()
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=gate,
        clock=lambda: 0.0,
        plan_leg=planner,
    )

    player.start("UDID", 35.0, 139.0, 36.0)
    assert gate.entered.wait(timeout=2.0)

    # Before any step: the whole leg is ahead, starting at the device.
    ahead = player.status()["planned_path"]
    assert ahead == [[35.0, 139.0], [35.001, 139.0]]

    gate.release.set()
    wait_for(lambda: gate.step_sleeps >= 2)

    status = player.status()
    ahead = status["planned_path"]
    current = status["current"]
    # The path now starts at the device and still ends at the leg end.
    assert ahead[0] == [current["lat"], current["lon"]]
    assert ahead[-1] == [35.001, 139.0]

    player.request_stop()
    gate.release.set()
    wait_until_stopped(player)


def test_planned_path_is_empty_while_wandering():
    gate = GatedSleep()
    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=gate,
        clock=lambda: 0.0,
    )

    player.start("UDID", 35.0, 139.0, 10.0)
    assert gate.entered.wait(timeout=2.0)
    assert player.status()["planned_path"] == []

    player.request_stop()
    gate.release.set()
    wait_until_stopped(player)


def test_stop_while_paused_excludes_paused_time_and_clears_planned_path():
    clock = FakeClock()
    gate = GatedSleep()
    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=gate,
        clock=clock,
        plan_leg=lambda lat, lon, rng, speed: [(35.0, 139.0), (35.001, 139.0)],
    )

    player.start("UDID", 35.0, 139.0, 10.0)
    assert gate.entered.wait(timeout=2.0)
    clock.advance(5.0)
    player.pause()
    clock.advance(20.0)

    player.request_stop()
    gate.release.set()
    wait_until_stopped(player)

    status = player.status()
    assert status["running"] is False
    assert status["paused"] is False
    assert status["elapsed_s"] == 5.0
    assert status["planned_path"] == []


def test_set_destination_and_toggles_work_live_during_active_run():
    dest_calls = []

    def dest_planner(latitude, longitude, dest_lat, dest_lon, speed_kmh):
        dest_calls.append((dest_lat, dest_lon))
        return [(latitude, longitude), (dest_lat, dest_lon)]

    gate = GatedSleep()
    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=gate,
        clock=lambda: 0.0,
        plan_leg=lambda lat, lon, rng, speed: [(lat, lon), (lat + 0.002, lon)],
        plan_dest=dest_planner,
    )

    player.start("UDID", 35.0, 139.0, 36.0)
    assert gate.entered.wait(timeout=2.0)

    # Set a destination live: planned_path updates immediately.
    player.set_destination((35.05, 139.05))
    status = player.status()
    assert status["destination"] == {"lat": 35.05, "lon": 139.05}
    assert status["planned_path"][-1] == [35.05, 139.05]
    assert dest_calls == [(35.05, 139.05)]

    # Toggle loop, natural motion, and stationary drift live.
    player.set_loop(True)
    player.set_natural_motion(True)
    player.set_stationary_drift(True)
    assert player.status()["planned_path"] == []

    # Disabling stationary drift replans immediately.
    player.set_stationary_drift(False)
    assert player.status()["planned_path"][-1] == [35.05, 139.05]

    player.request_stop()
    gate.release.set()
    wait_until_stopped(player)


# --- Section 2: background prefetch, snap-in, natural motion,
# --- stationary drift, GPX routes --------------------------------------
#
# The planner seam is plan_leg(latitude, longitude, rng, speed_kmh);
# legs are polylines of (lat, lon). At 36 km/h each step covers 30 m.

from set_geo_loc.movement import (  # noqa: E402
    SNAP_IN_MAX_M,
    STATIONARY_DRIFT_MAX_M,
    STATIONARY_DRIFT_STEP_M,
)


def test_long_leg_prefetches_the_next_plan_in_a_background_thread():
    # A leg longer than the prefetch lead window (PREFETCH_LEAD_SECONDS
    # of travel) is planned ahead of time: the second plan call runs on
    # a background thread from the device's live mid-leg position.
    plan_threads = []
    plan_origins = []

    def planner(latitude, longitude, rng, speed_kmh):
        plan_threads.append(threading.current_thread())
        plan_origins.append((latitude, longitude))
        return [(35.0, 139.0), (35.009, 139.0)]

    setter = RecordingSetter()
    stopper = StopAfter(30)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_leg=planner,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0)
    wait_until_stopped(player)

    run_thread = player._thread
    assert len(plan_threads) == 2  # the leg plan plus one pre-fetch
    assert plan_threads[0] is run_thread  # the leg itself plans inline
    assert plan_threads[1] is not run_thread  # the next leg plans ahead
    # The pre-fetch fired once the lead window opened, mid-leg: the
    # leg is ~1001 m, the window 450 m, so it triggers around step 19.
    background_origin = plan_origins[1]
    assert background_origin[0] > 35.001
    thread = player._prefetch_thread
    if thread is not None:
        thread.join(timeout=5.0)


def test_short_leg_is_planned_synchronously_without_prefetch():
    # A leg no longer than the lead window has no lead time to hide,
    # so every plan call (the leg and its rollover) runs inline on the
    # step loop's thread; no background pre-fetch is started.
    plan_threads = []

    def planner(latitude, longitude, rng, speed_kmh):
        plan_threads.append(threading.current_thread())
        return [(35.0, 139.0), (35.001, 139.0)]

    setter = RecordingSetter()
    stopper = StopAfter(6)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_leg=planner,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0)
    wait_until_stopped(player)

    run_thread = player._thread
    assert len(plan_threads) == 2  # leg 1 and its rollover, both inline
    assert all(thread is run_thread for thread in plan_threads)


def test_snap_in_prepends_a_nearby_plan_start():
    # The plan starts ~22 m from the device: inside the snap-in band,
    # so the device's position is prepended for a smooth move onto it.
    def planner(latitude, longitude, rng, speed_kmh):
        return [(35.0002, 139.0), (35.009, 139.0)]

    setter = RecordingSetter()
    stopper = StopAfter(3)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_leg=planner,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0)
    wait_until_stopped(player)

    assert player._path is not None
    assert player._path.points[0] == (35.0, 139.0)
    assert len(player._path.points) == 3  # start prepended to the plan


def test_snap_in_skips_a_far_plan_start():
    # The plan starts ~111 m away: beyond SNAP_IN_MAX_M this is a
    # genuine route start and is followed as planned, with no prepend.
    def planner(latitude, longitude, rng, speed_kmh):
        return [(35.001, 139.0), (35.009, 139.0)]

    setter = RecordingSetter()
    stopper = StopAfter(3)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_leg=planner,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0)
    wait_until_stopped(player)

    assert player._path is not None
    assert player._path.points[0] == (35.001, 139.0)
    assert len(player._path.points) == 2  # nothing prepended


def test_snap_in_skips_when_the_plan_starts_at_the_device():
    # A plan that already begins at the device needs no prepend: the
    # path stays exactly as planned, with no duplicated first point.
    def planner(latitude, longitude, rng, speed_kmh):
        return [(35.0, 139.0), (35.009, 139.0)]

    setter = RecordingSetter()
    stopper = StopAfter(3)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_leg=planner,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0)
    wait_until_stopped(player)

    assert player._path is not None
    assert player._path.points[0] == (35.0, 139.0)
    assert len(player._path.points) == 2


def test_natural_motion_varies_the_step_distances():
    # On a straight leg the plain model moves exactly 30 m per step;
    # natural motion varies each step by up to +/-15% for human pacing.
    def planner(latitude, longitude, rng, speed_kmh):
        return [(35.0, 139.0), (35.05, 139.0)]

    def step_distances(natural):
        setter = RecordingSetter()
        stopper = StopAfter(10)
        player = MovementSimulation(
            set_position=setter,
            rng=random.Random(42),
            sleep=stopper,
            clock=lambda: 0.0,
            plan_leg=planner,
        )
        stopper.player = player
        player.start("UDID", 35.0, 139.0, 36.0, natural_motion=natural)
        wait_until_stopped(player)
        positions = [(lat, lon) for _, lat, lon in setter.calls]
        return [
            haversine_m(a, b) for a, b in zip(positions, positions[1:])
        ]

    plain = step_distances(False)
    assert all(distance == pytest.approx(30.0, abs=1e-6) for distance in plain)

    natural = step_distances(True)
    assert max(natural) - min(natural) > 1.0  # steps are not identical
    assert all(
        30.0 * 0.85 - 1e-6 <= distance <= 30.0 * 1.15 + 1e-6
        for distance in natural
    )


def test_natural_motion_pauses_after_a_sharp_turn():
    # Two legs meet at a ~141 degree corner. Natural motion holds the
    # position for a step or two after the turn; the plain model never
    # repeats a position. Both legs stay inside the lead window, so no
    # pre-fetch interferes.
    legs = [
        [(35.0, 139.0), (35.003, 139.0)],
        [(35.003, 139.0), (35.0, 139.003)],
    ]

    def run_with(natural):
        plan_calls = []

        def planner(latitude, longitude, rng, speed_kmh):
            plan_calls.append((latitude, longitude))
            return legs[min(len(plan_calls) - 1, len(legs) - 1)]

        setter = RecordingSetter()
        stopper = StopAfter(20)
        player = MovementSimulation(
            set_position=setter,
            rng=random.Random(42),
            sleep=stopper,
            clock=lambda: 0.0,
            plan_leg=planner,
        )
        stopper.player = player
        player.start("UDID", 35.0, 139.0, 36.0, natural_motion=natural)
        wait_until_stopped(player)
        positions = [(lat, lon) for _, lat, lon in setter.calls]
        return sum(1 for a, b in zip(positions, positions[1:]) if a == b)

    assert run_with(False) == 0  # the plain model never holds position
    assert run_with(True) >= 1  # the sharp turn pauses the device


def test_stationary_drift_wanders_near_the_start_without_planning():
    # With stationary drift the device wanders around its start point:
    # no route is planned at all, and every position stays inside the
    # drift band (outer bound plus one step of overshoot).
    plan_calls = []

    def planner(latitude, longitude, rng, speed_kmh):
        plan_calls.append((latitude, longitude))
        return [(35.0, 139.0), (35.009, 139.0)]

    setter = RecordingSetter()
    stopper = StopAfter(40)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(3),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_leg=planner,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0, stationary_drift=True)
    wait_until_stopped(player)

    assert plan_calls == []  # drifting never plans a route
    positions = [(lat, lon) for _, lat, lon in setter.calls]
    assert positions[0] == (35.0, 139.0)
    bound = STATIONARY_DRIFT_MAX_M + STATIONARY_DRIFT_STEP_M + 1e-6
    for position in positions[1:]:
        assert haversine_m((35.0, 139.0), position) <= bound
    assert any(position != positions[0] for position in positions[1:])


def test_gpx_route_is_followed_and_stops_at_the_last_point():
    # An imported polyline replaces planning entirely: the run follows
    # the points, the planner is never called, and the run finishes
    # cleanly at the last point.
    plan_calls = []

    def planner(latitude, longitude, rng, speed_kmh):
        plan_calls.append((latitude, longitude))
        return [(35.0, 139.0), (35.009, 139.0)]

    setter = RecordingSetter()
    stopper = StopAfter(12)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
        plan_leg=planner,
    )
    stopper.player = player

    player.start(
        "UDID", 35.0, 139.0, 36.0,
        gpx_points=[(35.0, 139.0), (35.001, 139.0), (35.002, 139.0)],
    )
    wait_until_stopped(player)

    assert plan_calls == []  # the imported route needs no planner
    positions = [(lat, lon) for _, lat, lon in setter.calls]
    assert len(positions) == 9  # the start plus eight steps to the end
    assert positions[-1] == (35.002, 139.0)
    status = player.status()
    assert status["running"] is False
    assert status["error"] is None


def test_gpx_route_loops_back_to_the_first_point():
    # With loop set, a finished GPX lap restarts from the first point
    # instead of ending the run.
    setter = RecordingSetter()
    stopper = StopAfter(12)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
    )
    stopper.player = player

    player.start(
        "UDID", 35.0, 139.0, 36.0, loop=True,
        gpx_points=[(35.0, 139.0), (35.001, 139.0), (35.002, 139.0)],
    )
    wait_until_stopped(player)

    positions = [(lat, lon) for _, lat, lon in setter.calls]
    assert len(positions) == 13  # the start plus twelve steps
    assert positions[8] == (35.002, 139.0)  # the lap settles at the end
    # The next step is back on the first segment, 30 m from the start.
    segment = haversine_m((35.0, 139.0), (35.001, 139.0))
    assert positions[9][0] == pytest.approx(
        35.0 + 0.001 * (30.0 / segment), abs=1e-9
    )
    assert positions[9][1] == pytest.approx(139.0, abs=1e-9)
    assert player.status()["error"] is None


# --- stop with cancellation: request_stop unblocks an in-flight push ---

def test_request_stop_cancels_an_in_flight_devicectl_call():
    # The api wires cancel_position to devicectl.cancel_active; a stop
    # request must call it so an in-flight subprocess dies right away
    # instead of the stop waiting out the join timeout.
    cancelled = []
    setter = RecordingSetter()
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
        cancel_position=lambda: cancelled.append(True),
    )
    player.start("UDID", 35.0, 139.0, 10.0)
    wait_for_call(setter, "UDID")
    player.request_stop()
    wait_until_stopped(player)
    assert cancelled == [True]


def test_a_cancelled_position_push_stops_the_run_cleanly():
    # A push cancelled by the stop path ("devicectl cancelled") ends the
    # run without recording an error: the user asked for the stop.
    entered = threading.Event()
    release = threading.Event()

    def setter(udid, latitude, longitude):
        entered.set()
        release.wait(5.0)
        raise DeviceCtlError("devicectl cancelled")

    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
    )
    player.start("UDID", 35.0, 139.0, 10.0)
    assert entered.wait(5.0), "the first push never reached the setter"
    player.request_stop()
    release.set()
    wait_until_stopped(player)
    status = player.status()
    assert status["running"] is False
    assert status["error"] is None


# --- status listener: the api pushes status changes to the frontend -----

def test_on_status_fires_after_position_pushes():
    # The listener fires once per pushed position: without it the pushed
    # UI would only update on the next poll tick.
    notes = []
    setter = RecordingSetter()
    gate = GatedSleep()
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=gate,
        clock=lambda: 0.0,
        on_status=lambda: notes.append(len(setter.calls)),
    )

    player.start("UDID", 35.0, 139.0, 36.0)
    assert gate.entered.wait(timeout=2.0)
    # The first push happens before the first step sleep, so the
    # listener has already fired for exactly that one position.
    assert notes == [1]

    gate.release.set()
    wait_for(lambda: gate.step_sleeps >= 2)
    assert notes[-1] >= 2  # a later push notified again

    player.request_stop()
    gate.release.set()
    wait_until_stopped(player)


def test_on_status_fires_when_pause_resume_and_speed_change():
    # pause/resume only notify when the state actually changed: a second
    # pause or resume must not spam the frontend.
    notes = []
    gate = GatedSleep()
    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=gate,
        clock=FakeClock(),
        on_status=lambda: notes.append(player.status()["paused"]),
    )

    player.start("UDID", 35.0, 139.0, 36.0)
    assert gate.entered.wait(timeout=2.0)
    notes.clear()

    player.pause()
    player.pause()  # already paused: no second notification
    player.resume()
    player.resume()  # not paused: no notification
    player.set_speed(18.0)
    assert notes == [True, False, False]

    gate.release.set()
    player.request_stop()
    wait_until_stopped(player)


def test_on_status_fires_for_destination_loop_and_motion_toggles():
    # Every live toggle endpoint notifies so the pushed UI matches the
    # state the next status() call reports.
    notes = []
    gate = GatedSleep()
    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=gate,
        clock=lambda: 0.0,
        plan_leg=lambda lat, lon, rng, speed: [(lat, lon), (lat + 0.002, lon)],
        on_status=lambda: notes.append(True),
    )

    player.start("UDID", 35.0, 139.0, 36.0)
    assert gate.entered.wait(timeout=2.0)
    notes.clear()

    player.set_destination((35.05, 139.05))
    player.set_loop(True)
    player.set_natural_motion(True)
    player.set_stationary_drift(True)
    player.set_stationary_drift(False)
    player.replan()
    assert len(notes) == 6

    gate.release.set()
    player.request_stop()
    wait_until_stopped(player)


def test_on_status_fires_when_the_run_finishes():
    # The finish notification carries the stopped status: the frontend
    # resets the run UI from it instead of waiting for a poll.
    snapshots = []
    stopper = StopAfter(3)
    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
        on_status=lambda: snapshots.append(player.status()["running"]),
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0)
    wait_until_stopped(player)
    # The finish notification can still be in flight when the run flag
    # flips: wait for the last snapshot to report stopped.
    wait_for(lambda: snapshots and snapshots[-1] is False)
    # The pushes before the finish reported a running run.
    assert any(snapshots[:-1])


def test_a_raising_status_listener_never_crashes_the_run():
    # A broken listener must not take the simulation thread down: the
    # run keeps stepping and ends without an error.
    def broken():
        raise RuntimeError("listener boom")

    setter = RecordingSetter()
    stopper = StopAfter(3)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
        on_status=broken,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0)
    wait_until_stopped(player)

    status = player.status()
    assert status["running"] is False
    assert status["error"] is None
    assert len(setter.calls) == 4  # the start position plus three steps


# --- higher speed cap, step interval, remaining distance and ETA ---------


def test_speed_accepts_up_to_160_kmh_and_rejects_more():
    player = MovementSimulation(set_position=RecordingSetter())

    player.set_speed(160.0)
    assert player.status()["speed_kmh"] == 160.0

    with pytest.raises(ValueError):
        player.set_speed(160.5)
    assert player.status()["speed_kmh"] == 160.0


def test_start_accepts_a_custom_step_seconds():
    # 36 km/h = 10 m/s, so a 2 s step advances 20 m instead of the
    # default 3 s step's 30 m.
    setter = RecordingSetter()
    stopper = StopAfter(2)
    player = MovementSimulation(
        set_position=setter,
        rng=random.Random(1),
        sleep=stopper,
        clock=lambda: 0.0,
    )
    stopper.player = player

    player.start("UDID", 35.0, 139.0, 36.0, step_seconds=2.0)
    wait_until_stopped(player)

    status = player.status()
    assert status["distance_m"] == pytest.approx(40.0)
    assert status["step_seconds"] == 2.0


def test_start_rejects_step_seconds_out_of_range():
    player = MovementSimulation(set_position=RecordingSetter())

    for bad in (STEP_MIN_SECONDS - 0.5, STEP_MAX_SECONDS + 0.5, -1.0):
        with pytest.raises(ValueError):
            player.start("UDID", 35.0, 139.0, 36.0, step_seconds=bad)
    assert player.status()["running"] is False


def test_set_step_seconds_updates_the_run_live():
    gate = GatedSleep()
    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=gate,
        clock=lambda: 0.0,
    )

    player.start("UDID", 35.0, 139.0, 36.0)
    assert gate.entered.wait(timeout=2.0)
    assert player.status()["step_seconds"] == STEP_SECONDS

    player.set_step_seconds(5.0)
    assert player.status()["step_seconds"] == 5.0

    for bad in (STEP_MIN_SECONDS - 0.5, STEP_MAX_SECONDS + 0.5, -1.0):
        with pytest.raises(ValueError):
            player.set_step_seconds(bad)
    assert player.status()["step_seconds"] == 5.0

    player.request_stop()
    gate.release.set()
    wait_until_stopped(player)


def test_remaining_distance_and_eta_for_a_routed_route():
    # A multi-waypoint run reports the rest of the active leg plus the
    # straight-line hops between the waypoints still ahead.
    waypoints = [(35.001, 139.0), (35.002, 139.0)]
    gate = GatedSleep()
    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=gate,
        clock=lambda: 0.0,
        plan_dest=lambda lat, lon, dlat, dlon, speed: [(lat, lon), (dlat, dlon)],
    )

    player.start("UDID", 35.0, 139.0, 36.0, waypoints=waypoints)
    assert gate.entered.wait(timeout=2.0)

    expected = (
        haversine_m((35.0, 139.0), waypoints[0])
        + haversine_m(waypoints[0], waypoints[1])
    )
    status = player.status()
    assert status["udid"] == "UDID"
    assert status["remaining_m"] == pytest.approx(expected)
    assert status["eta_s"] == pytest.approx(expected / (36.0 / 3.6))

    # One step closes the remaining distance; the run is still running.
    gate.release.set()
    wait_for(lambda: player.status()["distance_m"] > 0.0)
    later = player.status()
    assert later["remaining_m"] < expected
    assert later["remaining_m"] > 0.0

    player.request_stop()
    gate.release.set()
    wait_until_stopped(player)

    stopped = player.status()
    assert stopped["remaining_m"] is None
    assert stopped["eta_s"] is None
    assert stopped["udid"] is None


def test_remaining_distance_and_eta_for_a_gpx_route():
    points = [(35.0, 139.0), (35.001, 139.0), (35.002, 139.0)]
    total = (
        haversine_m(points[0], points[1]) + haversine_m(points[1], points[2])
    )
    gate = GatedSleep()
    player = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=gate,
        clock=lambda: 0.0,
    )

    player.start("UDID", 35.0, 139.0, 36.0, gpx_points=points)
    assert gate.entered.wait(timeout=2.0)

    status = player.status()
    assert status["following_roads"] is True
    assert status["remaining_m"] == pytest.approx(total)
    assert status["eta_s"] == pytest.approx(total / (36.0 / 3.6))

    player.request_stop()
    gate.release.set()
    wait_until_stopped(player)
    assert player.status()["remaining_m"] is None


def test_remaining_distance_is_none_for_free_roam_stationary_drift_and_idle():
    player = MovementSimulation(set_position=RecordingSetter())
    assert player.status()["remaining_m"] is None
    assert player.status()["eta_s"] is None
    assert player.status()["udid"] is None

    roam_gate = GatedSleep()
    roam = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=roam_gate,
        clock=lambda: 0.0,
    )
    roam.start("UDID", 35.0, 139.0, 36.0)
    assert roam_gate.entered.wait(timeout=2.0)
    assert roam.status()["remaining_m"] is None
    assert roam.status()["eta_s"] is None
    assert roam.status()["udid"] == "UDID"
    roam.request_stop()
    roam_gate.release.set()
    wait_until_stopped(roam)

    drift_gate = GatedSleep()
    drift = MovementSimulation(
        set_position=RecordingSetter(),
        rng=random.Random(1),
        sleep=drift_gate,
        clock=lambda: 0.0,
    )
    drift.start("UDID", 35.0, 139.0, 36.0, stationary_drift=True)
    assert drift_gate.entered.wait(timeout=2.0)
    assert drift.status()["remaining_m"] is None
    assert drift.status()["eta_s"] is None
    drift.request_stop()
    drift_gate.release.set()
    wait_until_stopped(drift)
