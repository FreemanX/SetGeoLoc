# set-geo-loc

A macOS desktop app that sets and clears the simulated GPS location of a
connected iPhone through `xcrun devicectl`, with a library of named saved
locations.

![Interface screenshot](docs/Interface.png)

## What it does

- Lists the devices devicectl knows about (physical and simulator); pick one
  from the selector and press Refresh to rescan.
- Find a place by name (searched online through Nominatim) or paste
  coordinates; the top result is pinned on the map and the name field is
  prefilled right away (a raw coordinate pin keeps the name field as it
  was), the dropdown switches the pin, and one click adds it.
  Go to stays disabled until the panel holds a point, then sends that
  point to the device without saving it.
  Locations persist in `locations.json` in the project directory (gitignored).
- Apply a location to the selected device or clear the simulation; every
  operation reports success or the devicectl error text.
- Shows each location's timezone (derived offline from the coordinates via
  timezonefinder) and its current local time.
- Interactive map above the table (Leaflet, bundled locally, no API keys):
  street and satellite tiles, a marker per saved location with the applied
  one highlighted, and a click on the map pins that point for adding. A
  locate button jumps to the location applied last (or resets the view),
  and clicking a table row zooms the map to that location.
- Click a column header (name, latitude, longitude, timezone) to sort the
  table; the sort survives reloads.
- The table refreshes itself within a couple of seconds when
  `locations.json` changes on disk.
- Movement simulation: after applying a location, simulate movement
  from that position at a chosen speed (km/h), following real roads
  when the routing service is reachable; the status line tracks
  distance and time. It starts from the location the app last set:
  devicectl cannot report the device's active position, so set a
  location first.

## Run

    open macos/SetGeoLoc.app

The app bundle shows the app name and icon in the Dock. Alternatively:

    uv run set-geo-loc

The first run needs the environment set up:

    uv sync

## Notes

- The "current" badge marks the location applied in this session; devicectl
  cannot report the active simulation after a restart.
- Store writes are serialized within the app, but two separate processes
  writing `locations.json` can still clobber each other; edit the file only
  while the app is closed.

## Development

    uv run pytest

## License

[MIT](LICENSE)
