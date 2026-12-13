"""Frontend asset checks: Leaflet is bundled locally, app.js parses, and
the coordinate parser behaves as specified."""

import json
import subprocess
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "set_geo_loc" / "web"
LEAFLET_DIR = WEB_DIR / "vendor" / "leaflet"


def test_leaflet_is_bundled_locally():
    assert (LEAFLET_DIR / "leaflet.js").is_file()
    assert (LEAFLET_DIR / "leaflet.css").is_file()


def test_index_html_references_local_leaflet():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="vendor/leaflet/leaflet.css">' in html
    assert '<script src="vendor/leaflet/leaflet.js"></script>' in html


def test_app_js_parses():
    result = subprocess.run(
        ["node", "--check", str(WEB_DIR / "app.js")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def node_eval(script):
    """Run a node snippet with the web dir as its working directory."""
    return subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        cwd=WEB_DIR,
    )


def test_coords_js_parses():
    result = subprocess.run(
        ["node", "--check", str(WEB_DIR / "coords.js")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_parse_coordinates_accepts_decimal_pairs():
    script = (
        "const {parseCoordinates} = require('./coords.js');\n"
        "console.log(JSON.stringify(["
        "parseCoordinates('35.67, 139.65'),"
        "parseCoordinates(' 35.67 , 139.65 '),"
        "parseCoordinates('-36.85, 174.76')\n"
        "]));"
    )
    result = node_eval(script)
    assert result.returncode == 0, result.stderr
    parsed = json.loads(result.stdout)
    assert parsed[0] == {"lat": 35.67, "lon": 139.65}
    assert parsed[1] == {"lat": 35.67, "lon": 139.65}
    assert parsed[2] == {"lat": -36.85, "lon": 174.76}


def test_parse_coordinates_rejects_names_and_single_numbers():
    script = (
        "const {parseCoordinates} = require('./coords.js');\n"
        "console.log(JSON.stringify(["
        "parseCoordinates('Tokyo'),"
        "parseCoordinates('35.67')\n"
        "]));"
    )
    result = node_eval(script)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [None, None]


# The tile providers and their attributions are fixed by the brief (free
# providers, no keys, attribution required).

def test_app_js_uses_brief_tile_layers():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "https://tile.openstreetmap.org/{z}/{x}/{y}.png" in js
    assert "(c) OpenStreetMap contributors" in js
    assert (
        "https://server.arcgisonline.com/ArcGIS/rest/services"
        "/World_Imagery/MapServer/tile/{z}/{y}/{x}" in js
    )
    assert "Esri, Maxar, Earthstar Geographics" in js


# Leaflet must load first: init() runs at script evaluation time when the
# pywebview bridge already exists, and initMap() needs the global L.

def test_leaflet_loads_before_app_js():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert html.index("vendor/leaflet/leaflet.js") < html.index('src="app.js"')


# The search-driven add flow: one text input for a place name or pasted
# coordinates, results listed under it, and an add row that appears only
# once a point is pinned. The old three-field form is gone for good: a
# careless revert would crash onMapClick, which writes to #latitude.

def test_index_has_search_panel():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="search-input"' in html
    assert 'Search a place or paste lat, lon' in html
    assert 'id="search-results"' in html
    assert '<form id="add-form" class="hidden">' in html
    assert 'id="name"' in html


def test_index_has_no_three_field_form():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="latitude"' not in html
    assert 'id="longitude"' not in html


def test_app_js_pins_map_clicks_like_pasted_coordinates():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    # A map click must go through pinSearchResult; writing to the old
    # #latitude/#longitude inputs would throw (they no longer exist).
    assert "function onMapClick" in js
    on_click = js[js.index("function onMapClick"):js.index("function toggleMap")]
    assert "pinSearchResult(" in on_click
    assert "byId('latitude')" not in js
    assert "byId('longitude')" not in js


# Row clicks and the locate control make the map and table interactive.
# These are string-level checks on the assets; the lived behavior (pan,
# zoom, popup) is exercised by the main agent's GUI E2E.

def test_table_row_click_zooms_and_opens_popup():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    # The row click must ignore clicks on the Set/Remove buttons.
    assert "event.target.closest('button')" in js
    focus = js[js.index("function focusLocation"):]
    assert "setView([location.latitude, location.longitude], 14)" in focus
    assert "openPopup()" in focus


def test_locate_control_button_on_the_map():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "Locate set location" in js  # title and aria-label
    assert "position: 'topright'" in js
    assert "<svg" in js  # inline icon, no image asset
    # With nothing applied this session the button resets the view.
    locate = js[js.index("function onLocateClick"):]
    assert "resetMapView()" in locate


# The movement simulation panel: no start-from picker. The run always
# starts from the position the app last set, so the frontend passes only
# the device and the speed; the position comes from the backend.

def test_movement_simulation_panel_has_no_start_picker():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert "Movement simulation" in html
    assert 'id="city-run-start"' not in html


def test_app_js_starts_the_run_from_the_backend_position():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "function renderCityRunStart" not in js
    assert "byId('city-run-start')" not in js
    assert "call('start_city_run', device.udid, String(speed))" in js


# Bug guard: the search button is a submit button inside #search-form; if
# the form is not wired, the browser does a default submit (page reload)
# instead of the place search.

def test_search_form_is_wired_to_on_search_submit():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "function onSearchSubmit" in js
    wiring = js[js.index("function init()"):]
    assert "byId('search-form').addEventListener('submit', onSearchSubmit)" in wiring
