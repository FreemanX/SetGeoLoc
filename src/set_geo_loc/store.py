"""Saved locations, persisted in a SQLite database in the project directory.

Records are plain dicts: {"id", "name", "latitude", "longitude", "timezone"}.
The timezone is resolved once, when a record is written, and stored with it;
open ocean legitimately has no timezone, and None is stored as it is.

An older release kept the same records in locations.json. The first access
of a database file that does not exist yet imports that JSON file and renames
it to locations.json.migrated, so the records cannot be imported twice.
"""

import json
import math
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import timezones

# src/set_geo_loc/store.py -> project root. Holds while the package is
# installed editable (uv's default); a regular install would land this in
# site-packages and the path must be revisited then.
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_PATH = PROJECT_ROOT / "locations.db"
LEGACY_JSON_PATH = PROJECT_ROOT / "locations.json"
MIGRATED_JSON_SUFFIX = ".migrated"

LATITUDE_MIN, LATITUDE_MAX = -90.0, 90.0
LONGITUDE_MIN, LONGITUDE_MAX = -180.0, 180.0

# Bounds a query accepts; a request outside them is clamped, not refused.
DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 200

# Most recent applied spots kept; older rows are trimmed on each write.
HISTORY_LIMIT = 15

# Sort keys a query accepts, mapped to their SQL column expression. Any other
# key falls back to the insertion order.
SORT_COLUMNS = {
    "name": "name COLLATE NOCASE",
    "latitude": "latitude",
    "longitude": "longitude",
    "timezone": "timezone COLLATE NOCASE",
    "local_time": "_tz_offset(timezone)",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS locations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    timezone TEXT,
    favorite INTEGER NOT NULL DEFAULT 0,
    tags TEXT NOT NULL DEFAULT '',
    seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS routes (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    waypoints_json TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    applied_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS locations_name_idx ON locations(name);
CREATE INDEX IF NOT EXISTS locations_timezone_idx ON locations(timezone);
CREATE INDEX IF NOT EXISTS locations_seq_idx ON locations(seq);
CREATE INDEX IF NOT EXISTS history_applied_at_idx ON history(applied_at);
"""

_SELECT_COLUMNS = "id, name, latitude, longitude, timezone, favorite, tags"
_INSERT_LOCATION = (
    "INSERT INTO locations (id, name, latitude, longitude, timezone, favorite,"
    " tags, seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)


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


def _validate_route_name(name):
    if not isinstance(name, str) or not name.strip():
        raise StoreError("Route name must not be empty.")


def _validate_waypoints(waypoints):
    """Normalize route waypoints to [[lat, lon], ...], or raise StoreError."""
    if isinstance(waypoints, (str, bytes)) or not isinstance(waypoints, (list, tuple)):
        raise StoreError(
            "Route waypoints must be a list of [latitude, longitude] pairs."
        )
    if not waypoints:
        raise StoreError("A route needs at least one waypoint.")
    normalized = []
    for waypoint in waypoints:
        if not isinstance(waypoint, (list, tuple)) or len(waypoint) != 2:
            raise StoreError("A route waypoint must be a [latitude, longitude] pair.")
        latitude, longitude = waypoint
        validate_coordinates(latitude, longitude)
        normalized.append([float(latitude), float(longitude)])
    return normalized


def _validate_route(name, waypoints):
    """Validate a route name and waypoints; return the normalized points."""
    _validate_route_name(name)
    return _validate_waypoints(waypoints)


def _route_waypoints(raw):
    """Parse and validate a stored waypoints_json column value."""
    try:
        waypoints = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise StoreError("Saved route is malformed.") from exc
    try:
        return _validate_waypoints(waypoints)
    except StoreError as exc:
        raise StoreError(f"Saved route is malformed: {exc}") from exc


def _as_int(value, fallback):
    """int(value) when it converts, otherwise the fallback."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _escape_like(text):
    """Escape the LIKE pattern characters in text, without any wildcards.

    A percent sign or an underscore in the text is a literal character,
    not a wildcard, so "100%" matches only text holding it.
    """
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like_pattern(text):
    """A contains-pattern for LIKE, with the pattern characters escaped."""
    return f"%{_escape_like(text)}%"


def _normalize_tags(tags):
    """Normalize tags to a lowercased, deduplicated list of non-empty strings.

    Accepts None, a comma-separated string, or a list/tuple of strings.
    Order is preserved and anything else raises StoreError.
    """
    if tags is None:
        return []
    if isinstance(tags, str):
        items = tags.split(",")
    elif isinstance(tags, (list, tuple)):
        items = tags
    else:
        raise StoreError(
            "Tags must be a comma-separated string or a list of strings."
        )
    normalized = []
    for item in items:
        if not isinstance(item, str):
            raise StoreError("Each tag must be a string.")
        tag = item.strip().lower()
        if tag and tag not in normalized:
            normalized.append(tag)
    return normalized


def _tz_offset_minutes(tz_name, now):
    """UTC offset in minutes for an IANA timezone at now, or None if unavailable."""
    if not tz_name:
        return None
    try:
        return timezones.local_time_info(tz_name, now=now)["utc_offset_minutes"]
    except Exception:
        return None


def _order_by(sort_key, ascending):
    """The ORDER BY expression for a whitelisted sort key.

    An unknown or missing key keeps the insertion order. The seq tiebreaker
    fixes the order of rows that sort equal, so paging cannot show a row
    twice or skip one.
    """
    column = SORT_COLUMNS.get(sort_key)
    if column is None:
        return "seq ASC"
    direction = "ASC" if ascending else "DESC"
    # Locations with no timezone (or unresolvable offset) sort last either way.
    if sort_key == "timezone":
        nulls_last = "timezone IS NULL, "
    elif sort_key == "local_time":
        nulls_last = "_tz_offset(timezone) IS NULL, "
    else:
        nulls_last = ""
    return f"{nulls_last}{column} {direction}, seq ASC"


def _insert_location(conn, record, seq):
    """Write one record as the next row in insertion order."""
    conn.execute(_INSERT_LOCATION, (
        record["id"], record["name"], record["latitude"],
        record["longitude"], record["timezone"],
        1 if record["favorite"] else 0,
        ",".join(record["tags"]),
        seq,
    ))


def _next_seq(conn):
    """The seq the next row takes: one past the highest stored seq."""
    return conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM locations"
    ).fetchone()[0]


class LocationStore:
    """Add, remove, list, search and page saved locations in SQLite."""

    def __init__(self, path=DEFAULT_PATH, tz_lookup=None):
        self._path = Path(path)
        self._tz_lookup = tz_lookup or timezones.timezone_name
        # Serializes reads and writes so two writers cannot clobber each
        # other's edits. Covers threads of one process only; two processes
        # still race, so edit the database while the app is closed.
        self._lock = threading.Lock()

    def list(self):
        """Return all saved locations in insertion order."""
        with self._lock:
            self._prepare()
            return self._read(lambda conn: [
                self._record(row) for row in conn.execute(
                    f"SELECT {_SELECT_COLUMNS} FROM locations ORDER BY seq"
                )
            ])

    def add(self, name, latitude, longitude, tags=None, favorite=False):
        """Validate and save a new location; return the stored record."""
        _validate(name, latitude, longitude)
        record = self._new_record(
            name, latitude, longitude, self._tz_lookup(latitude, longitude),
            tags=tags, favorite=favorite,
        )
        with self._lock:
            self._prepare()
            self._write(lambda conn: _insert_location(conn, record, _next_seq(conn)))
        return record

    def remove(self, location_id):
        """Delete the location with the given id; raise StoreError if absent."""
        with self._lock:
            self._prepare()

            def delete(conn):
                cursor = conn.execute(
                    "DELETE FROM locations WHERE id = ?", (location_id,)
                )
                if cursor.rowcount == 0:
                    raise StoreError(f"Location {location_id!r} not found.")
            self._write(delete)

    def update(self, location_id, name, latitude, longitude, tags=None,
               favorite=None):
        """Rename or move a saved location; return the stored record.

        When tags or favorite is None the stored value is kept, so a
        caller that only moves a point does not clear its tags or star.
        """
        _validate(name, latitude, longitude)
        name = name.strip()
        latitude = float(latitude)
        longitude = float(longitude)
        timezone = self._tz_lookup(latitude, longitude)
        normalized_tags = _normalize_tags(tags) if tags is not None else None
        with self._lock:
            self._prepare()

            def change(conn):
                row = conn.execute(
                    "SELECT favorite, tags FROM locations WHERE id = ?",
                    (location_id,),
                ).fetchone()
                if row is None:
                    raise StoreError(f"Location {location_id!r} not found.")
                new_tags = normalized_tags if normalized_tags is not None else [
                    t for t in (row["tags"] or "").split(",") if t
                ]
                new_favorite = (
                    bool(row["favorite"]) if favorite is None else bool(favorite)
                )
                conn.execute(
                    "UPDATE locations SET name = ?, latitude = ?, longitude = ?,"
                    " timezone = ?, favorite = ?, tags = ? WHERE id = ?",
                    (name, latitude, longitude, timezone,
                     1 if new_favorite else 0, ",".join(new_tags), location_id),
                )
                return {
                    "id": location_id,
                    "name": name,
                    "latitude": latitude,
                    "longitude": longitude,
                    "timezone": timezone,
                    "favorite": new_favorite,
                    "tags": new_tags,
                }
            return self._write(change)

    def set_favorite(self, location_id, favorite):
        """Set or clear a location's star; return the updated record."""
        return self._set_columns(location_id, favorite=1 if favorite else 0)

    def set_tags(self, location_id, tags):
        """Replace a location's tags; return the updated record."""
        return self._set_columns(location_id, tags=",".join(_normalize_tags(tags)))

    def _set_columns(self, location_id, **columns):
        """Update the given columns of one location and return its record."""
        assignments = ", ".join(f"{name} = ?" for name in columns)
        values = list(columns.values())
        with self._lock:
            self._prepare()

            def change(conn):
                cursor = conn.execute(
                    f"UPDATE locations SET {assignments} WHERE id = ?",
                    values + [location_id],
                )
                if cursor.rowcount == 0:
                    raise StoreError(f"Location {location_id!r} not found.")
                row = conn.execute(
                    f"SELECT {_SELECT_COLUMNS} FROM locations WHERE id = ?",
                    (location_id,),
                ).fetchone()
                return self._record(row)
            return self._write(change)

    def list_tags(self):
        """Return the sorted unique non-empty tags across saved locations."""
        with self._lock:
            self._prepare()
            return self._read(lambda conn: sorted({
                tag
                for row in conn.execute(
                    "SELECT tags FROM locations WHERE tags <> ''"
                )
                for tag in row["tags"].split(",")
                if tag
            }))

    # --- recent applied history -------------------------------------------

    def record_history(self, name, latitude, longitude):
        """Remember one applied spot, newest first, trimmed to the limit.

        Re-applying a spot (within five decimals) removes the older row
        first, so it bubbles to the top instead of appearing twice. The
        name falls back to the formatted coordinates when it is blank.
        """
        validate_coordinates(latitude, longitude)
        latitude = float(latitude)
        longitude = float(longitude)
        label = (
            name.strip() if isinstance(name, str) and name.strip()
            else f"{latitude:.4f}, {longitude:.4f}"
        )
        entry = {
            "id": uuid.uuid4().hex,
            "name": label,
            "latitude": latitude,
            "longitude": longitude,
            "applied_at": int(time.time()),
        }
        with self._lock:
            self._prepare()

            def add(conn):
                conn.execute(
                    "DELETE FROM history WHERE ROUND(latitude, 5) = ROUND(?, 5)"
                    " AND ROUND(longitude, 5) = ROUND(?, 5)",
                    (latitude, longitude),
                )
                conn.execute(
                    "INSERT INTO history (id, name, latitude, longitude,"
                    " applied_at) VALUES (?, ?, ?, ?, ?)",
                    (entry["id"], entry["name"], entry["latitude"],
                     entry["longitude"], entry["applied_at"]),
                )
                conn.execute(
                    "DELETE FROM history WHERE id NOT IN ("
                    " SELECT id FROM history"
                    " ORDER BY applied_at DESC, rowid DESC LIMIT ?)",
                    (HISTORY_LIMIT,),
                )
            self._write(add)
        return entry

    def list_history(self, limit=HISTORY_LIMIT):
        """Return the applied spots, newest first, clamped to 1..HISTORY_LIMIT."""
        limit = min(HISTORY_LIMIT, max(1, _as_int(limit, HISTORY_LIMIT)))
        with self._lock:
            self._prepare()
            return self._read(lambda conn: [
                {
                    "id": row["id"],
                    "name": row["name"],
                    "latitude": row["latitude"],
                    "longitude": row["longitude"],
                    "applied_at": int(row["applied_at"]),
                }
                for row in conn.execute(
                    "SELECT id, name, latitude, longitude, applied_at"
                    " FROM history ORDER BY applied_at DESC, rowid DESC LIMIT ?",
                    (limit,),
                )
            ])

    def clear_history(self):
        """Delete every applied-history row."""
        with self._lock:
            self._prepare()
            self._write(lambda conn: conn.execute("DELETE FROM history"))

    # --- routes -----------------------------------------------------------

    def list_routes(self):
        """Return all saved routes, newest first."""
        with self._lock:
            self._prepare()
            return self._read(lambda conn: [
                self._route(row) for row in conn.execute(
                    "SELECT id, name, waypoints_json, created_at FROM routes"
                    " ORDER BY created_at DESC, rowid DESC"
                )
            ])

    def add_route(self, name, waypoints):
        """Validate and save a new route; return the stored record."""
        normalized = _validate_route(name, waypoints)
        route = {
            "id": uuid.uuid4().hex,
            "name": name.strip(),
            "waypoints": normalized,
            "created_at": int(time.time()),
        }
        with self._lock:
            self._prepare()
            self._write(lambda conn: conn.execute(
                "INSERT INTO routes (id, name, waypoints_json, created_at)"
                " VALUES (?, ?, ?, ?)",
                (route["id"], route["name"], json.dumps(route["waypoints"]),
                 route["created_at"]),
            ))
        return route

    def update_route(self, route_id, name, waypoints=None):
        """Rename a route and, when given, replace its waypoints."""
        _validate_route_name(name)
        normalized = _validate_waypoints(waypoints) if waypoints is not None else None
        with self._lock:
            self._prepare()

            def change(conn):
                if normalized is None:
                    cursor = conn.execute(
                        "UPDATE routes SET name = ? WHERE id = ?",
                        (name.strip(), route_id),
                    )
                else:
                    cursor = conn.execute(
                        "UPDATE routes SET name = ?, waypoints_json = ?"
                        " WHERE id = ?",
                        (name.strip(), json.dumps(normalized), route_id),
                    )
                if cursor.rowcount == 0:
                    raise StoreError(f"Route {route_id!r} not found.")
                row = conn.execute(
                    "SELECT id, name, waypoints_json, created_at FROM routes"
                    " WHERE id = ?",
                    (route_id,),
                ).fetchone()
                return self._route(row)
            return self._write(change)

    def remove_route(self, route_id):
        """Delete the route with the given id; raise StoreError if absent."""
        with self._lock:
            self._prepare()

            def delete(conn):
                cursor = conn.execute(
                    "DELETE FROM routes WHERE id = ?", (route_id,)
                )
                if cursor.rowcount == 0:
                    raise StoreError(f"Route {route_id!r} not found.")
            self._write(delete)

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
            latitude = float(latitude)
            longitude = float(longitude)
            prepared.append((
                name.strip(), latitude, longitude,
                self._tz_lookup(latitude, longitude),
                _normalize_tags(entry.get("tags")),
                bool(entry.get("favorite", False)),
            ))
        with self._lock:
            self._prepare()

            def append(conn):
                stored = {
                    (row["name"], row["latitude"], row["longitude"])
                    for row in conn.execute(
                        "SELECT name, latitude, longitude FROM locations"
                    )
                }
                seq = _next_seq(conn)
                added = 0
                skipped = 0
                for name, latitude, longitude, timezone, tags, favorite in prepared:
                    key = (name, latitude, longitude)
                    if key in stored:
                        skipped += 1
                        continue
                    stored.add(key)
                    _insert_location(
                        conn,
                        self._new_record(
                            name, latitude, longitude, timezone,
                            tags=tags, favorite=favorite,
                        ),
                        seq,
                    )
                    seq += 1
                    added += 1
                return {"added": added, "skipped": skipped}
            return self._write(append)

    def query(self, filter_text="", sort_key=None, sort_ascending=True,
              page=1, page_size=DEFAULT_PAGE_SIZE, now=None, tag="",
              favorites_only=False, favorites_first=False):
        """Return one page of locations, filtered and sorted by SQL.

        The filter matches the name, the timezone or the tags,
        case-insensitively, and treats % and _ as literal characters. A
        tag filters for exact membership, so "jp" does not match "jpn".
        An unknown sort key keeps the insertion order. A page past the
        last one comes back empty with the real totals, so the caller can
        see where it landed.
        """
        text = filter_text.strip() if isinstance(filter_text, str) else ""
        page = max(1, _as_int(page, 1))
        page_size = min(MAX_PAGE_SIZE, max(1, _as_int(page_size, DEFAULT_PAGE_SIZE)))
        tag_clean = tag.strip().lower() if isinstance(tag, str) else ""
        conditions, parameters = [], []
        if text:
            pattern = _like_pattern(text)
            conditions.append(
                "(name LIKE ? ESCAPE '\\' "
                "OR COALESCE(timezone, '') LIKE ? ESCAPE '\\' "
                "OR COALESCE(tags, '') LIKE ? ESCAPE '\\')"
            )
            parameters += [pattern, pattern, pattern]
        if tag_clean:
            # The commas wrap the stored tags, so the pattern can only
            # match a whole tag and never a prefix like "jp" in "jpn".
            conditions.append("(',' || tags || ',') LIKE ? ESCAPE '\\'")
            parameters.append(f"%,{_escape_like(tag_clean)},%")
        if favorites_only:
            conditions.append("favorite = 1")
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        order = _order_by(sort_key, sort_ascending)
        if favorites_first:
            order = f"favorite DESC, {order}"
        count_sql = f"SELECT COUNT(*) FROM locations {where}"
        page_sql = (
            f"SELECT {_SELECT_COLUMNS} FROM locations {where}"
            f" ORDER BY {order} LIMIT ? OFFSET ?"
        )

        def fetch(conn):
            if sort_key == "local_time":
                moment = now if now is not None else timezones.default_now()
                cache = {}

                def offset_of(tz_name):
                    if tz_name not in cache:
                        cache[tz_name] = _tz_offset_minutes(tz_name, moment)
                    return cache[tz_name]

                conn.create_function("_tz_offset", 1, offset_of, deterministic=True)
            total = conn.execute(count_sql, parameters).fetchone()[0]
            total_pages = max(1, math.ceil(total / page_size))
            current = min(page, total_pages)
            rows = conn.execute(
                page_sql, parameters + [page_size, (current - 1) * page_size]
            )
            return {
                "items": [self._record(row) for row in rows],
                "total": total,
                "page": current,
                "page_size": page_size,
                "total_pages": total_pages,
            }

        with self._lock:
            self._prepare()
            return self._read(fetch)

    def change_token(self):
        """A value that changes whenever the database file changes.

        Lets a caller poll for external edits without re-reading the file.
        """
        try:
            stat = self._path.stat()
        except FileNotFoundError:
            return "missing"
        except OSError as exc:
            raise StoreError(f"Could not read saved locations: {exc}") from exc
        return f"{stat.st_mtime_ns}:{stat.st_size}"

    def _new_record(self, name, latitude, longitude, timezone, tags=None,
                    favorite=False):
        """Build a stored record: a fresh id, a stripped name, a resolved zone."""
        return {
            "id": uuid.uuid4().hex,
            "name": name.strip(),
            "latitude": float(latitude),
            "longitude": float(longitude),
            "timezone": timezone,
            "favorite": bool(favorite),
            "tags": _normalize_tags(tags),
        }

    def _route(self, row):
        """Build a route record from a row, checking the stored waypoints."""
        return {
            "id": row["id"],
            "name": row["name"],
            "waypoints": _route_waypoints(row["waypoints_json"]),
            "created_at": int(row["created_at"]),
        }

    def _prepare(self):
        """Import an older locations.json when no database file exists yet.

        The caller holds the lock. The JSON file is renamed only after the
        rows are committed, so a later delete cannot bring them back and a
        failed import leaves the file in place for the next attempt.
        """
        if self._path.suffix != ".db" or self._path.exists():
            return
        legacy = self._path.with_name("locations.json")
        if not legacy.is_file():
            return
        records = self._legacy_records(legacy)

        def insert(conn):
            for seq, record in enumerate(records, start=1):
                _insert_location(conn, record, seq)
        try:
            self._write(insert)
        except StoreError:
            # Leave no half-created database behind: the JSON file is still
            # the source of truth, and the next access retries the import.
            self._path.unlink(missing_ok=True)
            raise
        legacy.rename(legacy.with_name(legacy.name + MIGRATED_JSON_SUFFIX))

    def _legacy_records(self, legacy):
        """Read and validate an older locations.json into stored records."""
        try:
            raw = json.loads(legacy.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StoreError(f"Could not read saved locations: {exc}") from exc
        if not isinstance(raw, list):
            raise StoreError("Saved locations file is malformed.")
        records = []
        seen_ids = set()
        for entry in raw:
            if not isinstance(entry, dict):
                raise StoreError("Saved locations file is malformed.")
            record_id = entry.get("id")
            if not isinstance(record_id, str) or not record_id.strip():
                raise StoreError("Saved locations file is malformed.")
            if record_id in seen_ids:
                # The database key is unique; a repeated id is corruption.
                raise StoreError("Saved locations file is malformed.")
            seen_ids.add(record_id)
            try:
                _validate(entry.get("name"), entry.get("latitude"),
                           entry.get("longitude"))
            except StoreError as exc:
                raise StoreError(f"Saved locations file is malformed: {exc}") from exc
            latitude = float(entry["latitude"])
            longitude = float(entry["longitude"])
            records.append({
                "id": record_id,
                "name": entry["name"].strip(),
                "latitude": latitude,
                "longitude": longitude,
                "timezone": self._tz_lookup(latitude, longitude),
                "favorite": False,
                "tags": [],
            })
        return records

    def _connect(self):
        """Open the database file, creating the schema on first use."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._path)
        conn.row_factory = sqlite3.Row
        # DELETE keeps the journal in one file that disappears on commit, so
        # no -wal or -shm sidecar is left next to the database.
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.executescript(_SCHEMA)
        self._migrate(conn)
        return conn

    def _migrate(self, conn):
        """Add columns a database from an older release is missing.

        The CREATE TABLE statements leave an existing table alone, so a
        locations.db written before favorites and tags existed gains the
        new columns here, on first access.
        """
        columns = {row[1] for row in conn.execute("PRAGMA table_info(locations)")}
        if "favorite" not in columns:
            conn.execute(
                "ALTER TABLE locations ADD COLUMN favorite"
                " INTEGER NOT NULL DEFAULT 0"
            )
        if "tags" not in columns:
            conn.execute(
                "ALTER TABLE locations ADD COLUMN tags TEXT NOT NULL DEFAULT ''"
            )

    def _read(self, body):
        """Run body(conn) and return its result; failures read as StoreError."""
        try:
            conn = self._connect()
            try:
                return body(conn)
            finally:
                conn.close()
        except sqlite3.Error as exc:
            raise StoreError(f"Could not read saved locations: {exc}") from exc

    def _write(self, body):
        """Run body(conn) in one transaction; failures save as StoreError."""
        try:
            conn = self._connect()
            try:
                with conn:
                    return body(conn)
            finally:
                conn.close()
        except sqlite3.Error as exc:
            raise StoreError(f"Could not save locations: {exc}") from exc

    def _record(self, row):
        """Build a record from a row, checking the values the database holds."""
        record = {
            "id": row["id"],
            "name": row["name"],
            "latitude": row["latitude"],
            "longitude": row["longitude"],
            "timezone": row["timezone"],
            "favorite": bool(row["favorite"]),
            "tags": [t for t in (row["tags"] or "").split(",") if t],
        }
        try:
            _validate(record["name"], record["latitude"], record["longitude"])
        except StoreError as exc:
            raise StoreError(f"Saved locations file is malformed: {exc}") from exc
        return record