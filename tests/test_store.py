"""Tests for the saved-location store: validation, add/remove, persistence,
SQL filtering and sorting, pagination, and the move off the JSON file."""

from datetime import datetime, timezone
import json
import sqlite3

import pytest

from set_geo_loc.store import (
    DEFAULT_PAGE_SIZE, HISTORY_LIMIT, MAX_PAGE_SIZE, LocationStore, StoreError,
)

ZONE = "Asia/Tokyo"


def zone_lookup(latitude, longitude):
    """A fixed lookup, so tests never depend on the real zone database."""
    return ZONE


def make_store(path, tz_lookup=None):
    """A store on path with a deterministic timezone lookup."""
    return LocationStore(path, tz_lookup=tz_lookup or zone_lookup)


def names(result):
    """The names of the records in a query result."""
    return [record["name"] for record in result["items"]]


def edit_row(path, sql, parameters=()):
    """Write to the database directly, the way a corrupt file would."""
    conn = sqlite3.connect(path)
    try:
        conn.execute(sql, parameters)
        conn.commit()
    finally:
        conn.close()


def legacy_json(tmp_path, records):
    """Write an older locations.json next to the database path."""
    path = tmp_path / "locations.json"
    path.write_text(json.dumps(records), encoding="utf-8")
    return path


def test_add_and_list_roundtrip(tmp_path):
    store = make_store(tmp_path / "locations.db")

    store.add("Tokyo", 35.6762, 139.6503)

    records = store.list()
    assert len(records) == 1
    record = records[0]
    assert record["name"] == "Tokyo"
    assert record["latitude"] == 35.6762
    assert record["longitude"] == 139.6503
    assert isinstance(record["id"], str) and record["id"]


def test_change_token_tracks_file_edits(tmp_path):
    path = tmp_path / "locations.db"
    store = make_store(path)
    assert store.change_token() == "missing"

    store.add("Tokyo", 35.6762, 139.6503)
    after_add = store.change_token()
    store.remove(store.list()[0]["id"])
    after_remove = store.change_token()

    assert after_add != after_remove
    assert make_store(path).change_token() == after_remove


