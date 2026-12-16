# set-geo-loc

A macOS desktop app that sets and clears the simulated GPS location of a
connected iPhone through `xcrun devicectl`, with a library of named saved
locations.

![Interface screenshot](docs/Interface.png)

## What it does

- Lists the devices devicectl knows about (connected/booted devices
  first); the first is selected by default, so Clear works right after
  launch. Press Refresh to rescan. Applied positions are tracked per
  device during the session.
- Checks `xcrun devicectl` availability on startup and surfaces plain-English
  hints on common failures (Developer Mode disabled, locked/untrusted
  device, missing Xcode).
- Find a place by name (searched online through Nominatim) or paste
  coordinates; the top result is pinned on the map and the name field is
  prefilled right away (a raw coordinate pin keeps the name field as it
  was), the dropdown switches the pin, and one click adds it.
  Go activates as soon as a point is pinned or valid `lat, lon`
  coordinates are entered, sending that point to the device without
  saving it.
  Locations persist in `locations.db`, a SQLite database in the project
  directory (gitignored); an older `locations.json` migrates into it on
  first launch.
- Apply a location to the selected device, save the current device
  position as a new location, or clear the simulation; every operation
  reports success or the devicectl error text.
- Operation feedback lands in a log panel beside the app icon: applied and
  sent points include the coordinates they carry, and the panel keeps the
  last few messages while you scroll up through the history. Clicking the
  app icon opens the full log in its own window, where the text is
  selectable, copyable, colored by level, split into sessions, themed for
  dark/light mode, and includes an auto-scroll toggle.
- Shows each location's timezone (derived offline from the coordinates via
  timezonefinder) and its current local time.
- Interactive map above the table (Leaflet, bundled locally, no API keys):
  street and satellite tiles, a marker per saved location, an accent dot
  for the device's set position (pulsing while moving, with a dashed trail
  and a green planned-route preview ahead), a click on the map pins that
  point, and Hide map collapses it. A locate button jumps to the device's
  set location and tracks it, and clicking a table row fits the view to
  that location and the device point. Sort, map state, tile layer, and
  simulation preferences persist across restarts.
- Filter saved locations by name or timezone, or click a column header
  (name, latitude, longitude, timezone) to sort the table; both run in SQL
  on the backend, so they cover the whole library, and the table pages
  through it (10, 25, 50 or 100 rows per page).
- Row actions sit behind the `...` button on each row: Edit turns the
  name and coordinates into inputs (`Enter` saves, `Escape` cancels);
  Remove asks again before deleting.
- External edits to `locations.db` on disk automatically refresh the
  table (and backend events push live status/store updates to the UI).
- Movement simulation: after applying a location, simulate movement from
  that position at a chosen speed (0.5–40 km/h, adjustable live), with
  **Pause/Resume** (preserving distance and elapsed time) and **Stop**
  (which cancels in-flight `devicectl` calls). Follows real roads with
  background leg pre-fetching and smooth road snap-in when the routing
  service is reachable.
- **Advanced settings** (collapsed by default) include toggles with hover
  explanations (**Loop back after arrival**, **Natural motion** for
  speed variation and corner pauses, **Stationary GPS drift** for
  5–15 m idle wander), a configurable OSRM-compatible **Routing server**
  URL, **Import GPX** / **Export GPX** (imported GPX tracks preview on the
  map immediately with a **Clear GPX** option; Export enables once a
  simulated trail exists), and multi-waypoint routing via **Use pinned
  point as destination** / **Add waypoint** / **Clear route** with
  numbered map markers (all adjustable live while running; reaching a
  route's end with loop disabled transitions to a new forward leg). Both
  Go buttons stop an active run first.

## Saved locations

Saved locations live in `locations.db`, a SQLite database in the app's
folder (the project directory in a checkout, or `Contents/Resources` inside
`SetGeoLoc.app` in a release). An older `locations.json` is migrated into
the database automatically on first launch and renamed to
`locations.json.migrated`.

- Filtering (name or timezone) and sorting (any column header) run in SQL
  on the backend, so they cover the whole library, not just the visible
  page.
- The table is paginated: Prev/Next buttons, a page counter with the
  total count, and a per-page picker (10, 25, 50, 100) that persists
  across restarts. The map keeps a marker for every saved location, not
  only the rows on the current page.
- **Import** merges a JSON file of `{name, latitude, longitude}` records
  in one write, skipping entries that duplicate stored ones; **Export**
  writes the whole library back to a JSON file of the same shape.

## Requirements

- Xcode installed on the Mac: the app drives `xcrun devicectl` from it.
- `uv` installed on the Mac: the release bundle syncs its Python
  environment with it on first launch.
- The iPhone must have Developer Mode on (Settings > Privacy & Security >
  Developer Mode) and be trusted by the Mac.

## Run

Download the release zip from GitHub Releases and unzip it. The bundle is
self-contained: drag `SetGeoLoc.app` anywhere (for example, `/Applications`)
and double-click it. The first launch runs `uv sync --no-dev` to set up the
Python environment inside the bundle, and the app shows its name and icon in
the Dock.

For development, run from a checkout:

    uv sync
    uv run set-geo-loc

## Notes

- The highlighted table row marks the location applied in this session;
  devicectl cannot report the active simulation after a restart.
- Store writes are serialized within the app, but two separate processes
  writing `locations.db` can still clobber each other; edit the database only
  while the app is closed.

## Development

    uv run pytest

## License

[MIT](LICENSE)
