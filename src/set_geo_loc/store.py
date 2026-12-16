"""Saved locations, persisted as JSON in the project directory.

Records are plain dicts: {"id", "name", "latitude", "longitude"}.
"""

import json
import math
import os
import tempfile
import threading
import uuid
from pathlib import Path

# src/set_geo_loc/store.py -> project root. Holds while the package is
# installed editable (uv's default); a regular install would land this in
# site-packages and the path must be revisited then.
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_PATH = PROJECT_ROOT / "locations.json"

LATITUDE_MIN, LATITUDE_MAX = -90.0, 90.0
LONGITUDE_MIN, LONGITUDE_MAX = -180.0, 180.0


class StoreError(ValueError):
    """A location record is invalid, unknown, or the store file is unreadable."""


def validate_coordinates(latitude, longitude):
    """Raise StoreError unless both values are finite lat/lon numbers."""
    if isinstance(latitude, bool) or isinstance(longitude, bool):
        raise StoreError("Latitude and longitude must be numbers.")
    if not isinstance(latitude, (int, float)) or not isinstance(longitude, (int, float)):
        raise StoreError("Latitude and longitude must be numbers.")
    if not math.isfinite(latitude) or not math.isfinite(longitude):
        raise StoreError("Latitude and longitude must be finite numbers.")
    if not LATITUDE_MIN <= latitude <= LATITUDE_MAX:
        raise StoreError(f"Latitude must be between {LATITUDE_MIN} and {LATITUDE_MAX}.")
    if not LONGITUDE_MIN <= longitude <= LONGITUDE_MAX:
        raise StoreError(f"Longitude must be between {LONGITUDE_MIN} and {LONGITUDE_MAX}.")


def _validate(name, latitude, longitude):
    if not isinstance(name, str) or not name.strip():
        raise StoreError("Name must not be empty.")
    validate_coordinates(latitude, longitude)


class LocationStore:
    """Add, remove and list saved locations, persisted to a JSON file."""

    def __init__(self, path=DEFAULT_PATH):
        self._path = Path(path)
        # Serializes read-modify-write so two writers cannot clobber each
        # other's edits. Covers threads of one process only; two processes
        # still race, so edit the file while the app is closed.
        self._lock = threading.Lock()

    def list(self):
        """Return all saved locations in insertion order."""
        with self._lock:
            return self._load()

    def add(self, name, latitude, longitude):
        """Validate and save a new location; return the stored record."""
        _validate(name, latitude, longitude)
        record = {
            "id": uuid.uuid4().hex,
            "name": name.strip(),
            "latitude": float(latitude),
            "longitude": float(longitude),
        }
        with self._lock:
            records = self._load()
            records.append(record)
            self._save(records)
        return record

    def remove(self, location_id):
        """Delete the location with the given id; raise StoreError if absent."""
        with self._lock:
            records = self._load()
            remaining = [r for r in records if r["id"] != location_id]
            if len(remaining) == len(records):
                raise StoreError(f"Location {location_id!r} not found.")
            self._save(remaining)

    def update(self, location_id, name, latitude, longitude):
        """Rename or move a saved location; return the stored record."""
        _validate(name, latitude, longitude)
        with self._lock:
            records = self._load()
            for record in records:
                if record["id"] == location_id:
                    record["name"] = name.strip()
                    record["latitude"] = float(latitude)
                    record["longitude"] = float(longitude)
                    updated = dict(record)
                    self._save(records)
                    return updated
            raise StoreError(f"Location {location_id!r} not found.")

    def import_records(self, incoming):
        """Validate a list of records and append the new ones in one write.

        Each entry needs a name and lat/lon; ids are regenerated, so
        imported records never collide with stored ones. Entries that
        duplicate a stored record or an earlier imported entry (same
        stripped name and float coordinates) are skipped. Raises
        StoreError on malformed input, without writing anything.
        """
        if not isinstance(incoming, list):
            raise StoreError("Import data must be a list of locations.")
        prepared = []
        for entry in incoming:
            if not isinstance(entry, dict):
                raise StoreError("Each imported location must be an object.")
            name = entry.get("name")
            latitude = entry.get("latitude")
            longitude = entry.get("longitude")
            _validate(name, latitude, longitude)
            prepared.append((name.strip(), float(latitude), float(longitude)))
        with self._lock:
            records = self._load()
            seen = {
                (record["name"].strip(),
                 float(record["latitude"]), float(record["longitude"]))
                for record in records
            }
            added = 0
            skipped = 0
            for name, latitude, longitude in prepared:
                key = (name, latitude, longitude)
                if key in seen:
                    skipped += 1
                    continue
                seen.add(key)
                records.append({
                    "id": uuid.uuid4().hex,
                    "name": name,
                    "latitude": latitude,
                    "longitude": longitude,
                })
                added += 1
            if added:
                self._save(records)
        return {"added": added, "skipped": skipped}

    def change_token(self):
        """A value that changes whenever the file content changes.

        Lets a caller poll for external edits without re-reading the file.
        """
        try:
            stat = self._path.stat()
        except FileNotFoundError:
            return "missing"
        except OSError as exc:
            raise StoreError(f"Could not read saved locations: {exc}") from exc
        return f"{stat.st_mtime_ns}:{stat.st_size}"

    def _load(self):
        if not self._path.exists():
            return []
        try:
            records = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StoreError(f"Could not read saved locations: {exc}") from exc
        if not isinstance(records, list):
            raise StoreError("Saved locations file is malformed.")
        for record in records:
            if not isinstance(record, dict):
                raise StoreError("Saved locations file is malformed.")
            record_id = record.get("id")
            if not isinstance(record_id, str) or not record_id.strip():
                raise StoreError("Saved locations file is malformed.")
            try:
                _validate(
                    record.get("name"),
                    record.get("latitude"),
                    record.get("longitude"),
                )
            except StoreError as exc:
                raise StoreError(f"Saved locations file is malformed: {exc}") from exc
        return records

    def _save(self, records):
        tmp_path = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._path.parent,
                prefix=f".{self._path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(json.dumps(records, indent=2))
            os.replace(tmp_path, self._path)
        except OSError as exc:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            raise StoreError(f"Could not save locations: {exc}") from exc
