# set-geo-loc

A macOS desktop app that sets and clears the simulated GPS location of a
connected iPhone through `xcrun devicectl`, with a library of named saved
locations.

![Interface screenshot](docs/Interface.png)

## Features

### Devices & Location Control

- **Device discovery** — lists the devices devicectl knows about,
  connected/booted first; the first is selected by default, so Clear works
  right after launch. Press Refresh to rescan, and per-device status and
  session tracking show what each device is doing.
- **Startup check** — verifies `xcrun devicectl` on startup and surfaces
  plain-English hints for common failures (Developer Mode disabled, locked
  or untrusted device, missing Xcode).
- **Quick actions** — **Go** applies a pinned point or pasted `lat, lon`
  without saving it; **Save device position**, **Clear simulated
  location**, **Apply to all connected devices**, and **Recent** one-click
  history. Both Go buttons stop an active simulation first.
- **Feedback** — every apply, save or clear reports success or the
  devicectl error text.

### Interactive Map & Place Search

- **Map** — bundled Leaflet with street and satellite tiles, no API keys:
  a marker per saved location, a device marker that pulses while moving
  with a dashed trail and a green planned-route preview ahead, a **Locate**
  button that jumps to and tracks the device position, a **Hide map**
  toggle, and a draggable map/table **splitter**.
- **Find a place** — online Nominatim search, coordinate paste, or map
  click (antimeridian-safe). The top result pins on the map with the name
  field prefilled, the dropdown switches the pin and one click adds it,
  and background Nominatim reverse geocoding resolves readable names for
  the pin popup, waypoint labels and route hints unless you already typed
  a name.
- **Pin actions** — clicking the map or a search result opens a themed
  action popup: **Go here**, **Set dest**, **+ Waypoint**, **Copy coords**,
  **Clear pin**.
- **Current device location** — the active saved-location pin carries this
  badge and hides the redundant **Set dest** action, as does that row's
  `...` menu.
- **Row click** — clicking a table row fits the map to that location and
  the device point.

### Saved Locations Library

- **Storage** — SQLite in `locations.db`, inside the app folder (the
  project directory in a checkout, or `Contents/Resources` inside
  `SetGeoLoc.app` in a release). A legacy `locations.json` auto-migrates
  to `locations.json.migrated` on first launch, and external edits to the
  database auto-refresh the table (backend events push live status and
  store updates to the UI).
- **Timezone** — offline lookup via `timezonefinder`, with each row's UTC
  offset and live local time.
- **Filter, sort, page** — SQL-backed filtering (name, timezone or tag;
  debounced, with a `×` clear), sorting from any column header including
  local time, and a page counter with Prev/Next and 10 / 25 / 50 / 100
  rows per page. Paging scrolls back to the top, and the map always shows
  every saved pin, not just the current page.
- **Favorites & tags** — a `★` toggle with **Pin ★ first**, plus tags and
  tag filter chips.
- **Row `...` menu** — **Set as destination**, **Add as waypoint**, inline
  **Edit** (`Enter` saves, `Escape` cancels), **Copy coordinates**
  (`lat, lon`), and two-step **Remove**.
- **Import / Export** — JSON `{name, latitude, longitude}` records; import
  merges in one write, skipping duplicates, and also accepts drag-and-drop
  of a `.json` file, while export writes the whole library back.

### Movement Simulation

- **Start** — from the current applied device position, or draw waypoints
  / set a destination and press **Start** directly without clicking Go
  first; the run then starts at waypoint `#1` and keeps every waypoint
  number intact.
- **Live controls** — speed (`0.5–160 km/h`), **step interval** (`1–10 s`),
  **Pause / Resume** (preserving distance and elapsed time), and **Stop**
  (which cancels in-flight `devicectl` calls).
- **Real-road routing** — **routing profiles** (Driving, Walking, Cycling,
  or a custom OSRM URL), background leg pre-fetching, smooth road snap-in,
  and live remaining distance and ETA.
- **Advanced settings** — collapsed by default, with hover tooltips and
  adjustable while running: **Loop back after arrival**, **Natural motion**
  (speed variation and corner pauses), **Stationary GPS drift** (5–15 m
  idle wander), and the OSRM-compatible **Routing server** URL. Reaching a
  route's end with loop off continues onto a new forward leg.

### Routes & GPX

- **Route control** — on-map bottom-left: **Draw route / Done drawing**
  (map clicks then append waypoints), **Reverse**, **Clear**, and a
  collapsible drag-to-reorder floating waypoint list.
- **Live progress** — the floating panel shows a pulsing indicator, the
  active leg header (e.g. `Moving: #1 → #2`), `✓` on visited stops and a
  highlighted target; map markers keep their original 1-based numbers and
  are never renumbered as stops are reached.
- **Waypoints** — build a route from saved locations through a row menu or
  a map popup, or with **Use pinned point as destination** / **Add
  waypoint** / **Clear route**; markers drag to move and click to open
  their action popup (**↑ Earlier**, **↓ Later**, **Remove**).
- **Saved routes** — save the current waypoints or GPX route by name, then
  load, rename, delete or reverse from **Advanced settings**.
- **GPX** — **Import GPX** (file picker or drag-and-drop `.gpx`) previews
  immediately on the map with **Clear GPX**; **Export GPX** saves the
  simulated trail once one exists.

### Logs, Preferences & Shortcuts

- **Log** — inline operation log beside the app icon, including the
  coordinates applied and sent, keeping the last few messages while you
  scroll up through history. Click the app icon for the full log window:
  selectable, copyable, level-colored, split into sessions, light/dark
  themed, with an auto-scroll toggle.
- **Preferences** — sort, page size, map split, tile layer and map
  visibility, and simulation settings persist across restarts.

Keyboard shortcuts:

| Shortcut | Action |
| --- | --- |
| `⌘F` | Focus saved locations filter |
| `⌘K` | Focus place search |
| `Space` | Pause or resume movement simulation |
| `Escape` | Close row menu, inline edit, or route name form |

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

```bash
uv sync
uv run set-geo-loc
```

## Command line

The same operations are available without the window:

```bash
set-geo-loc devices                      # list devices (--json for JSON)
set-geo-loc list [--filter TEXT] [--tag TAG] [--favorites] [--json]
set-geo-loc set "Tokyo"                  # by saved name or id
set-geo-loc set "35.6762,139.6503" [--device UDID] [--all]
set-geo-loc clear [--device UDID] [--all]
set-geo-loc --version
```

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

```bash
uv run pytest
```

The suite includes headless-Chrome end-to-end tests that drive the real
frontend; they skip automatically when Chrome is not installed.

## License

[MIT](LICENSE)