def test_concurrent_adds_do_not_clobber_each_other(tmp_path):
    import threading

    path = tmp_path / "locations.db"
    store = make_store(path)
    threads = [
        threading.Thread(target=store.add, args=(f"loc-{i}", 0.0, float(i)))
        for i in range(20)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    reloaded = make_store(path).list()
    assert sorted(r["name"] for r in reloaded) == sorted(
        f"loc-{i}" for i in range(20)
    )


def test_persist_and_reload_roundtrip(tmp_path):
    path = tmp_path / "locations.db"
    make_store(path).add("Tokyo", 35.6762, 139.6503)
    make_store(path).add("Dublin", 53.3498, -6.2603)

    reloaded = make_store(path).list()

    assert [r["name"] for r in reloaded] == ["Tokyo", "Dublin"]


def test_missing_file_lists_empty(tmp_path):
    assert make_store(tmp_path / "locations.db").list() == []


def test_remove_deletes_only_the_target(tmp_path):
    store = make_store(tmp_path / "locations.db")
    store.add("Tokyo", 35.6762, 139.6503)
    drop = store.add("Dublin", 53.3498, -6.2603)

    store.remove(drop["id"])

    assert [r["name"] for r in store.list()] == ["Tokyo"]


def test_remove_unknown_id_raises(tmp_path):
    store = make_store(tmp_path / "locations.db")

    with pytest.raises(StoreError, match="not found"):
        store.remove("no-such-id")


def test_remove_persists(tmp_path):
    path = tmp_path / "locations.db"
    store = make_store(path)
    record = store.add("Tokyo", 35.6762, 139.6503)
    store.remove(record["id"])

    assert make_store(path).list() == []


def test_update_renames_and_moves_but_keeps_the_id(tmp_path):
    store = make_store(tmp_path / "locations.db")
    record = store.add("Tokyo", 35.6762, 139.6503)

    updated = store.update(record["id"], "  Osaka  ", 34.6812, 135.5674)

    assert updated["id"] == record["id"]
    assert updated["name"] == "Osaka"
    assert updated["latitude"] == 34.6812
    assert store.list()[0]["name"] == "Osaka"


def test_update_rejects_unknown_id_and_blank_name(tmp_path):
    store = make_store(tmp_path / "locations.db")
    record = store.add("Tokyo", 35.6762, 139.6503)

    with pytest.raises(StoreError, match="not found"):
        store.update("no-such-id", "Osaka", 34.68, 135.57)
    with pytest.raises(StoreError, match="[Nn]ame"):
        store.update(record["id"], "  ", 34.68, 135.57)


@pytest.mark.parametrize("name", ["", "   "])
def test_add_rejects_blank_names(tmp_path, name):
    store = make_store(tmp_path / "locations.db")

    with pytest.raises(StoreError, match="[Nn]ame"):
        store.add(name, 0.0, 0.0)


@pytest.mark.parametrize(
    "latitude, longitude",
    [
        (90.001, 0.0),
        (-90.001, 0.0),
        (0.0, 180.001),
        (0.0, -180.001),
        (float("nan"), 0.0),
        (0.0, float("inf")),
        ("35.6", 0.0),
        (None, 0.0),
        (True, 0.0),
    ],
)
def test_add_rejects_out_of_range_or_non_numeric_coordinates(tmp_path, latitude, longitude):
    store = make_store(tmp_path / "locations.db")

    with pytest.raises(StoreError):
        store.add("X", latitude, longitude)


def test_add_accepts_boundary_coordinates(tmp_path):
    store = make_store(tmp_path / "locations.db")

    store.add("Poles", 90, -180)
    store.add("Other", -90, 180)

    assert len(store.list()) == 2


def test_save_leaves_no_sidecar_files(tmp_path):
    path = tmp_path / "locations.db"
    store = make_store(path)
    store.add("Tokyo", 35.6762, 139.6503)
    store.remove(store.list()[0]["id"])

    assert [p.name for p in tmp_path.iterdir()] == ["locations.db"]


def test_corrupt_database_file_raises(tmp_path):
    path = tmp_path / "locations.db"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(StoreError, match="Could not read"):
        make_store(path).list()


@pytest.mark.parametrize("column, value", [("latitude", 99.0), ("name", "   ")])
def test_malformed_row_in_database_raises(tmp_path, column, value):
    path = tmp_path / "locations.db"
    make_store(path).add("Tokyo", 35.6762, 139.6503)

    edit_row(path, f"UPDATE locations SET {column} = ?", (value,))

    with pytest.raises(StoreError, match="malformed"):
        make_store(path).list()


def test_schema_creates_the_routes_table(tmp_path):
    path = tmp_path / "locations.db"
    make_store(path).add("Tokyo", 35.6762, 139.6503)

    conn = sqlite3.connect(path)
    try:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(routes)")]
    finally:
        conn.close()

    assert columns == ["id", "name", "waypoints_json", "created_at"]


# --- timezone stored with the record -----------------------------------


def test_add_stores_the_resolved_timezone(tmp_path):
    path = tmp_path / "locations.db"

    record = make_store(path).add("Tokyo", 35.6762, 139.6503)

    assert record["timezone"] == ZONE
    assert make_store(path).list()[0]["timezone"] == ZONE


def test_update_resolves_the_timezone_for_the_new_position(tmp_path):
    path = tmp_path / "locations.db"
    store = make_store(
        path, tz_lookup=lambda latitude, longitude: "north" if latitude > 0 else "south"
    )
    record = store.add("Tokyo", 35.6762, 139.6503)

    updated = store.update(record["id"], "Sydney", -33.8688, 151.2093)

    assert updated["timezone"] == "south"
    assert make_store(path).list()[0]["timezone"] == "south"


def test_import_records_stores_the_resolved_timezone(tmp_path):
    store = make_store(tmp_path / "locations.db")

    store.import_records([
        {"name": "Tokyo", "latitude": 35.6762, "longitude": 139.6503},
    ])

    assert store.list()[0]["timezone"] == ZONE


def test_a_missing_timezone_is_stored_and_not_looked_up_again(tmp_path):
    path = tmp_path / "locations.db"
    calls = []

    def lookup(latitude, longitude):
        calls.append((latitude, longitude))
        return None

    store = make_store(path, tz_lookup=lookup)
    record = store.add("Ocean", 0.0, 0.0)

    assert record["timezone"] is None
    assert store.list()[0]["timezone"] is None
    assert names(store.query()) == ["Ocean"]
    assert store.query()["items"][0]["timezone"] is None
    # Open ocean has no zone, and that is a stored answer, not a missing
    # one: reads must not pay for another lookup.
    assert calls == [(0.0, 0.0)]


# --- import records ------------------------------------------------------


def test_import_records_appends_valid_records_with_fresh_ids(tmp_path):
    path = tmp_path / "locations.db"
    store = make_store(path)
    existing = store.add("Tokyo", 35.6762, 139.6503)

    result = store.import_records([
        {"name": "  Dublin  ", "latitude": 53.3498, "longitude": -6.2603},
        # An id from the file is ignored: imported ids are regenerated.
        {"id": existing["id"], "name": "Osaka", "latitude": 34.6812,
         "longitude": 135.5674},
    ])

    assert result == {"added": 2, "skipped": 0}
    records = store.list()
    assert [r["name"] for r in records] == ["Tokyo", "Dublin", "Osaka"]
    assert len({r["id"] for r in records}) == 3
    assert all(r["id"] != existing["id"] for r in records[1:])
    assert make_store(path).list() == records


def test_import_records_skips_duplicates_in_store_and_within_the_list(tmp_path):
    store = make_store(tmp_path / "locations.db")
    store.add("Tokyo", 35.6762, 139.6503)

    result = store.import_records([
        # Whitespace and an identical repeat do not make new locations.
        {"name": " Tokyo ", "latitude": 35.6762, "longitude": 139.6503},
        {"name": "Tokyo", "latitude": 35.6762, "longitude": 139.6503},
        # A repeated new entry is imported once.
        {"name": "Dublin", "latitude": 53.3498, "longitude": -6.2603},
        {"name": "Dublin", "latitude": 53.3498, "longitude": -6.2603},
    ])

    assert result == {"added": 1, "skipped": 3}
    assert [r["name"] for r in store.list()] == ["Tokyo", "Dublin"]


def test_import_records_of_an_empty_list_changes_nothing(tmp_path):
    path = tmp_path / "locations.db"
    store = make_store(path)
    store.add("Tokyo", 35.6762, 139.6503)
    before = store.list()

    assert store.import_records([]) == {"added": 0, "skipped": 0}
    assert store.list() == before
    assert [p.name for p in tmp_path.iterdir()] == ["locations.db"]


@pytest.mark.parametrize("incoming", [
    "not a list",
    {"name": "Tokyo", "latitude": 35.6762, "longitude": 139.6503},
    None,
    42,
])
def test_import_records_rejects_non_list_input(tmp_path, incoming):
    store = make_store(tmp_path / "locations.db")
    store.add("Tokyo", 35.6762, 139.6503)

    with pytest.raises(StoreError):
        store.import_records(incoming)

    assert len(store.list()) == 1


@pytest.mark.parametrize("entry", [
    "Tokyo",                                       # not an object
    [],                                            # not an object
    {"latitude": 35.6762, "longitude": 139.6503},  # no name
    {"name": "   ", "latitude": 35.6762, "longitude": 139.6503},
    {"name": "X", "latitude": 99.0, "longitude": 0.0},
    {"name": "X", "latitude": "35.6762", "longitude": 0.0},
    {"name": "X", "latitude": 35.6762},            # no longitude
])
def test_import_records_rejects_malformed_entries_without_partial_writes(tmp_path, entry):
    path = tmp_path / "locations.db"
    store = make_store(path)
    store.add("Tokyo", 35.6762, 139.6503)

    with pytest.raises(StoreError):
        # A valid entry before the bad one must not be written either.
        store.import_records([
            {"name": "Dublin", "latitude": 53.3498, "longitude": -6.2603},
            entry,
        ])

    assert [r["name"] for r in store.list()] == ["Tokyo"]
    assert make_store(path).list() == store.list()


# --- migration off the older JSON file -----------------------------------


def test_legacy_json_is_imported_once_and_renamed(tmp_path):
    path = tmp_path / "locations.db"
    legacy_json(tmp_path, [
        {"id": "a1", "name": "Paris", "latitude": 48.8566, "longitude": 2.3522},
        {"id": "a2", "name": "  Rome  ", "latitude": 41.9028, "longitude": 12.4964},
    ])

    records = make_store(path).list()

    assert [(r["id"], r["name"]) for r in records] == [("a1", "Paris"), ("a2", "Rome")]
    assert all(r["timezone"] == ZONE for r in records)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "locations.db", "locations.json.migrated",
    ]


