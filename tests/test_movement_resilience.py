"""Movement simulation position pushes: retries and the locked-device hint."""

import random
import time

from set_geo_loc.movement import MovementSimulation
from set_geo_loc.devicectl import DeviceCtlError

from test_movement import FakeClock, wait_until_stopped


def make_player(setter):
    return MovementSimulation(
        set_position=setter,
        rng=random.Random(0),
        sleep=lambda seconds: None,
        clock=FakeClock(),
    )


def test_position_push_retries_before_stopping():
    calls = []

    def setter(udid, latitude, longitude):
        calls.append((latitude, longitude))
        if len(calls) == 1:
            raise DeviceCtlError("connection blip")

    player = make_player(setter)
    player.start("udid-1", 35.0, 139.0, 10)
    deadline = time.monotonic() + 5.0
    while len(calls) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    player.request_stop()
    wait_until_stopped(player)
    assert len(calls) >= 2
    assert player.status()["error"] is None


def test_connection_failure_appends_unlock_hint():
    def setter(udid, latitude, longitude):
        raise DeviceCtlError(
            "A connection to a remote process could not be established. "
            "XPC connection to remoteService was unavailable."
        )

    player = make_player(setter)
    player.start("udid-1", 35.0, 139.0, 10)
    wait_until_stopped(player)
    error = player.status()["error"]
    assert error is not None
    assert "unlocked" in error