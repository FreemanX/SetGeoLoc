"""Tests for timezone lookup and local-time math."""

from datetime import datetime, timezone

from set_geo_loc import timezones


def test_tokyo_lookup():
    assert timezones.timezone_name(35.6762, 139.6503) == "Asia/Tokyo"


def test_dublin_lookup():
    assert timezones.timezone_name(53.3498, -6.2603) == "Europe/Dublin"


def test_ocean_lookup_yields_nautical_zone_with_inverted_sign():
    # Open ocean maps to a nautical Etc/GMT+n zone (sign inverted: +11 is
    # UTC-11). 12:00 UTC minus 11 hours is 01:00 the same day.
    name = timezones.timezone_name(0.0, -160.0)

    info = timezones.local_time_info(
        name, now=datetime(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
    )

    assert info["timezone"] == "Etc/GMT+11"
    assert info["utc_offset_minutes"] == -660
    assert info["local_time"] == "01:00:00"


def test_local_time_for_tokyo_at_a_fixed_utc_moment():
    now = datetime(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc)

    info = timezones.local_time_info("Asia/Tokyo", now=now)

    assert info == {
        "timezone": "Asia/Tokyo",
        "utc_offset_minutes": 540,
        "local_time": "21:00:00",
    }


def test_local_time_for_dublin_tracks_dst():
    winter = datetime(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
    summer = datetime(2025, 7, 15, 12, 0, 0, tzinfo=timezone.utc)

    assert timezones.local_time_info("Europe/Dublin", now=winter)[
        "utc_offset_minutes"
    ] == 0
    assert timezones.local_time_info("Europe/Dublin", now=summer)[
        "utc_offset_minutes"
    ] == 60


def test_unknown_timezone_falls_back_to_none_fields():
    info = timezones.local_time_info(None)

    assert info == {
        "timezone": None,
        "utc_offset_minutes": None,
        "local_time": None,
    }


def test_default_now_returns_aware_utc_moment():
    now = timezones.default_now()

    assert now.utcoffset().total_seconds() == 0


def test_local_time_defaults_to_now():
    info = timezones.local_time_info("Asia/Tokyo")

    assert info["utc_offset_minutes"] == 540
    assert len(info["local_time"]) == 8