def test_migrated_records_are_not_reimported_after_a_delete(tmp_path):
    path = tmp_path / "locations.db"
    legacy_json(tmp_path, [
        {"id": "a1", "name": "Paris", "latitude": 48.8566, "longitude": 2.3522},
    ])
    store = make_store(path)
    store.remove(store.list()[0]["id"])

    assert make_store(path).list() == []
    assert (tmp_path / "locations.json.migrated").is_file()


def test_an_existing_database_is_not_replaced_by_the_json_file(tmp_path):
    path = tmp_path / "locations.db"
    make_store(path).add("Tokyo", 35.6762, 139.6503)
    legacy_json(tmp_path, [
        {"id": "a1", "name": "Paris", "latitude": 48.8566, "longitude": 2.3522},
    ])

    assert [r["name"] for r in make_store(path).list()] == ["Tokyo"]
    assert (tmp_path / "locations.json").is_file()


@pytest.mark.parametrize("raw, match", [
    ("{not json", "Could not read"),
    (json.dumps({"id": "a1"}), "malformed"),
    (json.dumps([{"name": "No id", "latitude": 1.0, "longitude": 2.0}]), "malformed"),
    (json.dumps([{"id": "a1", "name": "  ", "latitude": 1.0, "longitude": 2.0}]), "malformed"),
    (json.dumps([
        {"id": "a1", "name": "Paris", "latitude": 48.8566, "longitude": 2.3522},
        {"id": "a1", "name": "Rome", "latitude": 41.9028, "longitude": 12.4964},
    ]), "malformed"),
])
def test_unreadable_legacy_json_raises_and_leaves_it_alone(tmp_path, raw, match):
    path = tmp_path / "locations.db"
    legacy = tmp_path / "locations.json"
    legacy.write_text(raw, encoding="utf-8")

    with pytest.raises(StoreError, match=match):
        make_store(path).list()

    # Nothing was imported and nothing was renamed: the next start retries.
    assert legacy.is_file()
    assert not path.exists()


