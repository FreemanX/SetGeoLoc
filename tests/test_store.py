"""Tests for the saved-location store: validation, add/remove, persistence."""

import pytest

from set_geo_loc.store import LocationStore, StoreError


def test_add_and_list_roundtrip(tmp_path):
    store = LocationStore(tmp_path / "locations.json")

    store.add("Tokyo", 35.6762, 139.6503)

    records = store.list()
    assert len(records) == 1
    record = records[0]
    assert record["name"] == "Tokyo"
    assert record["latitude"] == 35.6762
    assert record["longitude"] == 139.6503
    assert isinstance(record["id"], str) and record["id"]


def test_change_token_tracks_file_edits(tmp_path):
    path = tmp_path / "locations.json"
    store = LocationStore(path)
    before = store.change_token()

    store.add("Tokyo", 35.6762, 139.6503)
    after_add = store.change_token()
    store.remove(store.list()[0]["id"])
    after_remove = store.change_token()

    assert before != after_add
    assert after_add != after_remove
    assert LocationStore(path).change_token() == after_remove


def test_concurrent_adds_do_not_clobber_each_other(tmp_path):
    import threading

    store = LocationStore(tmp_path / "locations.json")
    threads = [
        threading.Thread(target=store.add, args=(f"loc-{i}", 0.0, float(i)))
        for i in range(20)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    reloaded = LocationStore(tmp_path / "locations.json").list()
    assert sorted(r["name"] for r in reloaded) == sorted(
        f"loc-{i}" for i in range(20)
    )


def test_persist_and_reload_roundtrip(tmp_path):
    path = tmp_path / "locations.json"
    LocationStore(path).add("Tokyo", 35.6762, 139.6503)
    LocationStore(path).add("Dublin", 53.3498, -6.2603)

    reloaded = LocationStore(path).list()

    assert [r["name"] for r in reloaded] == ["Tokyo", "Dublin"]


def test_missing_file_lists_empty(tmp_path):
    assert LocationStore(tmp_path / "locations.json").list() == []


def test_remove_deletes_only_the_target(tmp_path):
    store = LocationStore(tmp_path / "locations.json")
    keep = store.add("Tokyo", 35.6762, 139.6503)
    drop = store.add("Dublin", 53.3498, -6.2603)

    store.remove(drop["id"])

    assert [r["name"] for r in store.list()] == ["Tokyo"]


def test_remove_unknown_id_raises(tmp_path):
    store = LocationStore(tmp_path / "locations.json")

    with pytest.raises(StoreError, match="not found"):
        store.remove("no-such-id")


def test_remove_persists(tmp_path):
    path = tmp_path / "locations.json"
    store = LocationStore(path)
    record = store.add("Tokyo", 35.6762, 139.6503)
    store.remove(record["id"])

    assert LocationStore(path).list() == []


def test_update_renames_and_moves_but_keeps_the_id(tmp_path):
    store = LocationStore(tmp_path / "locations.json")
    record = store.add("Tokyo", 35.6762, 139.6503)

    updated = store.update(record["id"], "  Osaka  ", 34.6812, 135.5674)

    assert updated["id"] == record["id"]
    assert updated["name"] == "Osaka"
    assert updated["latitude"] == 34.6812
    assert store.list()[0]["name"] == "Osaka"


def test_update_rejects_unknown_id_and_blank_name(tmp_path):
    store = LocationStore(tmp_path / "locations.json")
    record = store.add("Tokyo", 35.6762, 139.6503)

    with pytest.raises(StoreError, match="not found"):
        store.update("no-such-id", "Osaka", 34.68, 135.57)
    with pytest.raises(StoreError, match="[Nn]ame"):
        store.update(record["id"], "  ", 34.68, 135.57)


@pytest.mark.parametrize(
    "name", ["", "   "],
)
def test_add_rejects_blank_names(tmp_path, name):
    store = LocationStore(tmp_path / "locations.json")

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
    store = LocationStore(tmp_path / "locations.json")

    with pytest.raises(StoreError):
        store.add("X", latitude, longitude)


def test_add_accepts_boundary_coordinates(tmp_path):
    store = LocationStore(tmp_path / "locations.json")

    store.add("Poles", 90, -180)
    store.add("Other", -90, 180)

    assert len(store.list()) == 2


def test_corrupt_store_file_raises(tmp_path):
    path = tmp_path / "locations.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(StoreError, match="Could not read"):
        LocationStore(path).list()


def test_malformed_record_in_store_file_raises(tmp_path):
    import json

    path = tmp_path / "locations.json"
    path.write_text(json.dumps([{"name": "Missing id", "latitude": 1.0, "longitude": 2.0}]), encoding="utf-8")

    with pytest.raises(StoreError, match="malformed"):
        LocationStore(path).list()

    path.write_text(json.dumps([{"id": "1", "name": "Bad lat", "latitude": 99.0, "longitude": 2.0}]), encoding="utf-8")

    with pytest.raises(StoreError, match="malformed"):
        LocationStore(path).list()


def test_save_leaves_no_temp_files(tmp_path):
    store = LocationStore(tmp_path / "locations.json")
    store.add("Tokyo", 35.6762, 139.6503)
    assert [p.name for p in tmp_path.iterdir()] == ["locations.json"]


def test_import_records_appends_valid_records_with_fresh_ids(tmp_path):
    path = tmp_path / "locations.json"
    store = LocationStore(path)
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
    assert LocationStore(path).list() == records


def test_import_records_skips_duplicates_in_store_and_within_the_list(tmp_path):
    store = LocationStore(tmp_path / "locations.json")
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
    path = tmp_path / "locations.json"
    store = LocationStore(path)
    store.add("Tokyo", 35.6762, 139.6503)
    before = store.list()

    assert store.import_records([]) == {"added": 0, "skipped": 0}
    assert store.list() == before
    assert [p.name for p in tmp_path.iterdir()] == ["locations.json"]


@pytest.mark.parametrize("incoming", [
    "not a list",
    {"name": "Tokyo", "latitude": 35.6762, "longitude": 139.6503},
    None,
    42,
])
def test_import_records_rejects_non_list_input(tmp_path, incoming):
    store = LocationStore(tmp_path / "locations.json")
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
    path = tmp_path / "locations.json"
    store = LocationStore(path)
    store.add("Tokyo", 35.6762, 139.6503)

    with pytest.raises(StoreError):
        # A valid entry before the bad one must not be written either.
        store.import_records([
            {"name": "Dublin", "latitude": 53.3498, "longitude": -6.2603},
            entry,
        ])

    assert [r["name"] for r in store.list()] == ["Tokyo"]
    assert LocationStore(path).list() == store.list()
