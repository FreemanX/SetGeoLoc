# set-geo-loc

A macOS desktop app that sets and clears the simulated GPS location of a
connected iPhone through `xcrun devicectl`, with a library of named saved
locations.

![Interface screenshot](docs/Interface.png)

## What it does

- Lists the devices devicectl knows about (physical and simulator); the
  first is selected by default, so Clear works right after launch.
  Press Refresh to rescan.
- Find a place by name (searched online through Nominatim) or paste
  coordinates; the top result is pinned on the map and the name field is
  prefilled right away (a raw coordinate pin keeps the name field as it
  was), the dropdown switches the pin, and one click adds it.
  Go stays disabled until the panel holds a point, then sends that
  point to the device without saving it.
  Locations persist in `locations.json` in the project directory (gitignored).
- Apply a location to the selected device or clear the simulation; every
  operation reports success or the devicectl error text.
- Operation feedback lands in a log panel beside the app icon: applied and
  sent points include the coordinates they carry, and the panel keeps the
  last few messages while you scroll up through the history. Clicking the
  app icon opens the full log in its own window, where the text is
  selectable, copyable, colored by level and split into sessions.
- Shows each location's timezone (derived offline from the coordinates via
  timezonefinder) and its current local time.
- Interactive map above the table (Leaflet, bundled locally, no API keys):
  street and satellite tiles, a marker per saved location with the applied
  one highlighted, a click on the map pins that point for adding, and
  Hide map collapses it. A locate button jumps to the device's set
  location and tracks it, and clicking a table row fits the view to that
  location and the device point, so the set location never leaves the
  frame.
- Click a column header (name, latitude, longitude, timezone) to sort the
  table; the sort survives reloads.
- Row actions sit behind the `...` button on each row: Edit turns the
  name and coordinates into inputs with Save and Cancel; Remove asks
  again before deleting.
- The table refreshes itself within a couple of seconds when
  `locations.json` changes on disk.
- Movement simulation: after applying a location, simulate movement
  from that position at a chosen speed (km/h), following real roads
  when the routing service is reachable; the status line tracks
  distance and time. It starts from the location the app last set:
  devicectl cannot report the device's active position, so set a
  location first. Both Go buttons stop an active run first.

## Requirements

- Xcode installed on the Mac: the app drives `xcrun devicectl` from it.
- `uv` installed on the Mac: the release bundle syncs its Python
  environment with it on first launch.
- The iPhone must have Developer Mode on (Settings > Privacy & Security >
  Developer Mode) and be trusted by the Mac.

## Run

Download the release zip from GitHub Releases, unzip it anywhere and
double-click `SetGeoLoc.app`; the first launch syncs the environment with
`uv`, and the app shows its name and icon in the Dock.

For development, run from a checkout:

    uv sync
    uv run set-geo-loc

## Notes

- The highlighted table row marks the location applied in this session;
  devicectl cannot report the active simulation after a restart.
- Store writes are serialized within the app, but two separate processes
  writing `locations.json` can still clobber each other; edit the file only
  while the app is closed.

## Development

    uv run pytest

## License

[MIT](LICENSE)