# --- query: filter, sort, page -------------------------------------------


def test_query_filters_on_name_and_timezone(tmp_path):
    store = make_store(
        tmp_path / "locations.db",
        # Split on longitude, so no zone name collides with a place name.
        tz_lookup=lambda latitude, longitude: (
            "Asia/Tokyo" if longitude > 0 else "Europe/Dublin"
        ),
    )
    store.add("Tokyo Tower", 35.6762, 139.6503)
    store.add("Osaka Castle", 34.6812, 135.5674)
    store.add("Dublin Port", 53.3498, -6.2603)

    assert names(store.query("tower")) == ["Tokyo Tower"]
    # Case does not matter, on either side of the match.
    assert names(store.query("TOWER")) == ["Tokyo Tower"]
    assert names(store.query("  dublin  ")) == ["Dublin Port"]
    # The timezone is searched too, so a zone name finds its points.
    assert names(store.query("asia/tokyo")) == ["Tokyo Tower", "Osaka Castle"]
    assert names(store.query("tokyo")) == ["Tokyo Tower", "Osaka Castle"]
    assert store.query("nowhere")["total"] == 0


def test_query_treats_like_metacharacters_as_literal_text(tmp_path):
    store = make_store(tmp_path / "locations.db")
    store.add("100% Bank", 35.0, 139.0)
    store.add("a_b Lane", 35.1, 139.1)
    store.add("AXB Lane", 35.2, 139.2)

    # Unescaped, "%" would match every row and "_" any single character.
    assert names(store.query("%")) == ["100% Bank"]
    assert names(store.query("100%")) == ["100% Bank"]
    assert names(store.query("a_b")) == ["a_b Lane"]
    assert names(store.query("back\\slash")) == []


def test_query_sorts_by_name_ignoring_case(tmp_path):
    store = make_store(tmp_path / "locations.db")
    store.add("tokyo", 35.6762, 139.6503)
    store.add("DUBLIN", 53.3498, -6.2603)
    store.add("Osaka", 34.6812, 135.5674)

    assert names(store.query(sort_key="name")) == ["DUBLIN", "Osaka", "tokyo"]
    assert names(store.query(sort_key="name", sort_ascending=False)) == [
        "tokyo", "Osaka", "DUBLIN",
    ]


def test_query_sorts_by_latitude_and_longitude(tmp_path):
    store = make_store(tmp_path / "locations.db")
    store.add("Tokyo", 35.6762, 139.6503)
    store.add("Osaka", 34.6812, 135.5674)
    store.add("Dublin", 53.3498, -6.2603)

    assert names(store.query(sort_key="latitude")) == ["Osaka", "Tokyo", "Dublin"]
    assert names(store.query(sort_key="longitude", sort_ascending=False)) == [
        "Tokyo", "Osaka", "Dublin",
    ]


def test_query_sorts_by_timezone_and_keeps_no_zone_last(tmp_path):
    store = make_store(
        tmp_path / "locations.db",
        tz_lookup=lambda latitude, longitude: (
            "Asia/Tokyo" if longitude > 100
            else "Europe/Paris" if longitude > 0 else None
        ),
    )
    store.add("Ocean", 0.0, 0.0)
    store.add("Paris", 48.8566, 2.3522)
    store.add("Tokyo", 35.6762, 139.6503)

    assert names(store.query(sort_key="timezone")) == ["Tokyo", "Paris", "Ocean"]
    # A point with no zone stays last in both directions.
    assert names(store.query(sort_key="timezone", sort_ascending=False)) == [
        "Paris", "Tokyo", "Ocean",
    ]


