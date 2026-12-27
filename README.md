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
  prefilled right away, the dropdown switches the pin, and one click adds
  it. Clicking the map pins that point (normalizing coordinates across the
  antimeridian) and resolves a readable place name through Nominatim
  reverse geocoding in the background, prefilling the name field (unless
  you already typed one), the pin popup, waypoint labels and route hints.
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
  and a green planned-route preview ahead), and Hide map collapses it.
  Clicking the map pins that point and opens a themed action popup (**Go
  here**, **Set dest**, **+ Waypoint**, **Copy coords**, **Clear pin**).
  A saved-location pin that is the iPhone's current position carries a
  **Current device location** badge and hides the redundant **Set dest**
  action, as does that row's `...` menu. A locate button jumps to the
  device's set location and tracks it, and clicking a table row fits the
  view to that location and the device point. Sort, map state, tile layer,
  and simulation preferences persist across restarts.
- Filter saved locations by name, timezone or tag, or click a column header
  (name, latitude, longitude, timezone, local time) to sort the table;
  the timezone column also shows each location's UTC offset. Star a
  location as a **favorite** (`★`, with an option to pin favorites first),
  give it **tags**, and filter with the tag chips. Filtering, sorting and
  paging run in SQL on the backend, so they cover the whole library; the
  filter is debounced and has a clear (`×`) button, the table pages through
  it (10, 25, 50 or 100 rows per page), and paging scrolls back to the top.
- Row actions sit behind the `...` button on each row: **Set as
  destination**, **Add as waypoint**, Edit (turns name, tags, and
  coordinates into inputs; `Enter` saves, `Escape` cancels), **Copy
  coordinates** (`lat, lon` to the clipboard), and Remove (asks again
  before deleting). A **Recent** history of applied spots is kept in the
  **Find a place** panel and can be re-applied with one click.
- **Saved routes**: save the current waypoints or GPX route under a name,
  then load, rename, delete or reverse them from **Advanced settings**;
  build a route from saved locations through a row menu or a map popup.
  The bottom-left on-map route control toggles **Draw route** / **Done
  drawing** (clicking the map then appends waypoints directly), **Reverse**
  and **Clear**, with a collapsible, drag-to-reorder floating waypoint
  list. Clicking a waypoint marker opens its action popup (**↑ Earlier**,
  **↓ Later**, **Remove**); dragging a waypoint marker moves it. During a
  movement simulation the floating waypoint panel shows live progress (a
  live indicator dot, an active leg header like `Moving: #1 → #2`, `✓` on
  visited stops and a highlighted active target), and map markers keep
  their original 1-based route numbers without renumbering as stops are
  reached.
- The map/table **splitter** drags to resize the split. Drop a `.gpx` or
  `.json` file on the window to import it. Keyboard shortcuts: `⌘F`
  focuses the filter, `⌘K` the place search, `Space` pauses or resumes an
  active movement simulation, and `Escape` closes row menus, inline edits,
  or the route name form.
- External edits to `locations.db` on disk automatically refresh the
  table (and backend events push live status/store updates to the UI).
- Movement simulation: simulate movement from the device's current applied
  location, or draw waypoints / set a destination and press **Start**
  directly without clicking Go first (the run then starts at waypoint #1
  and keeps every waypoint number intact on both the map and the floating
  panel). Movement runs at a chosen speed (0.5–160 km/h, adjustable live)
  with a configurable **step interval** (1–10 s), **Pause/Resume**
  (preserving distance and elapsed time) and **Stop** (which cancels
  in-flight `devicectl` calls). Follows real roads with **routing profiles**
  (Driving, Walking, Cycling, Custom URL), background leg pre-fetching
  and smooth road snap-in, and shows the remaining distance and ETA while
  it runs. The device list shows a per-device status, and **Apply to all
  connected devices** sends an operation to every reachable device at once.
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

- Filtering (name, timezone or tag), favorites, and sorting (any column
  header, including local time) run in SQL on the backend, so they cover
  the whole library, not just the visible page.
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

## Command line

The same operations are available without the window:

    set-geo-loc devices                      # list devices (--json for JSON)
    set-geo-loc list [--filter TEXT] [--tag TAG] [--favorites] [--json]
    set-geo-loc set "Tokyo"                  # by saved name or id
    set-geo-loc set "35.6762,139.6503" [--device UDID] [--all]
    set-geo-loc clear [--device UDID] [--all]
    set-geo-loc --version

`set` and `clear` target the first connected, booted device; `--all`
targets every connected, booted device (falling back to booted devices
when none report connected). Running `set-geo-loc` with no arguments
opens the window.

## Notes

- The highlighted table row marks the location applied in this session;
  devicectl cannot report the active simulation after a restart.
- Store writes are serialized within the app, but two separate processes
  writing `locations.db` can still clobber each other; edit the database only
  while the app is closed.

## Development

    uv run pytest

The suite includes headless-Chrome end-to-end tests that drive the real
frontend; they skip automatically when Chrome is not installed.

## License

[MIT](LICENSE)