def test_query_sorts_by_local_time_respecting_dst_and_keeps_no_zone_last(tmp_path):
    zones = {
        0.0: None,
        139.6503: "Asia/Tokyo",
        -6.2603: "Europe/Dublin",
        -21.9426: "Atlantic/Reykjavik",
        -74.0060: "America/New_York",
    }
    store = make_store(
        tmp_path / "locations.db",
        tz_lookup=lambda latitude, longitude: zones[longitude],
    )
    store.add("Ocean", 0.0, 0.0)
    store.add("Tokyo", 35.6762, 139.6503)
    store.add("Dublin", 53.3498, -6.2603)
    store.add("Reykjavik", 64.1466, -21.9426)
    store.add("New York", 40.7128, -74.0060)

    winter = datetime(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
    summer = datetime(2025, 7, 15, 12, 0, 0, tzinfo=timezone.utc)

    # Winter: Dublin and Reykjavik tie at UTC+0, broken by seq.
    assert names(store.query(sort_key="local_time", now=winter)) == [
        "New York", "Dublin", "Reykjavik", "Tokyo", "Ocean",
    ]
    assert names(store.query(sort_key="local_time", sort_ascending=False, now=winter)) == [
        "Tokyo", "Dublin", "Reykjavik", "New York", "Ocean",
    ]
    # Summer: Dublin moves to UTC+1 and sorts after Reykjavik (UTC+0).
    assert names(store.query(sort_key="local_time", now=summer)) == [
        "New York", "Reykjavik", "Dublin", "Tokyo", "Ocean",
    ]
    assert names(store.query(sort_key="local_time", sort_ascending=False, now=summer)) == [
        "Tokyo", "Dublin", "Reykjavik", "New York", "Ocean",
    ]


@pytest.mark.parametrize("sort_key", [None, "", "name;", "DROP TABLE locations"])
def test_query_with_an_unknown_sort_key_keeps_insertion_order(tmp_path, sort_key):
    store = make_store(tmp_path / "locations.db")
    store.add("Tokyo", 35.6762, 139.6503)
    store.add("Osaka", 34.6812, 135.5674)

    assert names(store.query(sort_key=sort_key)) == ["Tokyo", "Osaka"]


def test_query_returns_the_page_and_the_totals(tmp_path):
    store = make_store(tmp_path / "locations.db")
    for index in range(5):
        store.add(f"loc-{index}", float(index), float(index))

    first = store.query(page=1, page_size=2)
    last = store.query(page=3, page_size=2)

    assert (first["total"], first["page"], first["page_size"], first["total_pages"]) == (
        5, 1, 2, 3,
    )
    assert names(first) == ["loc-0", "loc-1"]
    assert names(last) == ["loc-4"]
    assert last["page"] == 3


def test_query_defaults_to_one_page_of_the_default_size(tmp_path):
    store = make_store(tmp_path / "locations.db")
    for index in range(30):
        store.add(f"loc-{index}", float(index), float(index))

    result = store.query()

    assert (result["page"], result["page_size"], result["total_pages"]) == (
        1, DEFAULT_PAGE_SIZE, 2,
    )
    assert len(result["items"]) == DEFAULT_PAGE_SIZE


@pytest.mark.parametrize("page, page_size, expected", [
    (0, 2, (1, 2)),
    (-3, 2, (1, 2)),
    (99, 2, (3, 2)),
    (1, 0, (1, 1)),
    (1, -1, (1, 1)),
    (1, MAX_PAGE_SIZE + 1, (1, MAX_PAGE_SIZE)),
    ("2", "2", (2, 2)),
])
def test_query_clamps_page_and_page_size(tmp_path, page, page_size, expected):
    store = make_store(tmp_path / "locations.db")
    for index in range(5):
        store.add(f"loc-{index}", float(index), float(index))

    result = store.query(page=page, page_size=page_size)

    assert (result["page"], result["page_size"]) == expected
    assert result["items"], "a clamped page still returns rows"


def test_query_on_an_empty_store(tmp_path):
    result = make_store(tmp_path / "locations.db").query()

    assert result == {
        "items": [], "total": 0, "page": 1,
        "page_size": DEFAULT_PAGE_SIZE, "total_pages": 1,
    }

# --- routes --------------------------------------------------------------


def test_add_route_and_list_roundtrip(tmp_path):
    store = make_store(tmp_path / "locations.db")

    route = store.add_route("  Morning loop  ", [[35.6762, 139.6503], [35.68, 139.66]])

    assert route["name"] == "Morning loop"
    assert route["waypoints"] == [[35.6762, 139.6503], [35.68, 139.66]]
    assert isinstance(route["id"], str) and route["id"]
    assert isinstance(route["created_at"], int)
    assert store.list_routes() == [route]


def test_add_route_normalizes_int_and_tuple_coordinates(tmp_path):
    store = make_store(tmp_path / "locations.db")

    route = store.add_route("Loop", ((35, 139), (36, 140)))

    assert route["waypoints"] == [[35.0, 139.0], [36.0, 140.0]]
    assert all(isinstance(v, float) for pair in route["waypoints"] for v in pair)


def test_list_routes_is_newest_first(tmp_path):
    store = make_store(tmp_path / "locations.db")
    first = store.add_route("first", [[1.0, 1.0]])
    second = store.add_route("second", [[2.0, 2.0]])
    third = store.add_route("third", [[3.0, 3.0]])

    assert [r["id"] for r in store.list_routes()] == [
        third["id"], second["id"], first["id"],
    ]


def test_list_routes_orders_by_created_at_then_rowid(tmp_path):
    path = tmp_path / "locations.db"
    store = make_store(path)
    older = store.add_route("older", [[1.0, 1.0]])
    newer = store.add_route("newer", [[2.0, 2.0]])

    edit_row(path, "UPDATE routes SET created_at = ? WHERE id = ?", (100, older["id"]))
    edit_row(path, "UPDATE routes SET created_at = ? WHERE id = ?", (200, newer["id"]))

    assert [r["name"] for r in store.list_routes()] == ["newer", "older"]


def test_routes_persist_across_reload(tmp_path):
    path = tmp_path / "locations.db"
    route = make_store(path).add_route("Loop", [[35.6762, 139.6503]])

    assert make_store(path).list_routes() == [route]


def test_update_route_rename_keeps_waypoints_and_created_at(tmp_path):
    store = make_store(tmp_path / "locations.db")
    route = store.add_route("Loop", [[35.6762, 139.6503]])

    updated = store.update_route(route["id"], "  Renamed  ")

    assert updated["id"] == route["id"]
    assert updated["name"] == "Renamed"
    assert updated["waypoints"] == route["waypoints"]
    assert updated["created_at"] == route["created_at"]
    assert store.list_routes() == [updated]


def test_update_route_replaces_waypoints(tmp_path):
    store = make_store(tmp_path / "locations.db")
    route = store.add_route("Loop", [[35.6762, 139.6503]])

    updated = store.update_route(route["id"], "Loop", [[1.0, 2.0], [3.0, 4.0]])

    assert updated["waypoints"] == [[1.0, 2.0], [3.0, 4.0]]
    assert updated["created_at"] == route["created_at"]
    assert store.list_routes()[0]["waypoints"] == [[1.0, 2.0], [3.0, 4.0]]


def test_remove_route_deletes_only_the_target(tmp_path):
    store = make_store(tmp_path / "locations.db")
    keep = store.add_route("keep", [[1.0, 1.0]])
    drop = store.add_route("drop", [[2.0, 2.0]])

    store.remove_route(drop["id"])

    assert [r["id"] for r in store.list_routes()] == [keep["id"]]


def test_remove_route_persists(tmp_path):
    path = tmp_path / "locations.db"
    store = make_store(path)
    route = store.add_route("Loop", [[1.0, 1.0]])
    store.remove_route(route["id"])

    assert make_store(path).list_routes() == []


def test_routes_and_locations_coexist(tmp_path):
    store = make_store(tmp_path / "locations.db")
    store.add("Tokyo", 35.6762, 139.6503)
    route = store.add_route("Loop", [[1.0, 1.0]])

    store.remove_route(route["id"])

    assert [r["name"] for r in store.list()] == ["Tokyo"]
    assert store.list_routes() == []


@pytest.mark.parametrize("name", ["", "   ", None, 42])
def test_add_route_rejects_empty_name(tmp_path, name):
    store = make_store(tmp_path / "locations.db")

    with pytest.raises(StoreError, match="Route name"):
        store.add_route(name, [[1.0, 1.0]])


@pytest.mark.parametrize("waypoints", [
    [],
    (),
    "35.0,139.0",
    None,
    [[1.0]],
    [[1.0, 2.0, 3.0]],
    [[1.0, "east"]],
    [[True, 2.0]],
    [[91.0, 0.0]],
    [[0.0, 181.0]],
    [[float("nan"), 0.0]],
    [[0.0, float("inf")]],
    [1.0, 2.0],
])
def test_add_route_rejects_malformed_waypoints(tmp_path, waypoints):
    store = make_store(tmp_path / "locations.db")

    with pytest.raises(StoreError):
        store.add_route("Loop", waypoints)

    assert store.list_routes() == []


def test_update_route_rejects_bad_input_without_writing(tmp_path):
    store = make_store(tmp_path / "locations.db")
    route = store.add_route("Loop", [[1.0, 1.0]])

    with pytest.raises(StoreError, match="Route name"):
        store.update_route(route["id"], "   ")
    with pytest.raises(StoreError):
        store.update_route(route["id"], "Loop", [])
    with pytest.raises(StoreError):
        store.update_route(route["id"], "Loop", [[99.0, 0.0]])

    assert store.list_routes()[0]["waypoints"] == [[1.0, 1.0]]


@pytest.mark.parametrize("method", ["update_route", "remove_route"])
def test_route_missing_id_raises(tmp_path, method):
    store = make_store(tmp_path / "locations.db")

    with pytest.raises(StoreError, match="not found"):
        if method == "update_route":
            store.update_route("no-such-id", "Loop")
        else:
            store.remove_route("no-such-id")


@pytest.mark.parametrize("raw", ["{not json", "{}", "[]", "[1.0, 2.0]", "[[1.0]]"])
def test_corrupt_waypoints_json_raises(tmp_path, raw):
    path = tmp_path / "locations.db"
    store = make_store(path)
    store.add_route("Loop", [[1.0, 1.0]])
    edit_row(path, "UPDATE routes SET waypoints_json = ?", (raw,))

    with pytest.raises(StoreError, match="malformed"):
        make_store(path).list_routes()


# --- favorites and tags --------------------------------------------------

OLD_LOCATIONS_SCHEMA = """
CREATE TABLE locations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    timezone TEXT,
    seq INTEGER NOT NULL
);
"""


def test_an_older_database_gains_favorite_and_tags_columns(tmp_path):
    path = tmp_path / "locations.db"
    conn = sqlite3.connect(path)
    try:
        conn.executescript(OLD_LOCATIONS_SCHEMA)
        conn.execute(
            "INSERT INTO locations (id, name, latitude, longitude, timezone, seq)"
            " VALUES ('old-id', 'Tokyo', 35.6762, 139.6503, 'Asia/Tokyo', 1)"
        )
        conn.commit()
    finally:
        conn.close()

    store = make_store(path)

    record = store.list()[0]
    assert record["name"] == "Tokyo"
    assert record["favorite"] is False
    assert record["tags"] == []
    # The migration is idempotent: the next access is fine too.
    assert store.list()[0]["favorite"] is False


def test_add_stores_normalized_favorite_and_tags(tmp_path):
    path = tmp_path / "locations.db"
    store = make_store(path)

    record = store.add("Tokyo", 35.6762, 139.6503,
                       tags=" JP , japan , jp ", favorite=True)

    assert record["favorite"] is True
    assert record["tags"] == ["jp", "japan"]
    stored = make_store(path).list()[0]
    assert stored["favorite"] is True
    assert stored["tags"] == ["jp", "japan"]


def test_add_accepts_a_list_of_tags_and_defaults_to_none(tmp_path):
    store = make_store(tmp_path / "locations.db")

    listed = store.add("Tokyo", 35.0, 139.0, tags=["A", "b", "a"])
    plain = store.add("Dublin", 53.0, -6.0)

    assert listed["tags"] == ["a", "b"]
    assert plain["tags"] == []
    assert plain["favorite"] is False


@pytest.mark.parametrize("tags", [123, [1, 2], ["ok", 3], 4.5, {"jp"}])
def test_add_rejects_malformed_tags_without_writing(tmp_path, tags):
    path = tmp_path / "locations.db"
    store = make_store(path)

    with pytest.raises(StoreError):
        store.add("Tokyo", 35.0, 139.0, tags=tags)

    assert store.list() == []


def test_set_favorite_and_set_tags_return_the_updated_record(tmp_path):
    path = tmp_path / "locations.db"
    store = make_store(path)
    record = store.add("Tokyo", 35.6762, 139.6503)

    starred = store.set_favorite(record["id"], True)
    tagged = store.set_tags(record["id"], " JP , jp , asia ")

    assert starred["favorite"] is True
    assert starred["tags"] == []
    assert tagged["favorite"] is True
    assert tagged["tags"] == ["jp", "asia"]
    assert make_store(path).list()[0]["tags"] == ["jp", "asia"]


def test_set_favorite_and_set_tags_reject_an_unknown_id(tmp_path):
    store = make_store(tmp_path / "locations.db")

    with pytest.raises(StoreError, match="not found"):
        store.set_favorite("no-such-id", True)
    with pytest.raises(StoreError, match="not found"):
        store.set_tags("no-such-id", "jp")


def test_update_keeps_favorite_and_tags_when_omitted(tmp_path):
    store = make_store(tmp_path / "locations.db")
    record = store.add("Tokyo", 35.6762, 139.6503, tags="jp", favorite=True)

    moved = store.update(record["id"], "Osaka", 34.6812, 135.5674)

    assert moved["favorite"] is True
    assert moved["tags"] == ["jp"]


def test_update_replaces_favorite_and_tags_when_given(tmp_path):
    store = make_store(tmp_path / "locations.db")
    record = store.add("Tokyo", 35.6762, 139.6503, tags="jp", favorite=True)

    changed = store.update(record["id"], "Tokyo", 35.6762, 139.6503,
                           tags="asia, jp", favorite=False)

    assert changed["favorite"] is False
    assert changed["tags"] == ["asia", "jp"]


def test_list_tags_returns_sorted_unique_tags(tmp_path):
    store = make_store(tmp_path / "locations.db")
    store.add("Tokyo", 35.0, 139.0, tags="jp, asia")
    store.add("Osaka", 34.0, 135.0, tags=["jp", "asia"])
    store.add("Dublin", 53.0, -6.0)

    assert store.list_tags() == ["asia", "jp"]


def test_import_records_preserves_optional_favorite_and_tags(tmp_path):
    path = tmp_path / "locations.db"
    store = make_store(path)

    store.import_records([
        {"name": "Tokyo", "latitude": 35.6762, "longitude": 139.6503,
         "tags": ["JP", "asia"], "favorite": True},
        {"name": "Dublin", "latitude": 53.3498, "longitude": -6.2603},
    ])

    records = {r["name"]: r for r in make_store(path).list()}
    assert records["Tokyo"]["favorite"] is True
    assert records["Tokyo"]["tags"] == ["jp", "asia"]
    assert records["Dublin"]["favorite"] is False
    assert records["Dublin"]["tags"] == []


def test_import_records_rejects_bad_tags_without_writing(tmp_path):
    store = make_store(tmp_path / "locations.db")

    with pytest.raises(StoreError):
        store.import_records([
            {"name": "Tokyo", "latitude": 35.0, "longitude": 139.0},
            {"name": "Dublin", "latitude": 53.0, "longitude": -6.0,
             "tags": 42},
        ])

    assert store.list() == []


# --- query: tag and favorites filters ------------------------------------


def test_query_tag_matches_a_whole_tag_only(tmp_path):
    store = make_store(tmp_path / "locations.db")
    store.add("Japan", 35.0, 139.0, tags="jp")
    store.add("JPN", 36.0, 140.0, tags="jpn")
    store.add("Japan and Asia", 37.0, 141.0, tags="jp, asia")

    # "jp" is a whole tag; it must not match the "jpn" tag.
    assert names(store.query(tag="jp")) == ["Japan", "Japan and Asia"]
    assert names(store.query(tag="JPN")) == ["JPN"]
    assert names(store.query(tag="  jp  ")) == ["Japan", "Japan and Asia"]
    assert store.query(tag="missing")["total"] == 0


def test_query_filter_text_matches_tags(tmp_path):
    # No timezone, so only the tags can match the filter text.
    store = make_store(tmp_path / "locations.db", tz_lookup=lambda lat, lon: None)
    store.add("Tokyo", 35.6762, 139.6503, tags="jp, asia")
    store.add("Dublin", 53.3498, -6.2603, tags="europe")

    assert names(store.query("asia")) == ["Tokyo"]
    assert names(store.query("EUROPE")) == ["Dublin"]


def test_query_favorites_only_and_favorites_first(tmp_path):
    store = make_store(tmp_path / "locations.db")
    store.add("Tokyo", 35.0, 139.0)
    store.add("Osaka", 34.0, 135.0, favorite=True)
    store.add("Dublin", 53.0, -6.0)

    assert names(store.query(favorites_only=True)) == ["Osaka"]
    assert names(store.query(favorites_first=True)) == [
        "Osaka", "Tokyo", "Dublin",
    ]
    # favorites_first sorts the stars up, then keeps the usual order.
    assert names(store.query(sort_key="name", favorites_first=True)) == [
        "Osaka", "Dublin", "Tokyo",
    ]


# --- recent applied history ----------------------------------------------


def test_record_history_is_newest_first(tmp_path):
    store = make_store(tmp_path / "locations.db")

    store.record_history("Tokyo", 35.6762, 139.6503)
    store.record_history("Osaka", 34.6812, 135.5674)

    history = store.list_history()
    assert [entry["name"] for entry in history] == ["Osaka", "Tokyo"]
    assert history[0]["latitude"] == 34.6812
    assert isinstance(history[0]["applied_at"], int)
    assert history[0]["id"]


def test_record_history_deduplicates_and_bubbles_to_the_top(tmp_path):
    store = make_store(tmp_path / "locations.db")
    store.record_history("Tokyo", 35.6762, 139.6503)
    store.record_history("Osaka", 34.6812, 135.5674)

    store.record_history("Tokyo again", 35.6762, 139.6503)

    history = store.list_history()
    assert [entry["name"] for entry in history] == ["Tokyo again", "Osaka"]


def test_record_history_trimming_keeps_the_newest(tmp_path):
    path = tmp_path / "locations.db"
    store = make_store(path)
    for index in range(HISTORY_LIMIT + 3):
        store.record_history(f"loc-{index}", float(index), float(index))

    # The oldest rows are deleted, not only hidden by list_history's cap.
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(
            "SELECT name FROM history ORDER BY applied_at DESC, rowid DESC"
        ).fetchall()
    finally:
        conn.close()
    assert [row[0] for row in rows] == [
        f"loc-{index}" for index in range(HISTORY_LIMIT + 2, 2, -1)
    ]
    assert len(store.list_history()) == HISTORY_LIMIT
    assert store.list_history()[0]["name"] == f"loc-{HISTORY_LIMIT + 2}"
    assert store.list_history()[-1]["name"] == "loc-3"


def test_list_history_clamps_the_limit(tmp_path):
    store = make_store(tmp_path / "locations.db")
    for index in range(4):
        store.record_history(f"loc-{index}", float(index), float(index))

    assert len(store.list_history(limit=2)) == 2
    assert len(store.list_history(limit=0)) == 1
    assert len(store.list_history(limit=HISTORY_LIMIT + 5)) == 4


def test_record_history_falls_back_to_the_coordinates_when_the_name_is_blank(tmp_path):
    store = make_store(tmp_path / "locations.db")

    entry = store.record_history("   ", 1.23456, 2.34567)

    assert entry["name"] == "1.2346, 2.3457"
    assert store.list_history()[0]["name"] == "1.2346, 2.3457"


def test_record_history_rejects_bad_coordinates(tmp_path):
    store = make_store(tmp_path / "locations.db")

    with pytest.raises(StoreError):
        store.record_history("Nowhere", 99.0, 0.0)

    assert store.list_history() == []


def test_clear_history_deletes_every_row(tmp_path):
    store = make_store(tmp_path / "locations.db")
    store.record_history("Tokyo", 35.6762, 139.6503)

    store.clear_history()

    assert store.list_history() == []
