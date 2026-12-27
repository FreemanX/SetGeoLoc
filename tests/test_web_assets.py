"""Frontend asset checks: Leaflet is bundled locally, every web script
parses, and the coordinate parser behaves as specified."""

import json
import re
import subprocess
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "set_geo_loc" / "web"
LEAFLET_DIR = WEB_DIR / "vendor" / "leaflet"

# The app is split into ordered classic scripts that share the page
# scope (no ES modules: pywebview loads index.html over file://, where
# WKWebView blocks module imports). The order here is the load order.
APP_SCRIPTS = ("state.js", "locations.js", "map.js", "movement.js", "app.js")


def read_app_js():
    """All app scripts concatenated in load order, so a static check
    sees the same source the page runs."""
    return "\n".join(
        (WEB_DIR / name).read_text(encoding="utf-8") for name in APP_SCRIPTS
    )


def test_leaflet_is_bundled_locally():
    assert (LEAFLET_DIR / "leaflet.js").is_file()
    assert (LEAFLET_DIR / "leaflet.css").is_file()


def test_index_html_references_local_leaflet():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="vendor/leaflet/leaflet.css">' in html
    assert '<script src="vendor/leaflet/leaflet.js"></script>' in html


def test_app_js_parses():
    for name in APP_SCRIPTS:
        result = subprocess.run(
            ["node", "--check", str(WEB_DIR / name)],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, name + ": " + result.stderr
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    srcs = re.findall(r'<script src="([^"]+)"', html)
    assert srcs == ["vendor/leaflet/leaflet.js", "coords.js"] + list(APP_SCRIPTS)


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
    js = read_app_js()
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
    assert 'id="go-to-button"' in html
    # The dropdown sits above the buttons; the divider opens the add row.
    assert html.index('id="search-results"') < html.index('id="go-to-button"')
    assert 'panel-divider' in html
    # The status box moved to a log panel beside the logo.
    assert 'id="log"' in html
    assert 'id="status"' not in html
    assert 'footer-note' not in html


def test_index_has_no_three_field_form():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="latitude"' not in html
    assert 'id="longitude"' not in html


def test_app_js_pins_map_clicks_like_pasted_coordinates():
    js = read_app_js()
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
    js = read_app_js()
    # The row click must ignore clicks on the row buttons and edit fields.
    assert "event.target.closest('button')" in js
    focus = js[js.index("function focusLocation"):]
    assert "fitBounds(L.latLngBounds(points), {maxZoom: 14})" in focus
    assert "openPopup()" in focus


def test_locate_control_button_on_the_map():
    js = read_app_js()
    assert "Locate set location" in js  # title and aria-label
    assert "position: 'topright'" in js
    assert "<svg" in js  # inline icon, no image asset
    # With nothing applied this session the button resets the view.
    locate = js[js.index("function onLocateClick"):]
    assert "resetMapView()" in locate


# Focusing a row keeps the device point in frame: the view fits both
# points, capped at the old row zoom.

def test_focus_location_keeps_the_device_point_in_frame():
    statements = (
        js_page()
        + "const seen = [];\n"
        + "map = {setView: function () {}, removeLayer: function () {},\n"
        + "  fitBounds: function (bounds, opts) { seen.push({\n"
        + "    bounds: bounds, maxZoom: opts.maxZoom}); }};\n"
        + "L.latLngBounds = function (pts) { return pts; };\n"
        + "state.devicePosition = {latitude: 35.6812,\n"
        + "  longitude: 139.7671};\n"
        + "focusLocation({id: 'a', latitude: 35.68, longitude: 139.76});\n"
        + "state.devicePosition = null;\n"
        + "focusLocation({id: 'a', latitude: 35.68, longitude: 139.76});\n"
        + "console.log(JSON.stringify({seen: seen}));"
    )
    result = run_app_js(statements)
    assert result["seen"] == [
        {"bounds": [[35.68, 139.76], [35.6812, 139.7671]], "maxZoom": 14},
        {"bounds": [[35.68, 139.76]], "maxZoom": 14},
    ]


# The movement simulation panel: no start-from picker. The run always
# starts from the position the app last set, so the frontend passes only
# the device and the speed; the position comes from the backend.

def test_movement_simulation_panel_has_no_start_picker():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert "Movement simulation" in html
    assert 'id="movement-start"' not in html


def test_app_js_starts_the_run_from_the_backend_position():
    js = read_app_js()
    assert "function renderMovementSimulationStart" not in js
    assert "byId('movement-start')" not in js
    assert "'start_movement_simulation', device.udid, String(speed)" in js


# Bug guard: the search button is a submit button inside #search-form; if
# the form is not wired, the browser does a default submit (page reload)
# instead of the place search.

def test_search_form_is_wired_to_on_search_submit():
    js = read_app_js()
    assert "function onSearchSubmit" in js
    wiring = js[js.index("function init()"):]
    assert "byId('search-form').addEventListener('submit', onSearchSubmit)" in wiring


def test_logo_button_is_wired_to_the_log_window():
    js = read_app_js()
    wiring = js[js.index("function init()") :]
    assert "byId('open-log').addEventListener('click', openLogWindow)" in wiring
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="open-log"' in html


def test_app_js_checks_the_environment_on_init():
    js = read_app_js()
    assert "function checkEnvironment" in js
    # The check tolerates an api bridge without check_environment (the
    # minimal node harness and older backends).
    assert "typeof window.pywebview.api.check_environment !== 'function'" in js
    wiring = js[js.index("function init()") :]
    assert "checkEnvironment()" in wiring


def test_log_page_has_no_copy_button():
    # The log window copies through native selection and Cmd-C, not a
    # button: the pasteboard helper was removed on request.
    html = (WEB_DIR / "log.html").read_text(encoding="utf-8")
    api = (WEB_DIR.parent / "api.py").read_text(encoding="utf-8")
    assert "copy-all" not in html
    assert "copy_log_text" not in api


def test_log_page_colors_levels_and_splits_sessions():
    html = (WEB_DIR / "log.html").read_text(encoding="utf-8")
    applog = (WEB_DIR.parent / "applog.py").read_text(encoding="utf-8")
    assert ".lv-warning" in html and ".lv-error" in html
    assert "session-sep" in html
    # The session marker literal must match on both sides, or the view
    # stops drawing separators.
    marker = applog.split('SESSION_START_MESSAGE = "')[1].split('"')[0]
    assert "var SESSION_START = '" + marker + "';" in html


def test_log_render_marks_sessions_and_levels():
    script = (
        (WEB_DIR / "log.html")
        .read_text(encoding="utf-8")
        .split("<script>")[1]
        .split("</script>")[0]
    )
    node = (
        "const rows = [];\n"
        "const logEl = {textContent: '',\n"
        "  appendChild: function (n) {\n"
        "    rows.push(n.className + '|' + n.textContent);\n"
        "  },\n"
        "  addEventListener: function () {}};\n"
        "global.window = {addEventListener: function () {}};\n"
        "global.document = {\n"
        "  getElementById: function () { return logEl; },\n"
        "  createElement: function () {\n"
        "    return {className: '', textContent: ''};\n"
        "  }};\n"
        + script
        + "\nrender('2026-12-14 16:02:11,001 INFO set_geo_loc.app:"
        " set-geo-loc starting\\n"
        "2026-12-14 16:02:12,002 WARNING set_geo_loc.api: slow\\n"
        "2026-12-14 16:02:13,003 ERROR set_geo_loc.api: boom\\n"
        "Traceback: bad\\n"
        "2026-12-14 16:05:00,000 INFO set_geo_loc.app:"
        " set-geo-loc starting');\n"
        "console.log(JSON.stringify(rows));"
    )
    result = node_eval(node)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        "session-sep|session 2026-12-14 16:02:11",
        "lv-info|2026-12-14 16:02:11,001 INFO set_geo_loc.app:"
        " set-geo-loc starting",
        "lv-warning|2026-12-14 16:02:12,002 WARNING set_geo_loc.api: slow",
        "lv-error|2026-12-14 16:02:13,003 ERROR set_geo_loc.api: boom",
        "lv-error|Traceback: bad",
        "session-sep|session 2026-12-14 16:05:00",
        "lv-info|2026-12-14 16:05:00,000 INFO set_geo_loc.app:"
        " set-geo-loc starting",
    ]


# --- row actions and inline editing ------------------------------------

CREATED_COLLECTOR = (
    "const created = [];\n"
    "document.createElement = function (tag) {\n"
    "  const n = el();\n"
    "  n.tag = tag;\n"
    "  n.appendChild = function (c) { n.childNodes.push(c); };\n"
    "  created.push(n);\n"
    "  return n;\n"
    "};\n"
)


def test_row_actions_are_go_and_a_menu_button():
    js = read_app_js()
    actions = js[js.index("function locationActions") :
                 js.index("function editActions")]
    assert "textContent = 'Go';" in actions
    assert "textContent = '...';" in actions
    assert "textContent = 'Set';" not in actions
    assert "textContent = 'Remove';" not in actions
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="go-to-button" type="button" data-needs-device="true">Go</button>' in html


def test_edit_mode_renders_inputs_and_save_cancel():
    statements = (
        js_page()
        + CREATED_COLLECTOR
        + "state.editingId = 'loc-1';\n"
        + "locationRow({id: 'loc-1', name: 'Home', latitude: 35.68,\n"
        + "  longitude: 139.76, timezone: 'Asia/Tokyo',\n"
        + "  utc_offset_minutes: 540});\n"
        + "console.log(JSON.stringify({\n"
        + "  inputs: created.filter(function (n) {\n"
        + "    return n.tag === 'input';\n"
        + "  }).map(function (n) {\n"
        + "    return [n.dataset.field, n.value];\n"
        + "  }),\n"
        + "  buttons: created.filter(function (n) {\n"
        + "    return n.tag === 'button';\n"
        + "  }).map(function (n) {\n"
        + "    return n.textContent;\n"
        + "  }),\n"
        + "  editing: created[0].className.indexOf('editing') >= 0}));\n"
    )
    result = run_app_js(statements)
    assert result["inputs"] == [
        ["name", "Home"],
        ["tags", ""],
        ["latitude", "35.68"],
        ["longitude", "139.76"],
    ]
    assert result["buttons"] == ["Save", "Cancel"]
    assert result["editing"] is True


def test_open_row_menu_lists_edit_and_remove():
    statements = (
        js_page()
        + CREATED_COLLECTOR
        + "document.body = el({appendChild: function (n) {\n"
        + "  this.childNodes.push(n);\n"
        + "}});\n"
        + "openRowMenu(el(), {id: 'loc-1', name: 'Home'});\n"
        + "const menu = document.body.childNodes[0];\n"
        + "console.log(JSON.stringify({\n"
        + "  items: menu.childNodes.map(function (n) {\n"
        + "    return n.textContent;\n"
        + "  }),\n"
        + "  left: menu.style.left,\n"
        + "  top: menu.style.top,\n"
        + "  open: rowMenu !== null}));\n"
    )
    result = run_app_js(statements)
    assert result["items"] == [
        "Set as destination",
        "Add as waypoint",
        "Edit",
        "Copy coordinates",
        "Remove",
    ]
    assert result["left"] == "8px" and result["top"] == "28px"
    assert result["open"] is True


def test_clicking_other_buttons_cancels_an_open_edit():
    statements = (
        js_page()
        + "function evt(closestMap) {\n"
        + "  return {target: {closest: function (sel) {\n"
        + "    return closestMap[sel] || null;\n"
        + "  }}};\n"
        + "}\n"
        + "function clickClosest(sel) {\n"
        + "  state.editingId = 'loc-1';\n"
        + "  onAnyClick(evt(sel));\n"
        + "  return state.editingId;\n"
        + "}\n"
        + "console.log(JSON.stringify({\n"
        + "  outside: clickClosest({button: {}}),\n"
        + "  ownRow: clickClosest({'button': {}, 'tr.editing': {}}),\n"
        + "  menuBtn: clickClosest({\n"
        + "    button: {}, '.row-menu-button': {}}),\n"
        + "  menu: clickClosest({'button': {}, '.row-menu': {}})}));"
    )
    result = run_app_js(statements)
    assert result == {
        "outside": None,
        "ownRow": "loc-1",
        "menuBtn": "loc-1",
        "menu": "loc-1",
    }


def test_render_devices_picks_the_first_device_until_chosen():
    # Clear (and every device-scoped button) stays disabled without a
    # selection, so loading the list picks the first device by default.
    statements = (
        js_page("'device-select': el()")
        + "state.devices = [{name: 'first', udid: 'u1'},"
        + " {name: 'second', udid: 'u2'}];\n"
        + "renderDevices();\n"
        + "const auto = [state.selectedUdid, byId('device-select').value];\n"
        + "state.selectedUdid = 'u2';\n"
        + "renderDevices();\n"
        + "const kept = [state.selectedUdid, byId('device-select').value];\n"
        + "console.log(JSON.stringify({auto: auto, kept: kept}));"
    )
    result = run_app_js(statements)
    assert result["auto"] == ["u1", "u1"]
    assert result["kept"] == ["u2", "u2"]


def test_movement_simulation_line_hides_the_error_text():
    statements = (
        js_page("'movement-status': el()")
        + "updateMovementSimulationLine({running: false, current: {lat: 35.0, lon: 139.0},\n"
        + "  distance_m: 20, elapsed_s: 30, following_roads: false,\n"
        + "  error: 'boom'});\n"
        + "console.log(JSON.stringify({line: byId('movement-status').textContent}));"
    )
    result = run_app_js(statements)
    assert result["line"] == "Stopped at 0.02 km, 00:30"


# --- functional app.js tests (node) -----------------------------------
#
# app.js runs inside a pywebview page, not as a module, so these tests
# load it in node through eval with stubbed globals and drive the
# search-driven add flow end to end: validation, pasted coordinates,
# the place search, the pin prefill rules and the search UI after an
# add. The lived GUI behavior (pin rendering, pan/zoom, popups) stays
# with the main agent's E2E.


def run_app_js(statements):
    """Load the split app scripts in node with stub globals, then run
    statements inside their shared scope; statements must print exactly
    one JSON line to stdout."""
    scripts = "[" + ", ".join(json.dumps(name) for name in APP_SCRIPTS) + "]"
    script = (
        "const fs = require('fs');\n"
        # coords.js exports via module.exports only while window is
        # undefined, so it must be required BEFORE the window stub.
        "global.parseCoordinates = require('./coords.js').parseCoordinates;\n"
        "global.window = {addEventListener: function () {}};\n"
        # L.Control.extend runs at map.js top level; circleMarker draws pins.
        "global.L = {Control: {extend: function () { return function () {}; }},\n"
        "  circleMarker: function () {"
        " return {addTo: function () { return this; }}; }};\n"
        "eval(" + scripts + ".map(function (f) {"
        " return fs.readFileSync(f, 'utf8'); }).join('\\n') + "
        + json.dumps(statements)
        + ");\n"
    )
    result = node_eval(script)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def js_page(overrides=""):
    """Statements that stub the page around app.js: an element factory,
    a document stub over a stable element map, and map/markerLayer
    stubs. Later object keys win, so an override replaces its standard
    element."""
    return (
        "function el(extra) {\n"
        "  const e = Object.assign({textContent: '', value: '',\n"
        "      className: '', dataset: {}, childNodes: [], style: {},\n"
        "      getBoundingClientRect: function () {\n"
        "        return {left: 0, top: 0, right: 120, bottom: 24};\n"
        "      },\n"
        "      classList: {add: function () {}, remove: function () {},\n"
        "        toggle: function () {}},\n"
        "      addEventListener: function () {}, setAttribute: function () {},\n"
        "      appendChild: function () {},\n"
        "      insertBefore: function (n) { e.childNodes.unshift(n); },\n"
        "      removeChild: function (n) {\n"
        "        const i = e.childNodes.indexOf(n);\n"
        "        if (i >= 0) e.childNodes.splice(i, 1);\n"
        "      }}, extra || {});\n"
        "  Object.defineProperty(e, 'firstChild',\n"
        "    {get: function () { return e.childNodes[0] || null; }});\n"
        "  Object.defineProperty(e, 'lastChild',\n"
        "    {get: function () {\n"
        "      return e.childNodes[e.childNodes.length - 1] || null; }});\n"
        "  return e;\n"
        "}\n"
        "const elements = {\n"
        "  'search-input': el(), 'search-results': el(), 'name': el(),\n"
        "  'add-form': el(), 'location-table': el(),\n  'log': el({appendChild: function (n) { this.childNodes.push(n); }}),\n"
        "  'no-locations': el()"
        + (",\n  " + overrides if overrides else "")
        + "\n};\n"
        "var document = {\n"
        "  getElementById: function (id) { return elements[id] || el(); },\n"
        "  querySelector: function () { return null; },\n"
        "  querySelectorAll: function () { return []; },\n"
        "  addEventListener: function () {},\n"
        "  createElement: function () { return el(); },\n"
        "};\n"
        "map = {setView: function () {}, removeLayer: function () {}};\n"
        "markerLayer = {clearLayers: function () {}, "
        "addLayer: function () {}};\n"
        "function logLatest() {\n"
        "  const n = byId('log').childNodes;\n"
        "  return n.length ? n[n.length - 1].textContent : '';\n"
        "}\n"
    )


# validateAdd receives the trimmed name (addLocation trims the field
# before validating), so the whitespace-only name is checked through the
# add flow: it must be rejected without a backend call.

def test_validate_add_rejects_bad_input_and_accepts_valid_ranges():
    statements = (
        js_page("'name': el({value: '   '})")
        + "state.searchPin = {name: null, latitude: 35.66, "
        "longitude: 139.74};\n"
        + "const saved = [];\n"
        + "window.pywebview = {api: {\n"
        + "  add_location: function (name, lat, lon) {\n"
        + "    saved.push([name, lat, lon]);\n"
        + "    return Promise.resolve({ok: true, data: {id: 'loc-1'}});\n"
        + "  },\n"
        + "  list_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  }}};\n"
        + "addLocation({preventDefault: function () {}});\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    table: [\n"
        + "      validateAdd('', 35, 139),\n"
        + "      validateAdd('Home', 91, 139),\n"
        + "      validateAdd('Home', -90.5, 139),\n"
        + "      validateAdd('Home', 35, 181),\n"
        + "      validateAdd('Home', 35, -180.5),\n"
        + "      validateAdd('Home', -90, 180),\n"
        + "      validateAdd('Home', 90, -180)],\n"
        + "    saved: saved,\n"
        + "    status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    table = result["table"]
    assert table[0]  # a name is required
    for entry in table[1:3]:
        assert entry and "Latitude" in entry  # latitude range -90..90
    for entry in table[3:5]:
        assert entry and "Longitude" in entry  # longitude range -180..180
    assert table[5] == "" and table[6] == ""  # the boundaries are valid
    assert result["saved"] == []  # whitespace-only name: no backend call
    assert result["status"]  # ...and the user is told why


def test_pasted_coordinates_pin_directly_without_a_search():
    statements = (
        js_page("'search-input': el({value: ' 35.67 , 139.65 '}), "
                "'name': el({value: 'previous name'})")
        + "const searches = [];\n"
        + "window.pywebview = {api: {search_places: function (query) {\n"
        + "  searches.push(query);\n"
        + "  return Promise.resolve({ok: true, data: []});\n"
        + "}}};\n"
        + "onSearchSubmit({preventDefault: function () {}});\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    pin: state.searchPin,\n"
        + "    searches: searches,\n"
        + "    nameValue: byId('name').value}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["pin"] == {"name": None, "latitude": 35.67, "longitude": 139.65}
    assert result["searches"] == []  # coordinate input never reaches Nominatim
    assert result["nameValue"] == "previous name"  # a raw pin keeps the field


def test_place_names_go_to_the_backend_search():
    statements = (
        js_page("'search-input': el({value: ' Tokyo Tower '})")
        + "const searches = [];\n"
        + "window.pywebview = {api: {search_places: function (query) {\n"
        + "  searches.push(query);\n"
        + "  return Promise.resolve({ok: true, data: []});\n"
        + "}}};\n"
        + "onSearchSubmit({preventDefault: function () {}});\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    searches: searches,\n"
        + "    statusText: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["searches"] == ["Tokyo Tower"]  # the trimmed query, once
    assert result["statusText"]  # the search reports to the status bar


def test_pin_prefills_the_name_only_for_named_results():
    statements = (
        js_page("'name': el({value: 'previous name'})")
        + "renderSearchResults([{name: 'Tokyo Tower, Tokyo, Japan',\n"
        + "  latitude: 35.66, longitude: 139.74}]);\n"
        + "pinSearchResult({name: 'Tokyo Tower, Tokyo, Japan',\n"
        + "  latitude: 35.66, longitude: 139.74}, 14);\n"
        + "const afterNamedPin = byId('name').value;\n"
        + "byId('name').value = 'My office';\n"
        + "pinSearchResult({name: null, latitude: 1.5, longitude: 2.5}, "
        "null);\n"
        + "console.log(JSON.stringify("
        "[afterNamedPin, byId('name').value]));"
    )
    result = run_app_js(statements)
    assert result[0] == "Tokyo Tower, Tokyo, Japan"  # display_name prefills
    assert result[1] == "My office"  # a raw pin never touches the field


def test_successful_add_clears_search_and_hides_the_row_but_keeps_the_name():
    statements = (
        js_page("'search-input': el({value: 'Tokyo Tower'}), "
                "'search-results': searchSelectStub(), "
                "'name': el({value: 'Tokyo Tower'})")
        + SEARCH_SELECT_STUB
        + "const formClasses = [];\n"
        + "elements['add-form'] = el({classList: {\n"
        + "  add: function (cls) { formClasses.push('+' + cls); },\n"
        + "  remove: function (cls) { formClasses.push('-' + cls); },\n"
        + "  toggle: function () {}}});\n"
        + "window.pywebview = {api: {\n"
        + "  add_location: function () {\n"
        + "    return Promise.resolve({ok: true, data: {id: 'loc-1'}});\n"
        + "  },\n"
        + "  list_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  }}};\n"
        + "renderSearchResults([{name: 'Tokyo Tower, Tokyo, Japan',\n"
        + "  latitude: 35.66, longitude: 139.74}]);\n"
        + "// The user shortens the prefilled display name before adding.\n"
        + "byId('name').value = 'Tokyo Tower';\n"
        + "addLocation({preventDefault: function () {}});\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    searchInput: byId('search-input').value,\n"
        + "    searchResults: byId('search-results').children.length,\n"
        + "    nameValue: byId('name').value,\n"
        + "    formClasses: formClasses}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["searchInput"] == ""  # the search input clears after an add
    assert result["searchResults"] == 0  # so do the dropdown options
    assert result["nameValue"] == "Tokyo Tower"  # the name field survives
    # The add row is revealed by the pin and hidden again by the add.
    assert result["formClasses"] == ["-hidden", "+hidden"]


# --- device marker, trail and external links ---------------------------


# pywebview has no back button, so an in-app navigation would lose the
# UI for good. Clicks on http(s) anchors must go to the backend instead
# (which opens the system browser); other clicks pass through untouched.

def test_external_link_clicks_open_in_the_system_browser():
    statements = (
        js_page()
        + "const opened = [];\n"
        + "let prevented = 0;\n"
        + "window.pywebview = {api: {open_external: function (url) {\n"
        + "  opened.push(url);\n"
        + "  return Promise.resolve({ok: true});\n"
        + "}}};\n"
        + "function anchorWith(href) {\n"
        + "  return {closest: function (selector) {\n"
        + "      return selector === 'a' ? this : null;\n"
        + "    },\n"
        + "    getAttribute: function () { return href; }};\n"
        + "}\n"
        + "function clickOn(target) {\n"
        + "  return {target: target,\n"
        + "    preventDefault: function () { prevented++; }};\n"
        + "}\n"
        + "onExternalLinkClick(clickOn(anchorWith(\n"
        + "  'https://www.openstreetmap.org/copyright')));\n"
        + "onExternalLinkClick(clickOn(anchorWith('file:///etc/passwd')));\n"
        + "onExternalLinkClick(clickOn(\n"
        + "  {closest: function () { return null; }}));\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({opened: opened, prevented: prevented}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    # Only the http link is opened, and only it is prevented.
    assert result["opened"] == ["https://www.openstreetmap.org/copyright"]
    assert result["prevented"] == 1


# While a run is active the status poll drives the map: the device
# marker moves to the run's current position and the trail grows by
# that point. The marker objects are stubbed; the assertions are on
# the recorded calls.

def test_poll_moves_the_device_marker_and_extends_the_trail():
    statements = (
        js_page("'movement-status': el()")
        + "const markers = [];\n"
        + "L.marker = function (latlng) {\n"
        + "  const marker = {latlng: latlng, moves: [],\n"
        + "    setLatLng: function (ll) { marker.moves.push(ll); },\n"
        + "    getElement: function () { return null; },\n"
        + "    bindPopup: function () { return marker; },\n"
        + "    addTo: function () { return marker; }};\n"
        + "  markers.push(marker);\n"
        + "  return marker;\n"
        + "};\n"
        + "L.divIcon = function () { return {}; };\n"
        + "const trails = [];\n"
        + "L.polyline = function (points) {\n"
        + "  const trail = {points: points.slice(), updates: [],\n"
        + "    setLatLngs: function (pts) { trail.updates.push(pts.slice()); },\n"
        + "    addTo: function () { return trail; }};\n"
        + "  trails.push(trail);\n"
        + "  return trail;\n"
        + "};\n"
        + "state.movementRunning = true;\n"
        + "window.pywebview = {api: {movement_simulation_status: function () {\n"
        + "  return Promise.resolve({ok: true, data: {\n"
        + "    running: true,\n"
        + "    start: {lat: 35.0, lon: 139.0},\n"
        + "    current: {lat: 35.001, lon: 139.001},\n"
        + "    distance_m: 132, elapsed_s: 12, speed_kmh: 10,\n"
        + "    following_roads: true, error: null}});\n"
        + "}}};\n"
        + "pollMovementSimulationStatus();\n"
        + "pollMovementSimulationStatus();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    devicePosition: state.devicePosition,\n"
        + "    markerCount: markers.length,\n"
        + "    markerAt: markers.length ? markers[0].latlng : null,\n"
        + "    moves: markers.length ? markers[0].moves : [],\n"
        + "    trailCount: trails.length,\n"
        + "    trailStart: trails.length ? trails[0].points : [],\n"
        + "    trailUpdates: trails.length ? trails[0].updates : [],\n"
        + "    statusLine: byId('movement-status').textContent}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["devicePosition"] == {"latitude": 35.001, "longitude": 139.001}
    # One device marker, created at the current position, then moved in
    # place by the second poll (never recreated).
    assert result["markerCount"] == 1
    assert result["markerAt"] == [35.001, 139.001]
    assert result["moves"] == [[35.001, 139.001]]
    # One trail polyline: created with the first point, then extended.
    assert result["trailCount"] == 1
    assert result["trailStart"] == [[35.001, 139.001]]
    assert result["trailUpdates"] == [[[35.001, 139.001], [35.001, 139.001]]]
    # The status line names the movement mode.
    assert "following roads" in result["statusLine"]


# Device-view zoom and follow: the locate button and the simulation start
# jump to street level, and a running simulation keeps the device dot
# centered until the user drags the map or the run ends.

DEVICE_MARKER_STUBS = (
    "L.marker = function (latlng) {\n"
    "  const marker = {latlng: latlng, setLatLng: function () {},\n"
    "    getElement: function () { return null; },\n"
    "    bindPopup: function () { return marker; },\n"
    "    addTo: function () { return marker; }};\n"
    "  return marker;\n"
    "};\n"
    "L.divIcon = function () { return {}; };\n"
    "L.polyline = function (points) {\n"
    "  return {setLatLngs: function () {},\n"
    "    addTo: function () { return this; }};\n"
    "};\n"
)


def test_map_click_prefills_the_search_input():
    # The clicked point lands in the FIND A PLACE field in the exact form
    # the coordinate parser accepts, so it can be refined before adding.
    statements = (
        js_page()
        + "onMapClick({latlng: {lat: 35.681234, lng: 139.767123}});\n"
        + "console.log(JSON.stringify({\n"
        + "  value: byId('search-input').value,\n"
        + "  parsed: parseCoordinates(byId('search-input').value)}));"
    )
    result = run_app_js(statements)
    assert result["value"] == "35.68123, 139.76712"
    assert result["parsed"] == {"lat": 35.68123, "lon": 139.76712}


def test_locate_button_zooms_to_street_level():
    statements = (
        js_page()
        + "const views = [];\n"
        + "map.setView = function (latlng, zoom) { views.push([latlng, zoom]); };\n"
        + "state.devicePosition = {latitude: 35.0, longitude: 139.0};\n"
        + "onLocateClick();\n"
        + "console.log(JSON.stringify({views: views}));"
    )
    result = run_app_js(statements)
    assert result["views"] == [[[35.0, 139.0], 16]]


def test_run_start_centers_the_device_and_enables_follow():
    statements = (
        js_page("'movement-status': el(),\n  'movement-speed': el({value: '10'})")
        + DEVICE_MARKER_STUBS
        + "const views = [];\n"
        + "map.setView = function (latlng, zoom) { views.push([latlng, zoom]); };\n"
        + "state.devices = [{name: 'test device', udid: 'u'}];\n"
        + "state.selectedUdid = 'u';\n"
        + "window.pywebview = {api: {start_movement_simulation: function () {\n"
        + "  return Promise.resolve({ok: true, data: {running: true,\n"
        + "    start: {lat: 35.0, lon: 139.0},\n"
        + "    current: {lat: 35.0, lon: 139.0}, distance_m: 0,\n"
        + "    elapsed_s: 0, speed_kmh: 10, following_roads: true,\n"
        + "    error: null}});\n"
        + "}}};\n"
        + "startMovementSimulation();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({views: views, follow: followDevice}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["views"] == [[[35.0, 139.0], 16]]
    assert result["follow"] is True


def test_poll_follows_the_dot_until_a_drag_or_the_stop():
    js = read_app_js()
    # The drag handler must be wired to the map, not just defined.
    assert "map.on('dragstart', cancelDeviceFollow)" in js
    statements = (
        js_page("'movement-status': el()")
        + DEVICE_MARKER_STUBS
        + "const pans = [];\n"
        + "map.panTo = function (latlng) { pans.push(latlng); };\n"
        + "state.movementRunning = true;\n"
        + "followDevice = true;\n"
        + "const status = {value: {running: true, current: {lat: 35.0, lon: 139.0}}};\n"
        + "window.pywebview = {api: {movement_simulation_status: function () {\n"
        + "  return Promise.resolve({ok: true, data: Object.assign({\n"
        + "    start: {lat: 35.0, lon: 139.0}, distance_m: 1, elapsed_s: 1,\n"
        + "    speed_kmh: 10, following_roads: true, error: null},\n"
        + "    status.value)});\n"
        + "}}};\n"
        + "pollMovementSimulationStatus();\n"
        + "setTimeout(function () {\n"
        + "  const whileRunning = pans.slice();\n"
        + "  cancelDeviceFollow();\n"
        + "  status.value.current = {lat: 35.1, lon: 139.1};\n"
        + "  pollMovementSimulationStatus();\n"
        + "  setTimeout(function () {\n"
        + "    const afterDrag = pans.slice();\n"
        + "    followDevice = true;\n"
        + "    status.value.running = false;\n"
        + "    pollMovementSimulationStatus();\n"
        + "    setTimeout(function () {\n"
        + "      console.log(JSON.stringify({\n"
        + "        whileRunning: whileRunning, afterDrag: afterDrag,\n"
        + "        followAfterStop: followDevice}));\n"
        + "    }, 0);\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    # While running the map follows each polled position.
    assert result["whileRunning"] == [[35.0, 139.0]]
    # After the user drags the map, later positions do not pull the view.
    assert result["afterDrag"] == [[35.0, 139.0]]
    # The stop poll re-centers once, then follow mode is off.
    assert result["followAfterStop"] is False


# --- backend event push -------------------------------------------------
#
# The backend pushes movement_status and locations_changed to the page;
# the polling intervals above stay as the fallback for pages without a
# push (and for the node harness, which drives the functions directly).

def test_the_frontend_receives_pushed_backend_events():
    # The page must accept pushed events through __onBackendEvent and
    # retire its polling fallback once check_environment reports
    # push_enabled; a dropped wiring here would silently keep polling
    # or, worse, drop events entirely.
    js = read_app_js()
    assert "window.__onBackendEvent = function (name, payload)" in js
    assert "applyMovementSimulationStatus(result.data)" in js
    assert "applyMovementSimulationStatus(payload)" in js
    assert "clearInterval(movementPollTimer)" in js
    assert "clearInterval(storeWatchTimer)" in js
    assert "result.data.push_enabled" in js


def test_a_pushed_movement_status_updates_the_device_ui():
    statements = (
        js_page("'movement-status': el()")
        + DEVICE_MARKER_STUBS
        + "state.movementRunning = true;\n"
        + "window.__onBackendEvent('movement_status', {\n"
        + "  running: true, start: {lat: 35.0, lon: 139.0},\n"
        + "  current: {lat: 35.001, lon: 139.001},\n"
        + "  distance_m: 132, elapsed_s: 12, speed_kmh: 10,\n"
        + "  following_roads: true, error: null,\n"
        + "  planned_path: [], destination: null, paused: false});\n"
        + "console.log(JSON.stringify({\n"
        + "  devicePosition: state.devicePosition,\n"
        + "  statusLine: byId('movement-status').textContent}));"
    )
    result = run_app_js(statements)
    assert result["devicePosition"] == {"latitude": 35.001, "longitude": 139.001}
    # The status line names the movement mode, as a polled update would.
    assert "following roads" in result["statusLine"]


def test_a_pushed_status_is_ignored_while_a_call_is_in_flight():
    # A late event must not fight the backend call that caused it: while
    # a call is in flight the pushed status is dropped.
    statements = (
        js_page("'movement-status': el()")
        + DEVICE_MARKER_STUBS
        + "state.movementRunning = true;\n"
        + "state.busy = true;\n"
        + "window.__onBackendEvent('movement_status', {\n"
        + "  running: true, current: {lat: 35.001, lon: 139.001},\n"
        + "  distance_m: 132, elapsed_s: 12, speed_kmh: 10,\n"
        + "  following_roads: true, error: null,\n"
        + "  planned_path: [], destination: null, paused: false});\n"
        + "console.log(JSON.stringify({\n"
        + "  devicePosition: state.devicePosition,\n"
        + "  statusLine: byId('movement-status').textContent}));"
    )
    result = run_app_js(statements)
    assert result["devicePosition"] is None
    assert result["statusLine"] == ""


def test_a_pushed_store_change_reloads_only_when_idle():
    # An external store edit reloads the table when the page is idle,
    # but never while a call is in flight or a row is being edited.
    statements = (
        js_page()
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  list_locations: function () {\n"
        + "    calls.push('list_locations');\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  }}};\n"
        + "window.__onBackendEvent('locations_changed', {});\n"
        + "setTimeout(function () {\n"
        + "  const idleCalls = calls.slice();\n"
        + "  state.busy = true;\n"
        + "  window.__onBackendEvent('locations_changed', {});\n"
        + "  state.busy = false;\n"
        + "  state.editingId = 'loc-1';\n"
        + "  window.__onBackendEvent('locations_changed', {});\n"
        + "  state.editingId = null;\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({\n"
        + "      idleCalls: idleCalls,\n"
        + "      totalCalls: calls.length}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["idleCalls"] == ["list_locations"]
    # Busy or mid-edit: the push must not yank the table under the user.
    assert result["totalCalls"] == 1


# A <select> stub for the search-results dropdown: children are real
# objects, and clearing textContent removes them like the DOM does.

SEARCH_SELECT_STUB = (
    "function searchSelectStub() {\n"
    "  var classes = [];\n"
    "  var sel = {\n"
    "    children: [], value: '', className: 'search-results',\n"
    "    classList: {\n"
    "      add: function (c) { if (classes.indexOf(c) < 0) classes.push(c); },\n"
    "      remove: function (c) {\n"
    "        var i = classes.indexOf(c);\n"
    "        if (i >= 0) classes.splice(i, 1);\n"
    "      },\n"
    "      contains: function (c) { return classes.indexOf(c) >= 0; },\n"
    "      toggle: function () {}\n"
    "    },\n"
    "    addEventListener: function () {},\n"
    "    appendChild: function (n) { sel.children.push(n); },\n"
    "    setAttribute: function () {}\n"
    "  };\n"
    "  Object.defineProperty(sel, 'textContent', {\n"
    "    get: function () { return ''; },\n"
    "    set: function () { sel.children = []; }\n"
    "  });\n"
    "  sel.classes = classes;\n"
    "  return sel;\n"
    "}\n"
)

# The Go to button: sends the panel's current point - the pinned point or
# typed coordinates - to the device without saving a location.

GO_TO_STUBS = (
    "state.devices = [{name: 'test device', udid: 'u'}];\n"
    "state.selectedUdid = 'u';\n"
    "const sent = [];\n"
    "window.pywebview = {api: {\n"
    "  set_coordinates: function () {\n"
    "    sent.push(Array.prototype.slice.call(arguments));\n"
    "    return Promise.resolve({ok: true});\n"
    "  },\n"
    "  device_position: function () {\n"
    "    return Promise.resolve({ok: true, data: null});\n"
    "  }}};\n"
)


def test_go_to_sends_the_pinned_point_to_the_device():
    statements = (
        js_page()
        + GO_TO_STUBS
        + "state.searchPin = {latitude: 35.5, longitude: 139.5};\n"
        + "goTo();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    sent: sent, status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["sent"] == [["u", "35.5", "139.5"]]
    assert result["status"] == "Sent 35.5000, 139.5000 to test device."


def test_go_to_falls_back_to_typed_coordinates():
    statements = (
        js_page()
        + GO_TO_STUBS
        + "byId('search-input').value = '35.68, 139.76';\n"
        + "goTo();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({sent: sent}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["sent"] == [["u", "35.68", "139.76"]]


def test_go_to_without_a_point_asks_for_one():
    statements = (
        js_page()
        + GO_TO_STUBS
        + "goTo();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    sent: sent, status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["sent"] == []
    assert "Click the map" in result["status"]


TABLE_STUB = ("'location-table': (function () { const t = el({rows: [],\n"
              "  appendChild: function (row) { this.rows.push(row); }});\n"
              "  Object.defineProperty(t, 'textContent',\n"
              "    {get: function () { return ''; },\n"
              "     set: function () { t.rows.length = 0; }});\n"
              "  return t; })()")

LOC_ROW_A = ("{id: 'a', name: 'A', latitude: 1, longitude: 2,\n"
             "  utc_offset_minutes: 0, timezone: 'X'}")
LOC_ROW_B = ("{id: 'b', name: 'B', latitude: 3, longitude: 4,\n"
             "  utc_offset_minutes: 0, timezone: 'X'}")


# The log panel reads top to bottom: history above, newest at the end.

def test_log_panel_keeps_the_newest_message_first_and_caps():
    statements = (
        js_page()
        + "for (var i = 1; i <= 10; i++) setStatus('m' + i);\n"
        + "setStatus('top', 'error');\n"
        + "const lines = byId('log').childNodes.map(function (n) {\n"
        + "  return n.textContent;});\n"
        + "console.log(JSON.stringify({\n"
        + "  first: lines[0], count: lines.length,\n"
        + "  last: lines[lines.length - 1]}));"
    )
    result = run_app_js(statements)
    assert result == {"first": "m4", "count": 8, "last": "top"}


# The applied row is tinted in place; no text badge consumes a cell.

def test_the_applied_row_is_highlighted_without_a_badge():
    statements = (
        js_page(TABLE_STUB)
        + "state.locations = [" + LOC_ROW_A + ",\n  " + LOC_ROW_B + "];\n"
        + "state.lastAppliedId = 'a';\n"
        + "renderLocations();\n"
        + "const rows = byId('location-table').rows;\n"
        + "console.log(JSON.stringify({\n"
        + "  a: rows[0].className, b: rows[1].className}));"
    )
    result = run_app_js(statements)
    assert result == {"a": "location current", "b": "location"}


# Applying a point from FIND A PLACE must drop the saved row's highlight.

def test_go_to_clears_the_highlight_of_a_saved_row():
    statements = (
        js_page(TABLE_STUB)
        + GO_TO_STUBS
        + "state.locations = [" + LOC_ROW_A + "];\n"
        + "state.lastAppliedId = 'a';\n"
        + "renderLocations();\n"
        + "state.searchPin = {latitude: 35.5, longitude: 139.5};\n"
        + "goTo();\n"
        + "setTimeout(function () {\n"
        + "  const rows = byId('location-table').rows;\n"
        + "  console.log(JSON.stringify({\n"
        + "    count: rows.length, first: rows[0].className}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result == {"count": 1, "first": "location"}
# Go to must stay disabled until the panel holds a real point.

def test_go_to_button_needs_a_device_and_a_real_point():
    statements = (
        js_page()
        + "const goBtn = {id: 'go-to-button',\n"
        + "  dataset: {needsDevice: 'true'}, disabled: true};\n"
        + "document.querySelectorAll = function () { return [goBtn]; };\n"
        + "state.selectedUdid = 'u';\n"
        + "updateActionState();\n"
        + "const withoutPin = goBtn.disabled;\n"
        + "pinSearchResult({name: 'A', latitude: 1, longitude: 2}, null);\n"
        + "const withPin = goBtn.disabled;\n"
        + "clearSearchPin();\n"
        + "const afterClear = goBtn.disabled;\n"
        + "console.log(JSON.stringify({\n"
        + "  withoutPin: withoutPin, withPin: withPin,\n"
        + "  afterClear: afterClear}));"
    )
    result = run_app_js(statements)
    assert result == {"withoutPin": True, "withPin": False, "afterClear": True}

# The search results dropdown replaces the old stacked result rows.

def test_search_results_render_as_dropdown_options_and_picking_pins():
    statements = (
        js_page("'search-results': searchSelectStub()")
        + SEARCH_SELECT_STUB
        + "renderSearchResults([\n"
        + "  {name: 'A', latitude: 1, longitude: 2},\n"
        + "  {name: 'B', latitude: 3, longitude: 4},\n"
        + "  {name: 'C', latitude: 5, longitude: 6},\n"
        + "  {name: 'D', latitude: 7, longitude: 8},\n"
        + "  {name: 'E', latitude: 9, longitude: 10},\n"
        + "  {name: 'F', latitude: 11, longitude: 12}]);\n"
        + "const sel = byId('search-results');\n"
        + "const labels = sel.children.map(function (o) {\n"
        + "  return o.textContent;});\n"
        + "const hiddenAfterRender = sel.classes.indexOf('hidden');\n"
        + "const pinAfterRender = state.searchPin && state.searchPin.name;\n"
        + "sel.value = '2';\n"
        + "onSearchResultPick();\n"
        + "console.log(JSON.stringify({\n"
        + "  labels: labels, hiddenAfterRender: hiddenAfterRender,\n"
        + "  pinAfterRender: pinAfterRender,\n"
        + "  pinName: state.searchPin && state.searchPin.name}));"
    )
    result = run_app_js(statements)
    assert result["labels"] == ["A", "B", "C", "D", "E"]
    assert result["hiddenAfterRender"] == -1
    assert result["pinAfterRender"] == "A"  # first result pinned on fill
    assert result["pinName"] == "C"


def test_clearing_search_results_empties_and_hides_the_dropdown():
    statements = (
        js_page("'search-results': searchSelectStub()")
        + SEARCH_SELECT_STUB
        + "renderSearchResults([{name: 'A', latitude: 1, longitude: 2}]);\n"
        + "clearSearchResults();\n"
        + "const sel = byId('search-results');\n"
        + "console.log(JSON.stringify({\n"
        + "  children: sel.children.length,\n"
        + "  hidden: sel.classes.indexOf('hidden') >= 0}));"
    )
    result = run_app_js(statements)
    assert result == {"children": 0, "hidden": True}


def test_first_result_is_pinned_as_soon_as_the_dropdown_fills():
    statements = (
        js_page("'search-results': searchSelectStub()")
        + SEARCH_SELECT_STUB
        + "renderSearchResults([{name: 'A', latitude: 1, longitude: 2}]);\n"
        + "console.log(JSON.stringify({\n"
        + "  pinName: state.searchPin && state.searchPin.name}));"
    )
    result = run_app_js(statements)
    assert result["pinName"] == "A"


def test_clear_and_go_to_stop_active_run_so_poll_cannot_revert_marker():
    statements = (
        js_page("'movement-status': el()")
        + DEVICE_MARKER_STUBS
        + "state.devices = [{name: 'test device', udid: 'u'}];\n"
        + "state.selectedUdid = 'u';\n"
        + "state.movementRunning = true;\n"
        + "followDevice = true;\n"
        + "state.devicePosition = {latitude: 35.0, longitude: 139.0};\n"
        + "window.pywebview = {api: {\n"
        + "  clear_location: function () {\n"
        + "    return Promise.resolve({ok: true});\n"
        + "  },\n"
        + "  set_coordinates: function () {\n"
        + "    return Promise.resolve({ok: true});\n"
        + "  },\n"
        + "  list_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  },\n"
        + "  device_position: function () {\n"
        + "    return Promise.resolve({ok: true, data: state.nextDevicePos});\n"
        + "  },\n"
        + "  movement_simulation_status: function () {\n"
        + "    return Promise.resolve({ok: true, data: {\n"
        + "      running: false, start: {lat: 35.0, lon: 139.0},\n"
        + "      current: {lat: 35.0, lon: 139.0}, distance_m: 10,\n"
        + "      elapsed_s: 5, following_roads: false, error: null}});\n"
        + "  }}};\n"
        + "state.nextDevicePos = null;\n"
        + "clearSimulatedLocation();\n"
        + "setTimeout(function () {\n"
        + "  pollMovementSimulationStatus();\n"
        + "  setTimeout(function () {\n"
        + "    const afterClear = {\n"
        + "      running: state.movementRunning,\n"
        + "      follow: followDevice,\n"
        + "      pos: state.devicePosition,\n"
        + "      trailLen: deviceTrailPoints.length\n"
        + "    };\n"
        + "    state.movementRunning = true;\n"
        + "    followDevice = true;\n"
        + "    state.searchPin = {latitude: 48.85, longitude: 2.35};\n"
        + "    state.nextDevicePos = {latitude: 48.85, longitude: 2.35};\n"
        + "    goTo();\n"
        + "    setTimeout(function () {\n"
        + "      pollMovementSimulationStatus();\n"
        + "      setTimeout(function () {\n"
        + "        console.log(JSON.stringify({\n"
        + "          afterClear: afterClear,\n"
        + "          afterGoTo: {\n"
        + "            running: state.movementRunning,\n"
        + "            follow: followDevice,\n"
        + "            pos: state.devicePosition\n"
        + "          }\n"
        + "        }));\n"
        + "      }, 0);\n"
        + "    }, 0);\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["afterClear"] == {
        "running": False,
        "follow": False,
        "pos": None,
        "trailLen": 0,
    }
    assert result["afterGoTo"] == {
        "running": False,
        "follow": False,
        "pos": {"latitude": 48.85, "longitude": 2.35},
    }


def test_save_edit_rejects_empty_coordinates_without_saving_zero():
    statements = (
        js_page()
        + "const calls = [];\n"
        + "window.pywebview = {api: {update_location: function () {\n"
        + "  calls.push(Array.prototype.slice.call(arguments));\n"
        + "  return Promise.resolve({ok: true});\n"
        + "}}};\n"
        + "saveEdit({name: {value: 'Home'}, latitude: {value: ''},\n"
        + "  longitude: {value: '139.7'}}, {id: 'loc-1', name: 'Home'});\n"
        + "saveEdit({name: {value: 'Home'}, latitude: {value: '35.6'},\n"
        + "  longitude: {value: '   '}}, {id: 'loc-1', name: 'Home'});\n"
        + "console.log(JSON.stringify({calls: calls, status: logLatest()}));"
    )
    result = run_app_js(statements)
    assert result["calls"] == []
    assert "Latitude and longitude must be numbers." in result["status"]


def test_empty_search_results_keep_dropdown_hidden():
    statements = (
        js_page("'search-results': searchSelectStub()")
        + SEARCH_SELECT_STUB
        + "renderSearchResults([]);\n"
        + "const sel = byId('search-results');\n"
        + "console.log(JSON.stringify({\n"
        + "  hidden: sel.classes.indexOf('hidden') >= 0,\n"
        + "  count: sel.children.length}));"
    )
    result = run_app_js(statements)
    assert result == {"hidden": True, "count": 0}


def test_watch_store_changes_skips_while_editing_and_syncs_on_reload():
    statements = (
        js_page(TABLE_STUB)
        + "let listCalls = 0;\n"
        + "let token = 't1';\n"
        + "window.pywebview = {api: {\n"
        + "  list_locations: function () {\n"
        + "    listCalls++;\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  },\n"
        + "  store_change_token: function () {\n"
        + "    return Promise.resolve({ok: true, data: token});\n"
        + "  }}};\n"
        + "reloadLocations();\n"
        + "setTimeout(function () {\n"
        + "  const afterInitial = listCalls;\n"
        + "  token = 't2';\n"
        + "  state.editingId = 'a';\n"
        + "  watchStoreChanges();\n"
        + "  setTimeout(function () {\n"
        + "    const whileEditing = listCalls;\n"
        + "    state.editingId = null;\n"
        + "    watchStoreChanges();\n"
        + "    setTimeout(function () {\n"
        + "      console.log(JSON.stringify({\n"
        + "        afterInitial: afterInitial,\n"
        + "        whileEditing: whileEditing,\n"
        + "        afterEditEnd: listCalls}));\n"
        + "    }, 0);\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result == {"afterInitial": 1, "whileEditing": 1, "afterEditEnd": 2}


def test_open_row_menu_clamps_to_viewport_when_near_bottom():
    statements = (
        js_page()
        + CREATED_COLLECTOR
        + "window.innerWidth = 800;\n"
        + "window.innerHeight = 400;\n"
        + "document.body = el({appendChild: function (n) {\n"
        + "  n.getBoundingClientRect = function () {\n"
        + "    return {left: 0, top: 0, right: 120, bottom: 70, width: 120, height: 70};\n"
        + "  };\n"
        + "  this.childNodes.push(n);\n"
        + "}});\n"
        + "const anchor = el({getBoundingClientRect: function () {\n"
        + "  return {left: 600, top: 360, right: 640, bottom: 384};\n"
        + "}});\n"
        + "openRowMenu(anchor, {id: 'loc-1', name: 'Home'});\n"
        + "const menu = document.body.childNodes[0];\n"
        + "console.log(JSON.stringify({top: menu.style.top, left: menu.style.left}));"
    )
    result = run_app_js(statements)
    # 360 - 4 - 70 = 286px (flipped above the anchor instead of clipping below 400px).
    assert result == {"top": "286px", "left": "520px"}


def test_log_page_loads_immediately_if_bridge_already_ready():
    script = (
        (WEB_DIR / "log.html")
        .read_text(encoding="utf-8")
        .split("<script>")[1]
        .split("</script>")[0]
    )
    node = (
        "const rows = [];\n"
        "const logEl = {textContent: '',\n"
        "  appendChild: function (n) { rows.push(n.textContent); },\n"
        "  addEventListener: function () {}};\n"
        "global.window = {\n"
        "  pywebview: {api: {get_log_text: function () {\n"
        "    return Promise.resolve({ok: true, data: {text: 'hello log'}});\n"
        "  }}},\n"
        "  addEventListener: function () {}\n"
        "};\n"
        "global.document = {\n"
        "  getElementById: function () { return logEl; },\n"
        "  createElement: function () { return {className: '', textContent: ''}; }\n"
        "};\n"
        + script
        + "\nsetTimeout(function () { console.log(JSON.stringify(rows)); }, 0);"
    )
    result = node_eval(node)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["hello log"]


def test_collapsed_map_defers_set_view_until_expanded():
    statements = (
        js_page(
            "'map-panel': el({classList: {toggle: function () {\n"
            "  this._c = !this._c; return this._c;\n"
            "}, contains: function () { return this._c; }, _c: true}}),\n"
            "'map-toggle': el()"
        )
        + "const calls = [];\n"
        + "map = {\n"
        + "  setView: function (ll, z) { calls.push(['setView', ll, z]); },\n"
        + "  invalidateSize: function () { calls.push(['invalidate']); },\n"
        + "  removeLayer: function () {}\n"
        + "};\n"
        + "setMapView([35.0, 139.0], 16);\n"
        + "const whileCollapsed = calls.slice();\n"
        + "toggleMap();\n"
        + "console.log(JSON.stringify({whileCollapsed: whileCollapsed, afterOpen: calls}));"
    )
    result = run_app_js(statements)
    assert result["whileCollapsed"] == []
    assert result["afterOpen"] == [["invalidate"], ["setView", [35.0, 139.0], 16]]


def test_advanced_settings_is_collapsed_by_default_with_info_tooltips():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert '<details class="advanced-settings">' in html
    assert '<details class="advanced-settings" open' not in html
    details = html.split('<details class="advanced-settings">')[1].split("</details>")[0]
    for control_id in (
        'id="movement-loop"',
        'id="movement-natural"',
        'id="movement-drift"',
        'id="movement-routing-url"',
        'id="movement-import-gpx"',
        'id="movement-export-gpx"',
        'id="movement-dest-button"',
    ):
        assert control_id in details
    assert details.count('class="info-tip"') == 3
    assert details.count('data-tip="') == 3


def test_live_toggles_and_destination_update_running_simulation():
    statements = (
        js_page(
            "'movement-dest': el(), 'movement-dest-button': el(),\n"
            "  'movement-loop': el({checked: false}),\n"
            "  'movement-natural': el({checked: false}),\n"
            "  'movement-drift': el({checked: false}),\n"
            "  'movement-status': el()"
        )
        + DEVICE_MARKER_STUBS
        + "const calls = [];\n"
        + "state.movementRunning = true;\n"
        + "state.searchPin = {latitude: 35.1, longitude: 139.1};\n"
        + "window.pywebview = {api: {\n"
        + "  set_movement_simulation_destination: function (lat, lon) {\n"
        + "    calls.push(['dest', lat, lon]);\n"
        + "    return Promise.resolve({ok: true, data: {\n"
        + "      running: true, current: {lat: 35.0, lon: 139.0},\n"
        + "      distance_m: 0, elapsed_s: 0, following_roads: true,\n"
        + "      planned_path: lat ? [[35.0, 139.0], [35.1, 139.1]] : []}});\n"
        + "  },\n"
        + "  set_movement_simulation_loop: function (v) {\n"
        + "    calls.push(['loop', v]);\n"
        + "    return Promise.resolve({ok: true, data: {\n"
        + "      running: true, current: {lat: 35.0, lon: 139.0},\n"
        + "      distance_m: 0, elapsed_s: 0, following_roads: true, planned_path: []}});\n"
        + "  },\n"
        + "  set_movement_simulation_natural_motion: function (v) {\n"
        + "    calls.push(['natural', v]);\n"
        + "    return Promise.resolve({ok: true, data: {\n"
        + "      running: true, current: {lat: 35.0, lon: 139.0},\n"
        + "      distance_m: 0, elapsed_s: 0, following_roads: true}});\n"
        + "  },\n"
        + "  set_movement_simulation_stationary_drift: function (v) {\n"
        + "    calls.push(['drift', v]);\n"
        + "    return Promise.resolve({ok: true, data: {\n"
        + "      running: true, current: {lat: 35.0, lon: 139.0},\n"
        + "      distance_m: 0, elapsed_s: 0, following_roads: false, planned_path: []}});\n"
        + "  }\n"
        + "}};\n"
        + "onDestinationToggle();\n"
        + "byId('movement-loop').checked = true; onMovementSimulationLoopChange();\n"
        + "byId('movement-natural').checked = true; onMovementSimulationNaturalChange();\n"
        + "byId('movement-drift').checked = true; onMovementSimulationDriftChange();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({calls: calls}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["calls"] == [
        ["dest", "35.1", "139.1"],
        ["loop", True],
        ["natural", True],
        ["drift", True],
    ]


def test_start_while_paused_resumes_instead_of_restarting():
    statements = (
        js_page("'movement-status': el(), 'movement-pause-button': el()")
        + "const calls = [];\n"
        + "state.devices = [{name: 'test device', udid: 'u'}];\n"
        + "state.selectedUdid = 'u';\n"
        + "state.movementRunning = true;\n"
        + "state.movementPaused = true;\n"
        + "window.pywebview = {api: {\n"
        + "  resume_movement_simulation: function () {\n"
        + "    calls.push('resume');\n"
        + "    return Promise.resolve({ok: true, data: {\n"
        + "      running: true, paused: false,\n"
        + "      current: {lat: 35.0, lon: 139.0}, distance_m: 150,\n"
        + "      elapsed_s: 20, following_roads: true}});\n"
        + "  },\n"
        + "  start_movement_simulation: function () {\n"
        + "    calls.push('start');\n"
        + "    return Promise.resolve({ok: true, data: {}});\n"
        + "  }\n"
        + "}};\n"
        + "startMovementSimulation();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    calls: calls,\n"
        + "    paused: state.movementPaused,\n"
        + "    pauseLabel: byId('movement-pause-button').textContent}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result == {
        "calls": ["resume"],
        "paused": False,
        "pauseLabel": "Pause",
    }


# --- section 1: destinations, pause, per-device state, ergonomics ------

def test_sort_devices_puts_connected_booted_devices_first():
    statements = (
        js_page()
        + "const devices = [\n"
        + "  {udid: 'b'},\n"
        + "  {udid: 'a', connection_state: 'connected', boot_state: 'booted'},\n"
        + "  {udid: 'c', boot_state: 'booted'},\n"
        + "  {udid: 'd', connection_state: 'connected', boot_state: 'booted'}];\n"
        + "const order = sortDevices(devices).map(function (d) {\n"
        + "  return d.udid;});\n"
        + "console.log(JSON.stringify({order: order}));"
    )
    result = run_app_js(statements)
    # Rank 0 (connected and booted) first, stable; rank 1 (either state)
    # next; devices without state fields keep the backend order last.
    assert result["order"] == ["a", "d", "c", "b"]


def test_go_to_button_enables_on_typed_coordinates():
    statements = (
        js_page()
        + "const goBtn = {id: 'go-to-button',\n"
        + "  dataset: {needsDevice: 'true'}, disabled: true};\n"
        + "document.querySelectorAll = function () { return [goBtn]; };\n"
        + "state.selectedUdid = 'u';\n"
        + "byId('search-input').value = '35.68, 139.76';\n"
        + "updateActionState();\n"
        + "const withCoords = goBtn.disabled;\n"
        + "byId('search-input').value = '';\n"
        + "updateActionState();\n"
        + "console.log(JSON.stringify({\n"
        + "  withCoords: withCoords, empty: goBtn.disabled}));"
    )
    result = run_app_js(statements)
    # Typed coordinates count as a real point, so Go enables without a pin.
    assert result == {"withCoords": False, "empty": True}


def test_location_filter_narrows_the_table():
    statements = (
        js_page(TABLE_STUB + ",\n  'location-filter': el()")
        + "state.locations = [" + LOC_ROW_A + ",\n  " + LOC_ROW_B + "];\n"
        + "function rowIds() {\n"
        + "  return byId('location-table').rows.map(function (r) {\n"
        + "    return r.dataset.id;});\n"
        + "}\n"
        + "renderLocations();\n"
        + "const all = rowIds();\n"
        + "byId('location-filter').value = 'a';\n"
        + "renderLocations();\n"
        + "const byName = rowIds();\n"
        + "byId('location-filter').value = ' x ';\n"
        + "renderLocations();\n"
        + "const byTimezone = rowIds();\n"
        + "byId('location-filter').value = 'zzz';\n"
        + "renderLocations();\n"
        + "console.log(JSON.stringify({\n"
        + "  all: all, byName: byName, byTimezone: byTimezone,\n"
        + "  none: rowIds()}));"
    )
    result = run_app_js(statements)
    assert result["all"] == ["a", "b"]
    assert result["byName"] == ["a"]
    # Both rows live in timezone 'X'; the filter trims surrounding space.
    assert result["byTimezone"] == ["a", "b"]
    assert result["none"] == []


def test_edit_fields_save_on_enter_and_cancel_on_escape():
    statements = (
        js_page()
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  update_location: function () {\n"
        + "    calls.push(Array.prototype.slice.call(arguments));\n"
        + "    return Promise.resolve({ok: true});\n"
        + "  },\n"
        + "  list_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  }}};\n"
        + "function keyField(value) {\n"
        + "  const field = {value: value, handlers: {}};\n"
        + "  field.addEventListener = function (type, fn) {\n"
        + "    field.handlers[type] = fn;\n"
        + "  };\n"
        + "  return field;\n"
        + "}\n"
        + "const fields = {name: keyField('Home'),\n"
        + "  latitude: keyField('35.6'), longitude: keyField('139.7')};\n"
        + "const location = {id: 'loc-1', name: 'Home'};\n"
        + "wireEditKeys(fields, location);\n"
        + "state.editingId = 'loc-1';\n"
        + "fields.name.handlers.keydown({key: 'Escape'});\n"
        + "const afterEscape = state.editingId;\n"
        + "state.editingId = 'loc-1';\n"
        + "fields.latitude.handlers.keydown({\n"
        + "  key: 'Enter', preventDefault: function () {}});\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    afterEscape: afterEscape, calls: calls}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["afterEscape"] is None
    assert result["calls"] == [["loc-1", "Home", 35.6, 139.7]]


def test_save_device_position_pins_the_live_point():
    statements = (
        js_page()
        + "state.devicePosition = {latitude: 35.5, longitude: 139.5};\n"
        + "saveDevicePosition();\n"
        + "const pin = state.searchPin;\n"
        + "const nameValue = byId('name').value;\n"
        + "state.devicePosition = null;\n"
        + "saveDevicePosition();\n"
        + "console.log(JSON.stringify({\n"
        + "  pin: pin, nameValue: nameValue, error: logLatest()}));"
    )
    result = run_app_js(statements)
    assert result["pin"] == {"name": "Device position",
                             "latitude": 35.5, "longitude": 139.5}
    assert result["nameValue"] == "Device position"
    assert result["error"] == "Set a location on the device first."


def test_destination_toggle_uses_and_clears_the_pin():
    statements = (
        js_page("'movement-dest': el(), 'movement-dest-button': el()")
        + "onDestinationToggle();\n"
        + "const withoutPin = state.runDestination;\n"
        + "const errorText = logLatest();\n"
        + "state.searchPin = {latitude: 35.5, longitude: 139.5};\n"
        + "onDestinationToggle();\n"
        + "const dest = state.runDestination;\n"
        + "const destText = byId('movement-dest').textContent;\n"
        + "const buttonText = byId('movement-dest-button').textContent;\n"
        + "onDestinationToggle();\n"
        + "console.log(JSON.stringify({\n"
        + "  withoutPin: withoutPin, errorText: errorText, dest: dest,\n"
        + "  destText: destText, buttonText: buttonText,\n"
        + "  cleared: state.runDestination,\n"
        + "  clearedText: byId('movement-dest').textContent}));"
    )
    result = run_app_js(statements)
    assert result["withoutPin"] is None
    assert result["errorText"] == "Pin a point first (search or click the map)."
    assert result["dest"] == {"latitude": 35.5, "longitude": 139.5}
    assert result["destText"] == "Destination: 35.5000, 139.5000"
    assert result["buttonText"] == "Clear destination"
    assert result["cleared"] is None
    assert result["clearedText"] == "No destination: free roam."


def test_pause_and_resume_flip_the_button_and_state():
    statements = (
        js_page("'movement-status': el(), 'movement-pause-button': el()")
        + "state.movementRunning = true;\n"
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  pause_movement_simulation: function () {\n"
        + "    calls.push('pause');\n"
        + "    return Promise.resolve({ok: true, data: {paused: true,\n"
        + "      running: true, current: {lat: 35.0, lon: 139.0},\n"
        + "      distance_m: 10, elapsed_s: 5, following_roads: true}});\n"
        + "  },\n"
        + "  resume_movement_simulation: function () {\n"
        + "    calls.push('resume');\n"
        + "    return Promise.resolve({ok: true, data: {paused: false,\n"
        + "      running: true, current: {lat: 35.0, lon: 139.0},\n"
        + "      distance_m: 10, elapsed_s: 5, following_roads: true}});\n"
        + "  }}};\n"
        + "toggleMovementSimulationPause();\n"
        + "setTimeout(function () {\n"
        + "  const paused = {flag: state.movementPaused,\n"
        + "    label: byId('movement-pause-button').textContent,\n"
        + "    line: byId('movement-status').textContent};\n"
        + "  toggleMovementSimulationPause();\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({calls: calls, paused: paused,\n"
        + "      resumed: {flag: state.movementPaused,\n"
        + "        label: byId('movement-pause-button').textContent,\n"
        + "        line: byId('movement-status').textContent}}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["calls"] == ["pause", "resume"]
    assert result["paused"]["flag"] is True
    assert result["paused"]["label"] == "Resume"
    assert result["paused"]["line"].startswith("Paused (following roads)")
    assert result["resumed"]["flag"] is False
    assert result["resumed"]["label"] == "Pause"
    assert result["resumed"]["line"].startswith("Running (following roads)")


def test_planned_route_line_tracks_and_clears():
    statements = (
        js_page()
        + "const lines = [];\n"
        + "const removed = [];\n"
        + "L.polyline = function (points, opts) {\n"
        + "  const line = {points: points.slice(), opts: opts,\n"
        + "    setLatLngs: function (pts) { line.points = pts.slice(); },\n"
        + "    addTo: function () { return line; }};\n"
        + "  lines.push(line);\n"
        + "  return line;\n"
        + "};\n"
        + "map.removeLayer = function (layer) { removed.push(layer); };\n"
        + "updatePlannedRoute({planned_path: [[35.0, 139.0], [35.001, 139.001]]});\n"
        + "const created = lines.length;\n"
        + "const opts = lines.length ? lines[0].opts : null;\n"
        + "updatePlannedRoute({planned_path: [[35.0, 139.0], [35.002, 139.002]]});\n"
        + "const updated = lines.length ? lines[0].points : [];\n"
        + "updatePlannedRoute({planned_path: []});\n"
        + "const cleared = {lines: lines.length, removed: removed.length,\n"
        + "  route: plannedRoute === null};\n"
        + "updatePlannedRoute({});\n"
        + "console.log(JSON.stringify({created: created, opts: opts,\n"
        + "  updated: updated, cleared: cleared, afterEmpty: lines.length}));"
    )
    result = run_app_js(statements)
    assert result["created"] == 1
    assert result["opts"]["className"] == "planned-route"
    assert result["updated"] == [[35.0, 139.0], [35.002, 139.002]]
    assert result["cleared"] == {"lines": 1, "removed": 1, "route": True}
    # An empty or missing path never creates a second polyline.
    assert result["afterEmpty"] == 1


def test_movement_simulation_speed_change_pushes_only_while_running():
    statements = (
        js_page("'movement-speed': el({value: '20'}),\n"
                "  'movement-status': el()")
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  set_movement_simulation_speed: function (speed) {\n"
        + "    calls.push(speed);\n"
        + "    return Promise.resolve({ok: true, data: {running: true,\n"
        + "      current: {lat: 35.0, lon: 139.0}, distance_m: 5,\n"
        + "      elapsed_s: 3, following_roads: false, paused: false}});\n"
        + "  }}};\n"
        + "onMovementSimulationSpeedChange();\n"
        + "const idleCalls = calls.length;\n"
        + "state.movementRunning = true;\n"
        + "onMovementSimulationSpeedChange();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({calls: calls, idleCalls: idleCalls}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    # Not running: the value is only remembered for the next run.
    assert result["idleCalls"] == 0
    assert result["calls"] == ["20"]


def test_sync_device_selection_recovers_the_highlight():
    statements = (
        js_page(TABLE_STUB)
        + DEVICE_MARKER_STUBS
        + "state.devices = [{name: 'd', udid: 'u1'}];\n"
        + "state.selectedUdid = 'u1';\n"
        + "state.locations = [" + LOC_ROW_A + "];\n"
        + "window.pywebview = {api: {\n"
        + "  device_position: function () {\n"
        + "    return Promise.resolve({ok: true,\n"
        + "      data: {latitude: 1, longitude: 2}});\n"
        + "  }}};\n"
        + "state.lastAppliedId = 'a';\n"
        + "syncDeviceSelection();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    highlight: state.lastAppliedId,\n"
        + "    devicePos: state.devicePosition}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    # The device position matches saved location 'a', so the highlight
    # comes back after a device switch, and the marker data loads.
    assert result["highlight"] == "a"
    assert result["devicePos"] == {"latitude": 1, "longitude": 2}


def test_section_one_controls_exist_without_speed_presets():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    for marker in ('id="movement-loop"', 'id="movement-dest-button"',
                   'id="movement-pause-button"', 'id="location-filter"',
                   'id="save-position"'):
        assert marker in html
    # Speed is a live number field; there are no preset buttons.
    assert "data-speed" not in html
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    assert ".leaflet-bar a" in css
    assert ".planned-route" in css
    log = (WEB_DIR / "log.html").read_text(encoding="utf-8")
    assert "prefers-color-scheme: light" in log
    assert 'id="autoscroll"' in log


# --- Section 2: movement controls, GPX import/export, routing endpoint ---

def test_movement_panel_has_the_new_controls():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="movement-natural"' in html
    assert 'id="movement-drift"' in html
    assert 'id="movement-routing-url"' in html
    assert 'id="movement-import-gpx"' in html
    assert 'id="movement-gpx-status"' in html
    assert 'id="gpx-file-input"' in html
    assert 'accept=".gpx,application/gpx+xml"' in html
    # Export starts disabled: there is no trail to save until a run
    # records device positions.
    assert 'id="movement-export-gpx" type="button" disabled' in html


def test_movement_controls_are_wired_in_init():
    js = read_app_js()
    wiring = js[js.index("function init()"):]
    assert (
        "byId('movement-natural').addEventListener('change'" in wiring
    )
    assert "byId('movement-drift').addEventListener('change'" in wiring
    assert (
        "byId('movement-routing-url').addEventListener('change', "
        "onRoutingUrlChange)" in wiring
    )
    assert (
        "byId('movement-import-gpx').addEventListener('click', "
        "onImportGpxClick)" in wiring
    )
    assert (
        "byId('gpx-file-input').addEventListener('change', onGpxFileChosen)"
        in wiring
    )
    assert (
        "byId('movement-export-gpx').addEventListener('click', "
        "onExportGpxClick)" in wiring
    )


def test_start_movement_simulation_sends_the_new_options():
    js = read_app_js()
    # The natural/drift flags and any imported GPX route travel with the
    # start call, after the destination and loop arguments.
    assert "loop, natural, drift, state.gpxPoints" in js
    assert "function onRoutingUrlChange" in js
    assert "function onImportGpxClick" in js
    assert "function onGpxFileChosen" in js
    assert "function onExportGpxClick" in js


def test_export_gpx_tracks_the_device_trail():
    js = read_app_js()
    # The export button is enabled only while the trail has points.
    assert "deviceTrailPoints.length === 0" in js
    # Preference round-trip covers the new controls.
    assert "movementNatural" in js
    assert "movementDrift" in js
    assert "routingUrl" in js


# Chunk 1 of the GPX and route polish: an imported route shows on the
# map before the run starts and can be dropped again, and a run can carry
# several waypoints, each drawn as a numbered marker.

MAP_FIXTURES = (
    "function classListSpy() {\n"
    "  const set = new Set(['hidden']);\n"
    "  return {add: function (c) { set.add(c); },\n"
    "    remove: function (c) { set.delete(c); },\n"
    "    toggle: function (c, on) {\n"
    "      if (on) { set.add(c); } else { set.delete(c); } },\n"
    "    contains: function (c) { return set.has(c); }};\n"
    "}\n"
    "const markers = [];\n"
    "const lines = [];\n"
    "const removed = [];\n"
    "const fitted = [];\n"
    "L.marker = function (latlng, opts) {\n"
    "  return {latlng: latlng, opts: opts, addTo: function () { return this; }};\n"
    "};\n"
    "L.divIcon = function (opts) { return opts; };\n"
    "L.latLngBounds = function (points) { return {points: points.slice()}; };\n"
    "L.polyline = function (points, opts) {\n"
    "  const line = {points: points.slice(), opts: opts,\n"
    "    setLatLngs: function (pts) { line.points = pts.slice(); },\n"
    "    addTo: function () { return line; }};\n"
    "  lines.push(line);\n"
    "  return line;\n"
    "};\n"
    "map.removeLayer = function (layer) { removed.push(layer); };\n"
    "map.fitBounds = function (bounds) { fitted.push(bounds.points); };\n"
    "waypointLayer = {clearLayers: function () { markers.length = 0; },\n"
    "  addLayer: function (m) { markers.push(m); }};\n"
)


def test_route_waypoints_draw_numbered_markers_and_a_preview_line():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "const destEl = el();\n"
        + "const destBtn = el();\n"
        + "const addBtn = el({classList: classListSpy()});\n"
        + "const clearBtn = el({classList: classListSpy()});\n"
        + "elements['movement-dest'] = destEl;\n"
        + "elements['movement-dest-button'] = destBtn;\n"
        + "elements['movement-add-waypoint-button'] = addBtn;\n"
        + "elements['movement-clear-dest-button'] = clearBtn;\n"
        + "state.searchPin = {name: null, latitude: 35.01, longitude: 139.01};\n"
        + "onAddWaypointClick();\n"
        + "const oneStop = {\n"
        + "  waypoints: state.runWaypoints,\n"
        + "  hint: destEl.textContent,\n"
        + "  markers: markers.length,\n"
        + "  preview: routePreview,\n"
        + "};\n"
        + "state.searchPin = {name: null, latitude: 35.02, longitude: 139.02};\n"
        + "onAddWaypointClick();\n"
        + "const twoStops = {\n"
        + "  waypoints: state.runWaypoints,\n"
        + "  destination: state.runDestination,\n"
        + "  hint: destEl.textContent,\n"
        + "  destButton: destBtn.textContent,\n"
        + "  addHidden: addBtn.classList.contains('hidden'),\n"
        + "  clearHidden: clearBtn.classList.contains('hidden'),\n"
        + "  markers: markers.map(function (m) {\n"
        + "    return {at: m.latlng, cls: m.opts.icon.className,\n"
        + "      label: m.opts.icon.html};\n"
        + "  }),\n"
        + "  preview: lines.length === 1 ? lines[0].points : null,\n"
        + "  previewClass: lines.length === 1 ? lines[0].opts.className : null,\n"
        + "};\n"
        + "clearRunRoute();\n"
        + "const cleared = {\n"
        + "  waypoints: state.runWaypoints,\n"
        + "  destination: state.runDestination,\n"
        + "  hint: destEl.textContent,\n"
        + "  destButton: destBtn.textContent,\n"
        + "  clearHidden: clearBtn.classList.contains('hidden'),\n"
        + "  markers: markers.length,\n"
        + "  preview: routePreview,\n"
        + "};\n"
        + "console.log(JSON.stringify({oneStop: oneStop, twoStops: twoStops,\n"
        + "  cleared: cleared}));"
    )
    result = run_app_js(statements)
    one = result["oneStop"]
    # A single stop stays a destination: no preview line yet, and the
    # route controls appear only once there is something to clear.
    assert one["waypoints"] == [{"latitude": 35.01, "longitude": 139.01}]
    assert one["hint"] == "Destination: 35.0100, 139.0100"
    assert one["markers"] == 1
    assert one["preview"] is None
    two = result["twoStops"]
    assert two["waypoints"] == [
        {"latitude": 35.01, "longitude": 139.01},
        {"latitude": 35.02, "longitude": 139.02},
    ]
    # The destination is the last stop of the route.
    assert two["destination"] == {"latitude": 35.02, "longitude": 139.02}
    assert two["hint"] == ("Waypoints: 35.0100, 139.0100 > "
                           "35.0200, 139.0200")
    assert two["destButton"] == "Clear destination"
    assert two["addHidden"] is False
    assert two["clearHidden"] is False
    # Each stop gets its own numbered marker, and a thin line joins them.
    assert two["markers"] == [
        {"at": [35.01, 139.01], "cls": "map-marker waypoint", "label": "1"},
        {"at": [35.02, 139.02], "cls": "map-marker waypoint", "label": "2"},
    ]
    assert two["preview"] == [[35.01, 139.01], [35.02, 139.02]]
    assert two["previewClass"] == "route-preview"
    cleared = result["cleared"]
    assert cleared == {
        "waypoints": [],
        "destination": None,
        "hint": "No destination: free roam.",
        "destButton": "Use pinned point as destination",
        "clearHidden": True,
        "markers": 0,
        "preview": None,
    }


def test_route_waypoints_need_a_pinned_point():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "onAddWaypointClick();\n"
        + "console.log(JSON.stringify({\n"
        + "  waypoints: state.runWaypoints,\n"
        + "  status: logLatest()}));"
    )
    result = run_app_js(statements)
    assert result["waypoints"] == []
    assert result["status"] == "Pin a point first (search or click the map)."


def test_gpx_route_previews_on_the_map_and_can_be_cleared():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "const clearBtn = el({classList: classListSpy()});\n"
        + "const gpxStatus = el();\n"
        + "elements['movement-clear-gpx'] = clearBtn;\n"
        + "elements['movement-gpx-status'] = gpxStatus;\n"
        + "previewGpxRoute([[35.0, 139.0], [35.001, 139.001]]);\n"
        + "clearBtn.classList.remove('hidden');\n"
        + "state.gpxPoints = [[35.0, 139.0], [35.001, 139.001]];\n"
        + "const previewed = {\n"
        + "  lines: lines.length,\n"
        + "  cls: lines.length === 1 ? lines[0].opts.className : null,\n"
        + "  fitted: fitted.length === 1 ? fitted[0] : null,\n"
        + "};\n"
        + "clearGpxRoute();\n"
        + "const cleared = {\n"
        + "  points: state.gpxPoints,\n"
        + "  hidden: clearBtn.classList.contains('hidden'),\n"
        + "  status: gpxStatus.textContent,\n"
        + "  route: plannedRoute === null,\n"
        + "  removed: removed.length,\n"
        + "};\n"
        + "console.log(JSON.stringify({previewed: previewed,\n"
        + "  cleared: cleared}));"
    )
    result = run_app_js(statements)
    previewed = result["previewed"]
    # The imported route draws at once and the map zooms to it.
    assert previewed["lines"] == 1
    assert previewed["cls"] == "planned-route"
    assert previewed["fitted"] == [[35.0, 139.0], [35.001, 139.001]]
    cleared = result["cleared"]
    assert cleared == {
        "points": None,
        "hidden": True,
        "status": "",
        "route": True,
        "removed": 1,
    }


def test_reached_waypoints_drop_off_while_the_run_moves():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "setRunWaypoints([{latitude: 35.001, longitude: 139.0},\n"
        + "  {latitude: 35.002, longitude: 139.001}]);\n"
        + "const before = state.runWaypoints.length;\n"
        + "syncRunWaypoints({waypoints: [{lat: 35.002, lon: 139.001}]});\n"
        + "const after = state.runWaypoints;\n"
        + "syncRunWaypoints({waypoints: []});\n"
        + "const finished = state.runWaypoints;\n"
        + "syncRunWaypoints({});\n"
        + "console.log(JSON.stringify({before: before, after: after,\n"
        + "  finished: finished, unchanged: state.runWaypoints}));"
    )
    result = run_app_js(statements)
    assert result["before"] == 2
    # The backend reports only the stops still ahead; the map follows.
    assert result["after"] == [{"latitude": 35.002, "longitude": 139.001}]
    assert result["finished"] == []
    # A status without the key leaves the route alone.
    assert result["unchanged"] == []


def test_reached_waypoints_keep_their_original_marker_numbers():
    # While a run walks toward stop N, the markers on the map keep the
    # stops' original 1-based route numbers: the first remaining marker
    # of a run at route_index 1 is #2, not #1.
    statements = (
        js_page()
        + MAP_FIXTURES
        + HANDLER_COLLECTOR
        + "L.marker = function (latlng, opts) {\n"
        + "  const marker = {latlng: latlng, opts: opts, popups: [],\n"
        + "    bindPopup: function (popup) { marker.popups.push(popup);\n"
        + "      return marker; },\n"
        + "    addTo: function () { return this; }};\n"
        + "  return marker;\n"
        + "};\n"
        + "const popupTitle = function (popup) {\n"
        + "  return popup.childNodes[0].childNodes[0].textContent;\n"
        + "};\n"
        + "const snapshot = function () {\n"
        + "  return {numbers: markers.map(function (m) {\n"
        + "    return m.opts.icon.html; }),\n"
        + "    titles: markers.map(function (m) {\n"
        + "      return popupTitle(m.popups[0]); })};\n"
        + "};\n"
        + "state.routeWaypoints = [{latitude: 35.01, longitude: 139.01},\n"
        + "  {latitude: 35.02, longitude: 139.02},\n"
        + "  {latitude: 35.03, longitude: 139.03}];\n"
        + "state.movementRunning = true;\n"
        + "state.routeIndex = 1;\n"
        + "state.runWaypoints = state.routeWaypoints.slice(1);\n"
        + "renderWaypointMarkers();\n"
        + "const first = snapshot();\n"
        + "state.routeIndex = 2;\n"
        + "state.runWaypoints = state.routeWaypoints.slice(2);\n"
        + "renderWaypointMarkers();\n"
        + "const last = snapshot();\n"
        + "state.routeIndex = -1;\n"
        + "state.runWaypoints = state.routeWaypoints.slice();\n"
        + "renderWaypointMarkers();\n"
        + "const looped = snapshot();\n"
        + "state.movementRunning = false;\n"
        + "state.routeWaypoints = [];\n"
        + "state.routeIndex = null;\n"
        + "state.runWaypoints = [];\n"
        + "renderWaypointMarkers();\n"
        + "console.log(JSON.stringify({first: first, last: last,\n"
        + "  looped: looped, stopped: markers.length}));"
    )
    result = run_app_js(statements)
    # Route index 1: the remaining stops are #2 and #3, on the map and in
    # their popups.
    assert result["first"]["numbers"] == ["2", "3"]
    assert result["first"]["titles"] == ["Waypoint #2", "Waypoint #3"]
    # Route index 2: only the last stop remains and it is #3.
    assert result["last"]["numbers"] == ["3"]
    assert result["last"]["titles"] == ["Waypoint #3"]
    # A loop back to the start (route_index -1) and the idle state both
    # number the markers from 1 again.
    assert result["looped"]["numbers"] == ["1", "2", "3"]
    assert result["stopped"] == 0


def test_status_progress_renumbers_the_markers_without_a_route_change():
    # A pure progress step (route_index 0 -> 1) must re-render the map
    # markers even when the remaining waypoint list is unchanged and
    # syncRunWaypoints short-circuits, so the markers cannot stay at 1, 2.
    statements = (
        js_page()
        + MAP_FIXTURES
        + HANDLER_COLLECTOR
        + "L.marker = function (latlng, opts) {\n"
        + "  const marker = {latlng: latlng, opts: opts, popups: [],\n"
        + "    bindPopup: function (popup) { marker.popups.push(popup);\n"
        + "      return marker; },\n"
        + "    addTo: function () { return this; }};\n"
        + "  return marker;\n"
        + "};\n"
        + "state.movementRunning = true;\n"
        + "state.routeWaypoints = [{latitude: 35.01, longitude: 139.01},\n"
        + "  {latitude: 35.02, longitude: 139.02},\n"
        + "  {latitude: 35.03, longitude: 139.03}];\n"
        + "state.runWaypoints = state.routeWaypoints.slice(1);\n"
        + "state.routeIndex = 0;\n"
        + "renderWaypointMarkers();\n"
        + "const before = markers.map(function (m) {\n"
        + "  return m.opts.icon.html; });\n"
        + "applyMovementSimulationStatus({\n"
        + "  running: true, route_index: 1,\n"
        + "  route_waypoints: state.routeWaypoints.map(function (p) {\n"
        + "    return {lat: p.latitude, lon: p.longitude}; }),\n"
        + "  waypoints: state.runWaypoints.map(function (p) {\n"
        + "    return {lat: p.latitude, lon: p.longitude}; })});\n"
        + "const after = markers.map(function (m) {\n"
        + "  return m.opts.icon.html; });\n"
        + "console.log(JSON.stringify({before: before, after: after}));"
    )
    result = run_app_js(statements)
    assert result["before"] == ["1", "2"]
    assert result["after"] == ["2", "3"]


def test_start_movement_simulation_sends_the_route_as_waypoints():
    statements = (
        js_page("'movement-speed': el({value: '10'}),\n"
                "  'movement-loop': el({checked: false}),\n"
                "  'movement-natural': el({checked: false}),\n"
                "  'movement-drift': el({checked: false})")
        + "const calls = [];\n"
        + "state.devices = [{name: 'iPhone', udid: 'UDID'}];\n"
        + "state.selectedUdid = 'UDID';\n"
        + "window.pywebview = {api: {start_movement_simulation: function () {\n"
        + "  calls.push(Array.prototype.slice.call(arguments));\n"
        + "  return Promise.resolve({ok: true, data: {running: false}});\n"
        + "  }}};\n"
        + "state.runWaypoints = [{latitude: 35.01, longitude: 139.01}];\n"
        + "startMovementSimulation();\n"
        + "state.runWaypoints = [{latitude: 35.01, longitude: 139.01},\n"
        + "  {latitude: 35.02, longitude: 139.02}];\n"
        + "startMovementSimulation();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({calls: calls}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    one, two = result["calls"]
    # One stop stays the plain destination arguments; several travel as
    # a waypoint list in the ninth position.
    assert one[2] == "35.01"
    assert one[3] == "139.01"
    assert one[8] is None
    assert two[2] is None
    assert two[3] is None
    assert two[8] == [[35.01, 139.01], [35.02, 139.02]]


def test_index_has_route_and_gpx_clear_controls():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="movement-clear-gpx"' in html
    assert 'id="movement-add-waypoint-button"' in html
    assert 'id="movement-clear-dest-button"' in html
    assert ">Clear GPX<" in html
    assert ">Add waypoint<" in html
    assert ">Clear route<" in html


def test_style_has_waypoint_marker_and_route_preview_rules():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    assert ".map-marker.waypoint {" in css
    assert ".route-preview {" in css


# --- Section 3: saved locations import/export ---

def test_index_has_locations_header_with_import_and_export():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'class="locations-header"' in html
    assert '<h2 class="panel-title">Saved locations</h2>' in html
    assert 'id="import-locations"' in html
    # Export starts disabled: the library is empty until a location
    # is saved or imported.
    assert 'id="export-locations" type="button" disabled' in html
    assert html.index('id="import-locations"') < html.index('id="export-locations"')
    assert 'id="locations-file-input"' in html
    assert 'accept=".json,application/json"' in html
    assert 'class="hidden"' in html


def test_style_has_locations_header_rules():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    assert ".locations-header {" in css
    assert ".locations-header-actions {" in css


def test_locations_controls_are_wired_in_init():
    js = read_app_js()
    wiring = js[js.index("function init()"):]
    assert (
        "byId('import-locations').addEventListener('click', "
        "onImportLocationsClick)" in wiring
    )
    assert (
        "byId('locations-file-input').addEventListener('change', "
        "onLocationsFileChosen)" in wiring
    )
    assert (
        "byId('export-locations').addEventListener('click', "
        "onExportLocationsClick)" in wiring
    )


def test_export_locations_button_needs_saved_locations():
    statements = (
        js_page()
        + "const btn = {id: 'export-locations', dataset: {},\n"
        + "  disabled: true};\n"
        + "document.querySelectorAll = function () { return [btn]; };\n"
        + "state.locations = [];\n"
        + "updateActionState();\n"
        + "const empty = btn.disabled;\n"
        + "state.locations = [{id: 'a', name: 'A', latitude: 1,\n"
        + "  longitude: 2}];\n"
        + "updateActionState();\n"
        + "const withRows = btn.disabled;\n"
        + "state.busy = true;\n"
        + "updateActionState();\n"
        + "const busy = btn.disabled;\n"
        + "console.log(JSON.stringify({\n"
        + "  empty: empty, withRows: withRows, busy: busy}));"
    )
    result = run_app_js(statements)
    assert result == {"empty": True, "withRows": False, "busy": True}


def test_locations_import_reports_counts_and_reloads():
    statements = (
        js_page("'locations-file-input': el({\n"
                "  files: [{name: 'locations.json'}], value: 'stale'})")
        + "global.FileReader = function () {\n"
        + "  this.readAsText = function () {\n"
        + "    this.result = '[{\"name\": \"Dublin\", \"latitude\": 53.3, "
        "\"longitude\": -6.3}]';\n"
        + "    this.onload();\n"
        + "  };\n"
        + "};\n"
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  import_locations: function (text) {\n"
        + "    calls.push(text);\n"
        + "    return Promise.resolve({ok: true, data: {\n"
        + "      added: 2, skipped: 1}});\n"
        + "  },\n"
        + "  list_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  }}};\n"
        + "onLocationsFileChosen();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    calls: calls, status: logLatest(),\n"
        + "    cleared: byId('locations-file-input').value}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["calls"] == [
        '[{"name": "Dublin", "latitude": 53.3, "longitude": -6.3}]'
    ]
    assert result["status"] == "Imported 2 location(s), skipped 1 duplicate(s)."
    assert result["cleared"] == ""


def test_locations_import_reports_the_plain_count_without_duplicates():
    statements = (
        js_page("'locations-file-input': el({files: [{name: 'l.json'}]})")
        + "global.FileReader = function () {\n"
        + "  this.readAsText = function () {\n"
        + "    this.result = '[]';\n"
        + "    this.onload();\n"
        + "  };\n"
        + "};\n"
        + "window.pywebview = {api: {\n"
        + "  import_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: {\n"
        + "      added: 3, skipped: 0}});\n"
        + "  },\n"
        + "  list_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  }}};\n"
        + "onLocationsFileChosen();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["status"] == "Imported 3 location(s)."


def test_locations_import_reports_a_backend_failure():
    statements = (
        js_page("'locations-file-input': el({files: [{name: 'l.json'}]})")
        + "global.FileReader = function () {\n"
        + "  this.readAsText = function () {\n"
        + "    this.result = 'not json';\n"
        + "    this.onload();\n"
        + "  };\n"
        + "};\n"
        + "window.pywebview = {api: {\n"
        + "  import_locations: function () {\n"
        + "    return Promise.resolve({ok: false, error: 'bad JSON'});\n"
        + "  }}};\n"
        + "onLocationsFileChosen();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["status"] == "Import failed: bad JSON"


def test_locations_export_logs_the_saved_path():
    statements = (
        js_page()
        + "window.pywebview = {api: {export_locations: function () {\n"
        + "  return Promise.resolve({ok: true, data: {\n"
        + "    path: '/tmp/locations.json', count: 3}});\n"
        + "}}};\n"
        + "onExportLocationsClick();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["status"] == "Locations exported: /tmp/locations.json"


# --- Section 4: server-side pagination ----------------------------------

# The pager fixtures. The query stub serves a 57-row library: 3 pages at
# 25 rows, 2 pages at 50. list_locations returns one pin so the map can
# hold the full list while the table shows one page.

PAGER_ELEMENTS = (
    "'location-pager': el(), 'page-info': el(),\n"
    "  'page-prev': el(), 'page-next': el(), 'page-size': el(),\n"
    "  'location-filter': el()"
)

QUERY_API_STUB = (
    "const queries = [];\n"
    "let mapListCalls = 0;\n"
    "window.pywebview = {api: {\n"
    "  query_locations: function (filter, sortKey, ascending, page, size) {\n"
    "    queries.push([filter, sortKey, ascending, page, size]);\n"
    "    const total = 57;\n"
    "    const pages = Math.ceil(total / size);\n"
    "    const current = Math.min(Math.max(1, page), pages);\n"
    "    const items = [];\n"
    "    for (let i = 0;\n"
    "         i < Math.min(size, total - (current - 1) * size); i += 1) {\n"
    "      items.push({id: 'loc-' + ((current - 1) * size + i),\n"
    "        name: 'Place ' + i, latitude: 35.0, longitude: 139.0,\n"
    "        utc_offset_minutes: 0, timezone: 'Asia/Tokyo'});\n"
    "    }\n"
    "    return Promise.resolve({ok: true, data: {\n"
    "      items: items, total: total, page: current,\n"
    "      page_size: size, total_pages: pages}});\n"
    "  },\n"
    "  list_locations: function () {\n"
    "    mapListCalls += 1;\n"
    "    return Promise.resolve({ok: true, data: [\n"
    "      {id: 'loc-0', name: 'Place 0', latitude: 35.0, longitude: 139.0,\n"
    "        utc_offset_minutes: 0, timezone: 'Asia/Tokyo'}]});\n"
    "  }}};\n"
)

# Non-empty pages make renderMarkers bind popups and fitToMarkers build
# bounds, which the base stubs do not provide.
QUERY_MAP_STUBS = (
    "const pinCount = {n: 0};\n"
    "L.circleMarker = function (latlng) {\n"
    "  return {latlng: latlng, bindPopup: function () { return this; }};\n"
    "};\n"
    "L.latLngBounds = function (points) { return {points: points}; };\n"
    "map.fitBounds = function () {};\n"
    "markerLayer = {clearLayers: function () { pinCount.n = 0; },\n"
    "  addLayer: function () { pinCount.n += 1; }};\n"
)


def test_reload_queries_one_page_and_fills_the_pager():
    statements = (
        js_page(PAGER_ELEMENTS)
        + QUERY_API_STUB
        + QUERY_MAP_STUBS
        + "reloadLocations();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    queries: queries,\n"
        + "    mapListCalls: mapListCalls,\n"
        + "    rows: state.locations.length,\n"
        + "    pins: state.mapLocations.length,\n"
        + "    pinMarkers: pinCount.n,\n"
        + "    total: state.totalLocations, page: state.page,\n"
        + "    size: state.pageSize, pages: state.totalPages,\n"
        + "    info: byId('page-info').textContent,\n"
        + "    prev: byId('page-prev').disabled,\n"
        + "    next: byId('page-next').disabled}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["queries"] == [["", None, True, 1, 25]]
    assert result["mapListCalls"] == 1
    assert result["rows"] == 25
    # The map holds every saved pin, even the ones off the current page.
    assert result["pins"] == 1
    assert result["pinMarkers"] == 1
    assert result["total"] == 57
    assert result["page"] == 1
    assert result["size"] == 25
    assert result["pages"] == 3
    assert result["info"] == "Page 1 of 3 (57)"
    assert result["prev"] is True
    assert result["next"] is False


def test_page_next_and_prev_reload_the_queried_page():
    statements = (
        js_page(PAGER_ELEMENTS)
        + QUERY_API_STUB
        + QUERY_MAP_STUBS
        + "reloadLocations();\n"
        + "setTimeout(function () {\n"
        + "  onPageNextClick();\n"
        + "  setTimeout(function () {\n"
        + "    onPageNextClick();\n"
        + "    setTimeout(function () {\n"
        + "      // Past the last page: the click must not query again.\n"
        + "      onPageNextClick();\n"
        + "      setTimeout(function () {\n"
        + "        onPagePrevClick();\n"
        + "        setTimeout(function () {\n"
        + "          console.log(JSON.stringify({\n"
        + "            pages: queries.map(function (q) { return q[3]; }),\n"
        + "            page: state.page,\n"
        + "            info: byId('page-info').textContent,\n"
        + "            prev: byId('page-prev').disabled,\n"
        + "            next: byId('page-next').disabled}));\n"
        + "        }, 0);\n"
        + "      }, 0);\n"
        + "    }, 0);\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["pages"] == [1, 2, 3, 2]
    assert result["page"] == 2
    assert result["info"] == "Page 2 of 3 (57)"
    assert result["prev"] is False
    assert result["next"] is False


def test_page_size_change_resets_to_page_one():
    statements = (
        js_page(PAGER_ELEMENTS)
        + QUERY_API_STUB
        + QUERY_MAP_STUBS
        + "state.page = 2;\n"
        + "byId('page-size').value = '50';\n"
        + "onPageSizeChange();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    calls: queries.map(function (q) { return [q[3], q[4]]; }),\n"
        + "    size: state.pageSize, page: state.page,\n"
        + "    info: byId('page-info').textContent}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["calls"] == [[1, 50]]
    assert result["size"] == 50
    assert result["page"] == 1
    assert result["info"] == "Page 1 of 2 (57)"


def test_filter_and_sort_query_from_the_first_page():
    statements = (
        js_page(PAGER_ELEMENTS)
        + QUERY_API_STUB
        + QUERY_MAP_STUBS
        + "FILTER_DEBOUNCE_MS = 0;\n"
        + "state.page = 3;\n"
        + "byId('location-filter').value = 'tokyo';\n"
        + "onLocationFilterInput();\n"
        + "setTimeout(function () {\n"
        + "  toggleSort('name');\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({\n"
        + "      queries: queries, page: state.page,\n"
        + "      filter: state.filterText}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["queries"] == [
        ["tokyo", None, True, 1, 25],
        ["tokyo", "name", True, 1, 25],
    ]
    assert result["page"] == 1
    assert result["filter"] == "tokyo"


def test_view_only_reloads_skip_the_full_map_list():
    # The map's full pin list is fetched once; sorting, filtering and
    # paging only change the visible page, so they must not re-list,
    # while a plain reload still refreshes the map locations.
    statements = (
        js_page(PAGER_ELEMENTS)
        + QUERY_API_STUB
        + QUERY_MAP_STUBS
        + "FILTER_DEBOUNCE_MS = 0;\n"
        + "reloadLocations();\n"
        + "setTimeout(function () {\n"
        + "  const afterLoad = mapListCalls;\n"
        + "  onPageNextClick();\n"
        + "  setTimeout(function () {\n"
        + "    onPagePrevClick();\n"
        + "    setTimeout(function () {\n"
        + "      byId('page-size').value = '50';\n"
        + "      onPageSizeChange();\n"
        + "      setTimeout(function () {\n"
        + "        toggleSort('name');\n"
        + "        setTimeout(function () {\n"
        + "          byId('location-filter').value = 'tokyo';\n"
        + "          onLocationFilterInput();\n"
        + "          setTimeout(function () {\n"
        + "            const afterViewOnly = mapListCalls;\n"
        + "            reloadLocations();\n"
        + "            setTimeout(function () {\n"
        + "              console.log(JSON.stringify({\n"
        + "                afterLoad: afterLoad,\n"
        + "                afterViewOnly: afterViewOnly,\n"
        + "                afterPlainReload: mapListCalls}));\n"
        + "            }, 0);\n"
        + "          }, 0);\n"
        + "        }, 0);\n"
        + "      }, 0);\n"
        + "    }, 0);\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["afterLoad"] == 1
    assert result["afterViewOnly"] == 1
    assert result["afterPlainReload"] == 2


def test_pager_hides_when_empty_and_respects_busy():
    statements = (
        js_page(PAGER_ELEMENTS)
        + "const pagerEvents = [];\n"
        + "elements['location-pager'] = el({classList: {\n"
        + "  add: function (c) { pagerEvents.push('+' + c); },\n"
        + "  remove: function (c) { pagerEvents.push('-' + c); },\n"
        + "  toggle: function (c, on) {\n"
        + "    pagerEvents.push((on ? '+' : '-') + c); },\n"
        + "  contains: function () { return false; }}});\n"
        + "state.totalLocations = 0;\n"
        + "renderPager();\n"
        + "const hiddenWhenEmpty = pagerEvents.slice();\n"
        + "state.totalLocations = 57;\n"
        + "state.totalPages = 3;\n"
        + "state.page = 3;\n"
        + "renderPager();\n"
        + "const lastPage = {\n"
        + "  info: byId('page-info').textContent,\n"
        + "  prev: byId('page-prev').disabled,\n"
        + "  next: byId('page-next').disabled};\n"
        + "state.busy = true;\n"
        + "renderPager();\n"
        + "const busy = {\n"
        + "  prev: byId('page-prev').disabled,\n"
        + "  next: byId('page-next').disabled};\n"
        + "console.log(JSON.stringify({\n"
        + "  hiddenWhenEmpty: hiddenWhenEmpty, lastPage: lastPage,\n"
        + "  busy: busy}));"
    )
    result = run_app_js(statements)
    assert result["hiddenWhenEmpty"] == ["+hidden"]
    assert result["lastPage"] == {
        "info": "Page 3 of 3 (57)", "prev": False, "next": True}
    assert result["busy"] == {"prev": True, "next": True}


def test_export_needs_locations_on_the_page_or_in_the_store():
    statements = (
        js_page()
        + "const btn = {id: 'export-locations', dataset: {},\n"
        + "  disabled: true};\n"
        + "document.querySelectorAll = function () { return [btn]; };\n"
        + "state.locations = [];\n"
        + "state.totalLocations = 0;\n"
        + "updateActionState();\n"
        + "const empty = btn.disabled;\n"
        + "state.totalLocations = 57;\n"
        + "updateActionState();\n"
        + "const offPage = btn.disabled;\n"
        + "state.busy = true;\n"
        + "updateActionState();\n"
        + "const busy = btn.disabled;\n"
        + "console.log(JSON.stringify({\n"
        + "  empty: empty, offPage: offPage, busy: busy}));"
    )
    result = run_app_js(statements)
    assert result == {"empty": True, "offPage": False, "busy": True}


def test_empty_table_message_distinguishes_filter_from_empty_store():
    statements = (
        js_page()
        + "state.filterText = 'tokyo';\n"
        + "state.locations = [];\n"
        + "renderLocations();\n"
        + "const filtered = byId('no-locations').textContent;\n"
        + "state.filterText = '';\n"
        + "renderLocations();\n"
        + "const plain = byId('no-locations').textContent;\n"
        + "console.log(JSON.stringify({\n"
        + "  filtered: filtered, plain: plain}));"
    )
    result = run_app_js(statements)
    assert result == {
        "filtered": "No matching locations.",
        "plain": "No saved locations yet. Add one on the left.",
    }


def test_page_size_preference_is_validated_on_load():
    statements = (
        js_page(PAGER_ELEMENTS)
        + "global.localStorage = {\n"
        + "  data: {},\n"
        + "  getItem: function (key) {\n"
        + "    return Object.prototype.hasOwnProperty.call(this.data, key)\n"
        + "      ? this.data[key] : null; },\n"
        + "  setItem: function (key, value) { this.data[key] = value; }};\n"
        + "localStorage.setItem('set-geo-loc-prefs',\n"
        + "  JSON.stringify({pageSize: 50}));\n"
        + "applyPrefs();\n"
        + "const applied = [state.pageSize, byId('page-size').value];\n"
        + "localStorage.setItem('set-geo-loc-prefs',\n"
        + "  JSON.stringify({pageSize: 33}));\n"
        + "applyPrefs();\n"
        + "const invalid = [state.pageSize, byId('page-size').value];\n"
        + "console.log(JSON.stringify({applied: applied, invalid: invalid}));"
    )
    result = run_app_js(statements)
    assert result["applied"] == [50, "50"]
    # An unsupported size is ignored: the last valid choice stands.
    assert result["invalid"] == [50, "50"]


def test_without_query_locations_the_table_lists_and_pager_shows_one_page():
    # A stub without query_locations (minimal harness / older backend)
    # still loads the whole list and shows a single-page pager.
    statements = (
        js_page(TABLE_STUB + ",\n  'location-filter': el(),\n  "
        + PAGER_ELEMENTS)
        + QUERY_MAP_STUBS
        + "window.pywebview = {api: {list_locations: function () {\n"
        + "  return Promise.resolve({ok: true, data: [" + LOC_ROW_A + ",\n"
        + "  " + LOC_ROW_B + "]});\n"
        + "}}};\n"
        + "reloadLocations();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    rows: state.locations.length,\n"
        + "    total: state.totalLocations, pages: state.totalPages,\n"
        + "    page: state.page, pins: state.mapLocations.length,\n"
        + "    info: byId('page-info').textContent,\n"
        + "    prev: byId('page-prev').disabled,\n"
        + "    next: byId('page-next').disabled}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["rows"] == 2
    assert result["total"] == 2
    assert result["pages"] == 1
    assert result["page"] == 1
    assert result["pins"] == 2
    assert result["info"] == "Page 1 of 1 (2)"
    assert result["prev"] is True
    assert result["next"] is True


# The device scan can block for seconds in the live-connection probe, so
# startup must not chain the locations load after it: the table and map
# come up immediately, and only the device list waits.

def test_startup_loads_locations_before_the_device_scan_finishes():
    statements = (
        js_page(TABLE_STUB + ",\n  'location-filter': el(),\n  "
                + PAGER_ELEMENTS)
        + QUERY_MAP_STUBS
        # initMap needs the full Leaflet API, which this harness does not
        # stub: the map is irrelevant to the startup ordering under test.
        + "initMap = function () {};\n"
        + "global.setInterval = function () { return 0; };\n"
        + "global.clearInterval = function () {};\n"
        + "let resolveDevices;\n"
        + "const listCalls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  list_locations: function () {\n"
        + "    listCalls.push('list_locations');\n"
        + "    return Promise.resolve({ok: true, data: [" + LOC_ROW_A + "]});\n"
        + "  },\n"
        + "  list_devices: function () {\n"
        + "    return new Promise(function (resolve) {\n"
        + "      resolveDevices = resolve;\n"
        + "    });\n"
        + "  },\n"
        + "  device_position: function () {\n"
        + "    return Promise.resolve({ok: true, data: null});\n"
        + "  }}};\n"
        + "init();\n"
        + "setTimeout(function () {\n"
        + "  const beforeResolve = {\n"
        + "    listCalls: listCalls.slice(),\n"
        + "    rows: byId('location-table').rows.length,\n"
        + "    busy: state.busy,\n"
        + "    devicesPending: typeof resolveDevices === 'function'};\n"
        + "  resolveDevices({ok: true, data: []});\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({beforeResolve: beforeResolve,\n"
        + "      deviceStatus: logLatest()}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    before = result["beforeResolve"]
    assert before["devicesPending"] is True
    assert before["listCalls"] == ["list_locations"]
    assert before["rows"] == 1
    # The slow scan must not freeze the UI: no busy state while pending.
    assert before["busy"] is False
    # The result status still reports the finished scan.
    assert result["deviceStatus"] == (
        "No devices found. Connect an iPhone and press Refresh.")


# Startup must announce the scan while it is still pending: the live
# connection probe can take seconds, and the log panel is the app's only
# channel to say what it is doing.

def test_startup_announces_the_device_scan_before_it_finishes():
    statements = (
        js_page(TABLE_STUB + ",\n  " + PAGER_ELEMENTS)
        + QUERY_MAP_STUBS
        + "initMap = function () {};\n"
        + "global.setInterval = function () { return 0; };\n"
        + "global.clearInterval = function () {};\n"
        + "let resolveDevices;\n"
        + "window.pywebview = {api: {\n"
        + "  list_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: [" + LOC_ROW_A + "]});\n"
        + "  },\n"
        + "  list_devices: function () {\n"
        + "    return new Promise(function (resolve) {\n"
        + "      resolveDevices = resolve;\n"
        + "    });\n"
        + "  },\n"
        + "  device_position: function () {\n"
        + "    return Promise.resolve({ok: true, data: null});\n"
        + "  }}};\n"
        + "init();\n"
        + "setTimeout(function () {\n"
        + "  const pending = logLatest();\n"
        + "  resolveDevices({ok: true, data: []});\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({pending: pending,\n"
        + "      finished: logLatest()}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    # Before the scan resolves the panel announces the wait...
    assert result["pending"] == "Looking for devices..."
    # ...and the finished scan replaces it with the result.
    assert result["finished"] == (
        "No devices found. Connect an iPhone and press Refresh.")


# Startup runs the scan bare, without runBusy, so nothing else refreshes
# the action state when the scan finishes. The scan itself must: a device
# found at startup has to enable the device-scoped buttons, or the UI
# stays frozen even though the locations load is no longer blocked.

def test_startup_enables_device_buttons_after_the_device_scan():
    statements = (
        js_page(TABLE_STUB + ",\n  'location-filter': el(),\n  "
                + PAGER_ELEMENTS)
        + QUERY_MAP_STUBS
        + "initMap = function () {};\n"
        + "global.setInterval = function () { return 0; };\n"
        + "global.clearInterval = function () {};\n"
        # updateActionState only sees what querySelectorAll returns: a
        # single device-scoped button stands in for the real page.
        + "const deviceButton = el({id: 'clear-location',\n"
        + "  dataset: {needsDevice: 'true'}});\n"
        + "document.querySelectorAll = function () {"
        + " return [deviceButton]; };\n"
        + "let resolveDevices;\n"
        + "const listCalls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  list_locations: function () {\n"
        + "    listCalls.push('list_locations');\n"
        + "    return Promise.resolve({ok: true, data: [" + LOC_ROW_A + "]});\n"
        + "  },\n"
        + "  list_devices: function () {\n"
        + "    return new Promise(function (resolve) {\n"
        + "      resolveDevices = resolve;\n"
        + "    });\n"
        + "  },\n"
        + "  device_position: function () {\n"
        + "    return Promise.resolve({ok: true, data: null});\n"
        + "  }}};\n"
        + "init();\n"
        + "setTimeout(function () {\n"
        + "  const beforeScan = {\n"
        + "    disabled: deviceButton.disabled,\n"
        + "    selectedUdid: state.selectedUdid,\n"
        + "    listCalls: listCalls.slice()};\n"
        + "  resolveDevices({ok: true, data: [\n"
        + "    {udid: 'U1', name: 'iPhone', boot_state: 'booted',\n"
        + "      connection_state: 'connected'}]});\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({beforeScan: beforeScan,\n"
        + "      afterScan: {disabled: deviceButton.disabled,\n"
        + "        selectedUdid: state.selectedUdid,\n"
        + "        status: logLatest()}}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    before = result["beforeScan"]
    after = result["afterScan"]
    # The locations load already ran while the scan was still pending.
    assert before["listCalls"] == ["list_locations"]
    # No device is selected yet, so its button stays disabled.
    assert before["disabled"] is True
    # The scan found a device: it becomes the selection and its buttons
    # must enable without a user-pressed Refresh.
    assert after["selectedUdid"] == "U1"
    assert after["disabled"] is False
    # The finished scan still reports its result in the log.
    assert after["status"] == "1 device(s) found."


# The scan's error branch is the only feedback when list_devices fails.

def test_scan_devices_reports_a_failed_scan_in_the_log():
    statements = (
        js_page()
        + "window.pywebview = {api: {list_devices: function () {\n"
        + "  return Promise.resolve({ok: false, error: 'boom'});\n"
        + "}}};\n"
        + "scanDevices().then(function () {\n"
        + "  console.log(JSON.stringify({status: logLatest()}));\n"
        + "});"
    )
    result = run_app_js(statements)
    assert result["status"] == "Could not list devices: boom"


def test_index_has_the_locations_pager():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="location-pager" class="pager hidden"' in html
    assert 'id="page-prev" type="button">Prev</button>' in html
    assert 'id="page-next" type="button">Next</button>' in html
    assert 'id="page-info" class="pager-info"' in html
    assert 'id="page-size"' in html
    for size in ("10", "25", "50", "100"):
        assert f'<option value="{size}"' in html
    assert '<option value="25" selected>' in html
    # The pager sits below the table and the empty-state message.
    assert html.index('class="table-scroll"') < html.index('id="location-pager"')
    assert html.index('id="no-locations"') < html.index('id="location-pager"')


def test_style_has_locations_pager_rules():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    assert ".pager {" in css
    assert ".pager-info {" in css
    assert ".pager-size-label {" in css
    # The page-size picker keeps its compact width against the global
    # select rule (width: 100%).
    assert "#page-size {" in css
    assert "width: auto;" in css


def test_pager_controls_are_wired_in_init():
    js = read_app_js()
    wiring = js[js.index("function init()"):]
    assert "byId('location-filter').addEventListener('input', " \
        "onLocationFilterInput)" in wiring
    assert "byId('page-prev').addEventListener('click', onPagePrevClick)" \
        in wiring
    assert "byId('page-next').addEventListener('click', onPageNextClick)" \
        in wiring
    assert "byId('page-size').addEventListener('change', onPageSizeChange)" \
        in wiring


def test_local_time_header_is_sortable_and_persisted():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert (
        '<th class="col-clock"><button type="button" class="sort-header" '
        'data-sort="local_time">Local time</button></th>'
    ) in html

    statements = (
        js_page(PAGER_ELEMENTS)
        + QUERY_API_STUB
        + QUERY_MAP_STUBS
        + "global.localStorage = {\n"
        + "  data: {},\n"
        + "  getItem: function (key) {\n"
        + "    return Object.prototype.hasOwnProperty.call(this.data, key)\n"
        + "      ? this.data[key] : null; },\n"
        + "  setItem: function (key, value) { this.data[key] = value; }};\n"
        + "localStorage.setItem('set-geo-loc-prefs',\n"
        + "  JSON.stringify({sortKey: 'local_time', sortAscending: false}));\n"
        + "applyPrefs();\n"
        + "const restored = [state.sortKey, state.sortAscending];\n"
        + "state.page = 2;\n"
        + "toggleSort('local_time');\n"
        + "state.locations = [\n"
        + "  {id: '1', name: 'Ocean', utc_offset_minutes: null},\n"
        + "  {id: '2', name: 'Tokyo', utc_offset_minutes: 540},\n"
        + "  {id: '3', name: 'New York', utc_offset_minutes: -300},\n"
        + "  {id: '4', name: 'Dublin', utc_offset_minutes: 0},\n"
        + "];\n"
        + "state.sortKey = 'local_time';\n"
        + "state.sortAscending = true;\n"
        + "const asc = sortedLocations().map(function (l) { return l.name; });\n"
        + "state.sortAscending = false;\n"
        + "const desc = sortedLocations().map(function (l) { return l.name; });\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    restored: restored, queries: queries, asc: asc, desc: desc}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["restored"] == ["local_time", False]
    assert result["queries"] == [["", "local_time", True, 1, 25]]
    assert result["asc"] == ["New York", "Dublin", "Tokyo", "Ocean"]
    assert result["desc"] == ["Tokyo", "Dublin", "New York", "Ocean"]


def test_paging_scrolls_table_back_to_top_after_refresh():
    statements = (
        js_page(PAGER_ELEMENTS)
        + QUERY_API_STUB
        + QUERY_MAP_STUBS
        + "const scroller = {scrollTop: 320};\n"
        + "document.querySelector = function (sel) {\n"
        + "  return sel === '.table-scroll' ? scroller : null; };\n"
        + "state.page = 1;\n"
        + "state.totalPages = 3;\n"
        + "reloadLocations();\n"
        + "setTimeout(function () {\n"
        + "  const afterPlainReload = scroller.scrollTop;\n"
        + "  onPageNextClick();\n"
        + "  setTimeout(function () {\n"
        + "    const afterNext = scroller.scrollTop;\n"
        + "    scroller.scrollTop = 240;\n"
        + "    onPagePrevClick();\n"
        + "    setTimeout(function () {\n"
        + "      const afterPrev = scroller.scrollTop;\n"
        + "      scroller.scrollTop = 180;\n"
        + "      byId('page-size').value = '50';\n"
        + "      onPageSizeChange();\n"
        + "      setTimeout(function () {\n"
        + "        console.log(JSON.stringify({\n"
        + "          afterPlainReload: afterPlainReload,\n"
        + "          afterNext: afterNext,\n"
        + "          afterPrev: afterPrev,\n"
        + "          afterPageSize: scroller.scrollTop}));\n"
        + "      }, 0);\n"
        + "    }, 0);\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["afterPlainReload"] == 320
    assert result["afterNext"] == 0
    assert result["afterPrev"] == 0
    assert result["afterPageSize"] == 0


# --- Chunk 2B: saved routes, route building, waypoint editing ----------


def test_index_has_saved_routes_controls():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert (
        'id="movement-reverse-route" type="button" class="hidden">'
        'Reverse route</button>'
    ) in html
    assert (
        'id="movement-save-route" type="button" disabled>Save route</button>'
    ) in html
    assert '<form id="route-name-form" class="hidden">' in html
    assert 'id="route-name-input" type="text" placeholder="Route name"' in html
    assert (
        'id="route-name-submit" type="submit" class="primary">Save</button>'
    ) in html
    assert 'id="route-name-cancel" type="button">Cancel</button>' in html
    assert (
        '<label class="field-label" for="saved-route-select">'
        'Saved routes</label>'
    ) in html
    assert '<select id="saved-route-select" disabled></select>' in html
    assert 'id="saved-route-load" type="button" disabled>Load</button>' in html
    assert (
        'id="saved-route-rename" type="button" disabled>Rename</button>'
    ) in html
    assert (
        'id="saved-route-delete" type="button" disabled>Delete</button>'
    ) in html
    # The route actions sit right after the add-waypoint / clear-route row.
    assert html.index('id="movement-add-waypoint-button"') < html.index(
        'id="movement-reverse-route"')
    assert html.index('id="movement-reverse-route"') < html.index(
        'id="saved-route-select"')


def test_saved_routes_controls_are_wired_in_init():
    js = read_app_js()
    wiring = re.sub(r"\s+", " ", js[js.index("function init()"):])
    assert (
        "byId('movement-reverse-route').addEventListener('click', "
        "onReverseRouteClick)" in wiring
    )
    assert (
        "byId('movement-save-route').addEventListener('click', "
        "onSaveRouteClick)" in wiring
    )
    assert (
        "byId('route-name-form').addEventListener('submit', "
        "onRouteNameSubmit)" in wiring
    )
    assert (
        "byId('route-name-cancel').addEventListener('click', "
        "cancelRouteForm)" in wiring
    )
    assert (
        "byId('saved-route-select').addEventListener('change', "
        "updateActionState)" in wiring
    )
    assert (
        "byId('saved-route-load').addEventListener('click', "
        "onLoadRouteClick)" in wiring
    )
    assert (
        "byId('saved-route-rename').addEventListener('click', "
        "onRenameRouteClick)" in wiring
    )
    assert (
        "byId('saved-route-delete').addEventListener('click', "
        "onDeleteRouteClick)" in wiring
    )
    # Startup loads the routes, and Escape cancels the inline form too.
    assert "reloadRoutes();" in wiring
    assert "cancelRouteForm();" in wiring


def test_style_has_popup_action_rules():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    assert ".popup-actions {" in css
    assert ".popup-actions button {" in css


# The saved-routes dropdown is built from state.routes; an empty store
# shows a single disabled placeholder, and a reload keeps the chosen
# route when it still exists.

def test_reload_routes_renders_options_and_preserves_selection():
    statements = (
        js_page()
        + "const select = el({value: ''});\n"
        + "Object.defineProperty(select, 'textContent', {\n"
        + "  get: function () { return ''; },\n"
        + "  set: function () { select.childNodes.length = 0; }});\n"
        + "select.appendChild = function (option) {\n"
        + "  select.childNodes.push(option); };\n"
        + "elements['saved-route-select'] = select;\n"
        + "let routesResult = {ok: true, data: [\n"
        + "  {id: 'r1', name: 'Loop', waypoints: [[1,2],[3,4],[5,6]]},\n"
        + "  {id: 'r2', name: 'Line', waypoints: [[7,8],[9,10]]}]};\n"
        + "window.pywebview = {api: {list_routes: function () {\n"
        + "  return Promise.resolve(routesResult); }}};\n"
        + "reloadRoutes();\n"
        + "setTimeout(function () {\n"
        + "  const loaded = {\n"
        + "    count: state.routes.length,\n"
        + "    options: select.childNodes.map(function (o) {\n"
        + "      return o.textContent; }),\n"
        + "    values: select.childNodes.map(function (o) { return o.value; }),\n"
        + "    disabled: select.disabled, value: select.value};\n"
        + "  select.value = 'r2';\n"
        + "  reloadRoutes();\n"
        + "  setTimeout(function () {\n"
        + "    const kept = select.value;\n"
        + "    routesResult = {ok: true, data: []};\n"
        + "    reloadRoutes();\n"
        + "    setTimeout(function () {\n"
        + "      console.log(JSON.stringify({loaded: loaded, kept: kept,\n"
        + "        emptyOptions: select.childNodes.map(function (o) {\n"
        + "          return o.textContent; }),\n"
        + "        emptyValues: select.childNodes.map(function (o) {\n"
        + "          return o.value; }),\n"
        + "        emptyDisabled: select.disabled}));\n"
        + "    }, 0);\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["loaded"] == {
        "count": 2,
        "options": ["Loop (3 pts)", "Line (2 pts)"],
        "values": ["r1", "r2"],
        "disabled": False,
        "value": "r1",
    }
    assert result["kept"] == "r2"
    assert result["emptyOptions"] == ["No saved routes"]
    assert result["emptyValues"] == [""]
    assert result["emptyDisabled"] is True


def test_reload_routes_without_the_api_is_a_noop():
    statements = (
        js_page()
        + "state.routes = [];\n"
        + "reloadRoutes().then(function () {\n"
        + "  console.log(JSON.stringify({routes: state.routes}));\n"
        + "});"
    )
    result = run_app_js(statements)
    assert result["routes"] == []


def test_route_action_buttons_follow_points_and_selection():
    statements = (
        js_page()
        + "const saveBtn = el({id: 'movement-save-route'});\n"
        + "const loadBtn = el({id: 'saved-route-load'});\n"
        + "const renameBtn = el({id: 'saved-route-rename'});\n"
        + "const deleteBtn = el({id: 'saved-route-delete'});\n"
        + "const select = el({value: ''});\n"
        + "elements['saved-route-select'] = select;\n"
        + "document.querySelectorAll = function () {\n"
        + "  return [saveBtn, loadBtn, renameBtn, deleteBtn]; };\n"
        + "state.runWaypoints = [];\n"
        + "state.gpxPoints = null;\n"
        + "updateActionState();\n"
        + "const empty = {save: saveBtn.disabled, load: loadBtn.disabled};\n"
        + "state.runWaypoints = [{latitude: 1, longitude: 2}];\n"
        + "updateActionState();\n"
        + "const withWaypoint = saveBtn.disabled;\n"
        + "state.runWaypoints = [];\n"
        + "state.gpxPoints = [[1, 2], [3, 4]];\n"
        + "updateActionState();\n"
        + "const withGpx = saveBtn.disabled;\n"
        + "select.value = 'r1';\n"
        + "state.gpxPoints = null;\n"
        + "updateActionState();\n"
        + "const selected = {load: loadBtn.disabled,\n"
        + "  rename: renameBtn.disabled, delete: deleteBtn.disabled};\n"
        + "state.busy = true;\n"
        + "updateActionState();\n"
        + "const busy = {save: saveBtn.disabled, load: loadBtn.disabled};\n"
        + "console.log(JSON.stringify({empty: empty,\n"
        + "  withWaypoint: withWaypoint, withGpx: withGpx,\n"
        + "  selected: selected, busy: busy}));"
    )
    result = run_app_js(statements)
    assert result["empty"] == {"save": True, "load": True}
    assert result["withWaypoint"] is False
    assert result["withGpx"] is False
    assert result["selected"] == {
        "load": False, "rename": False, "delete": False}
    assert result["busy"] == {"save": True, "load": True}


def test_save_route_uses_waypoints_then_gpx():
    statements = (
        js_page("'route-name-form': el({classList: classListSpy()}),\n"
                "  'route-name-input': el()")
        + MAP_FIXTURES
        + "const select = el({value: ''});\n"
        + "select.appendChild = function () {};\n"
        + "elements['saved-route-select'] = select;\n"
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  add_route: function (name, points) {\n"
        + "    calls.push([name, points]);\n"
        + "    return Promise.resolve({ok: true,\n"
        + "      data: {id: 'new-' + calls.length}});\n"
        + "  },\n"
        + "  list_routes: function () {\n"
        + "    return Promise.resolve({ok: true, data: [\n"
        + "      {id: 'new-1', name: 'Waypoint run',\n"
        + "        waypoints: [[1,2],[3,4]]},\n"
        + "      {id: 'new-2', name: 'GPX run',\n"
        + "        waypoints: [[5,6],[7,8]]}]});\n"
        + "  }}};\n"
        + "state.runWaypoints = [{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4}];\n"
        + "onSaveRouteClick();\n"
        + "const opened = routeFormMode;\n"
        + "byId('route-name-input').value = 'Waypoint run';\n"
        + "onRouteNameSubmit({preventDefault: function () {}});\n"
        + "setTimeout(function () {\n"
        + "  const first = {calls: calls.slice(), mode: routeFormMode,\n"
        + "    hidden: byId('route-name-form').classList.contains('hidden'),\n"
        + "    value: select.value, status: logLatest()};\n"
        + "  state.runWaypoints = [];\n"
        + "  state.gpxPoints = [[5, 6], [7, 8]];\n"
        + "  onSaveRouteClick();\n"
        + "  byId('route-name-input').value = 'GPX run';\n"
        + "  onRouteNameSubmit({preventDefault: function () {}});\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({opened: opened, first: first,\n"
        + "      calls: calls}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["opened"] == "save"
    first = result["first"]
    assert first["calls"] == [["Waypoint run", [[1, 2], [3, 4]]]]
    assert first["mode"] is None
    assert first["hidden"] is True
    assert first["value"] == "new-1"
    assert first["status"] == 'Saved route "Waypoint run".'
    assert result["calls"] == [
        ["Waypoint run", [[1, 2], [3, 4]]],
        ["GPX run", [[5, 6], [7, 8]]],
    ]


def test_rename_route_keeps_the_stored_waypoints():
    statements = (
        js_page("'route-name-form': el({classList: classListSpy()}),\n"
                "  'route-name-input': el()")
        + MAP_FIXTURES
        + "const select = el({value: 'r1'});\n"
        + "select.appendChild = function () {};\n"
        + "elements['saved-route-select'] = select;\n"
        + "state.routes = [{id: 'r1', name: 'Old', waypoints: [[1, 2]]}];\n"
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  update_route: function (id, name) {\n"
        + "    calls.push(Array.prototype.slice.call(arguments));\n"
        + "    return Promise.resolve({ok: true, data: {id: id, name: name}});\n"
        + "  },\n"
        + "  list_routes: function () {\n"
        + "    return Promise.resolve({ok: true, data: [\n"
        + "      {id: 'r1', name: 'New', waypoints: [[1, 2]]}]});\n"
        + "  }}};\n"
        + "onRenameRouteClick();\n"
        + "const prefilled = byId('route-name-input').value;\n"
        + "byId('route-name-input').value = 'New';\n"
        + "onRouteNameSubmit({preventDefault: function () {}});\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({prefilled: prefilled,\n"
        + "    args: calls[0], mode: routeFormMode, status: logLatest(),\n"
        + "    value: select.value}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["prefilled"] == "Old"
    # No third argument: the stored waypoints stay untouched.
    assert result["args"] == ["r1", "New"]
    assert result["mode"] is None
    assert result["status"] == 'Renamed route to "New".'
    assert result["value"] == "r1"


def test_load_route_converts_points_and_fits_the_map():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "const select = el({value: 'r1'});\n"
        + "elements['saved-route-select'] = select;\n"
        + "state.routes = [{id: 'r1', name: 'Loop',\n"
        + "  waypoints: [[1, 2], [3, 4]]}];\n"
        + "state.gpxPoints = [[9, 9], [8, 8]];\n"
        + "onLoadRouteClick();\n"
        + "console.log(JSON.stringify({\n"
        + "  waypoints: state.runWaypoints,\n"
        + "  gpx: state.gpxPoints,\n"
        + "  fitted: fitted,\n"
        + "  status: logLatest()}));"
    )
    result = run_app_js(statements)
    assert result["waypoints"] == [
        {"latitude": 1, "longitude": 2},
        {"latitude": 3, "longitude": 4},
    ]
    assert result["gpx"] is None
    assert result["fitted"] == [[[1, 2], [3, 4]]]
    assert result["status"] == 'Loaded route "Loop".'


def test_delete_route_needs_two_step_confirmation():
    statements = (
        js_page("'saved-route-delete': el({textContent: 'Delete',\n"
                "  isConnected: true, classList: classListSpy()})")
        + MAP_FIXTURES
        + "const select = el({value: 'r1'});\n"
        + "select.appendChild = function () {};\n"
        + "elements['saved-route-select'] = select;\n"
        + "state.routes = [{id: 'r1', name: 'Loop', waypoints: [[1, 2]]}];\n"
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  remove_route: function (id) { calls.push(id);\n"
        + "    return Promise.resolve({ok: true}); },\n"
        + "  list_routes: function () {\n"
        + "    return Promise.resolve({ok: true, data: []}); }}};\n"
        + "const deleteBtn = byId('saved-route-delete');\n"
        + "document.querySelectorAll = function (sel) {\n"
        + "  return sel === 'button.armed' ? [deleteBtn] : []; };\n"
        + "onDeleteRouteClick();\n"
        + "const armed = {text: deleteBtn.textContent,\n"
        + "  classed: deleteBtn.classList.contains('armed'),\n"
        + "  flag: deleteBtn.dataset.armed};\n"
        + "disarmAll();\n"
        + "const disarmed = {text: deleteBtn.textContent,\n"
        + "  classed: deleteBtn.classList.contains('armed')};\n"
        + "onDeleteRouteClick();\n"
        + "onDeleteRouteClick();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({armed: armed, disarmed: disarmed,\n"
        + "    calls: calls, status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["armed"] == {
        "text": "Confirm?", "classed": True, "flag": "true"}
    assert result["disarmed"] == {"text": "Delete", "classed": False}
    assert result["calls"] == ["r1"]
    assert result["status"] == 'Deleted route "Loop".'


def test_saved_location_actions_build_the_route():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "state.gpxPoints = [[9, 9], [8, 8]];\n"
        + "setDestinationPoint({name: 'Home', latitude: 35.1,\n"
        + "  longitude: 139.1}, 'Home');\n"
        + "const dest = {waypoints: state.runWaypoints,\n"
        + "  gpx: state.gpxPoints, status: logLatest()};\n"
        + "addWaypointPoint({name: 'Work', latitude: 35.2,\n"
        + "  longitude: 139.2}, 'Work');\n"
        + "const added = {waypoints: state.runWaypoints,\n"
        + "  status: logLatest()};\n"
        + "console.log(JSON.stringify({dest: dest, added: added}));"
    )
    result = run_app_js(statements)
    assert result["dest"]["waypoints"] == [
        {"latitude": 35.1, "longitude": 139.1, "name": "Home"}]
    assert result["dest"]["gpx"] is None
    assert result["dest"]["status"] == "Destination set to Home."
    assert result["added"]["waypoints"] == [
        {"latitude": 35.1, "longitude": 139.1, "name": "Home"},
        {"latitude": 35.2, "longitude": 139.2, "name": "Work"},
    ]
    assert result["added"]["status"] == "Waypoint added: Work."


def test_reverse_button_appears_with_two_points():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "const reverseBtn = el({classList: classListSpy()});\n"
        + "elements['movement-reverse-route'] = reverseBtn;\n"
        + "setRunWaypoints([{latitude: 1, longitude: 2}]);\n"
        + "const one = reverseBtn.classList.contains('hidden');\n"
        + "setRunWaypoints([{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4}]);\n"
        + "const two = reverseBtn.classList.contains('hidden');\n"
        + "state.runWaypoints = [];\n"
        + "state.gpxPoints = [[5, 6], [7, 8]];\n"
        + "previewGpxRoute(state.gpxPoints);\n"
        + "const gpx = reverseBtn.classList.contains('hidden');\n"
        + "console.log(JSON.stringify({one: one, two: two, gpx: gpx}));"
    )
    result = run_app_js(statements)
    assert result == {"one": True, "two": False, "gpx": False}


def test_reverse_route_flips_waypoints_and_gpx():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "const pushed = [];\n"
        + "window.pywebview = {api: {\n"
        + "  set_movement_simulation_waypoints: function (wps) {\n"
        + "    pushed.push(wps);\n"
        + "    return Promise.resolve({ok: true, data: {running: true}});\n"
        + "  }}};\n"
        + "state.runWaypoints = [{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4},\n"
        + "  {latitude: 5, longitude: 6}];\n"
        + "state.movementRunning = true;\n"
        + "onReverseRouteClick();\n"
        + "const waypoints = state.runWaypoints.slice();\n"
        + "setTimeout(function () {\n"
        + "  const pushedAfterReverse = pushed.slice();\n"
        + "  state.movementRunning = false;\n"
        + "  state.runWaypoints = [];\n"
        + "  state.gpxPoints = [[1, 2], [3, 4]];\n"
        + "  onReverseRouteClick();\n"
        + "  const gpx = state.gpxPoints.slice();\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({waypoints: waypoints,\n"
        + "      pushed: pushedAfterReverse, gpx: gpx,\n"
        + "      status: logLatest()}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["waypoints"] == [
        {"latitude": 5, "longitude": 6},
        {"latitude": 3, "longitude": 4},
        {"latitude": 1, "longitude": 2},
    ]
    assert result["pushed"] == [[[5, 6], [3, 4], [1, 2]]]
    assert result["gpx"] == [[3, 4], [1, 2]]
    assert result["status"] == "GPX route reversed."


def test_marker_popup_offers_route_actions():
    statements = (
        js_page()
        + CREATED_COLLECTOR
        + "const popup = markerPopup({id: 'loc-1', name: 'Home',\n"
        + "  latitude: 35.68, longitude: 139.76});\n"
        + "const header = popup.childNodes[0];\n"
        + "const actions = popup.childNodes[1];\n"
        + "console.log(JSON.stringify({\n"
        + "  title: header.childNodes[0].textContent,\n"
        + "  coords: header.childNodes[1].textContent,\n"
        + "  cls: actions.className,\n"
        + "  buttons: actions.childNodes.map(function (b) {\n"
        + "    return b.textContent; })}));"
    )
    result = run_app_js(statements)
    assert result["title"] == "Home"
    assert result["coords"] == "35.6800, 139.7600"
    assert result["cls"] == "popup-actions"
    assert result["buttons"] == ["Set dest", "+ Waypoint"]


def test_move_and_remove_run_waypoint_push_live():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "const pushed = [];\n"
        + "window.pywebview = {api: {\n"
        + "  set_movement_simulation_waypoints: function (wps) {\n"
        + "    pushed.push(wps);\n"
        + "    return Promise.resolve({ok: true, data: {running: true}});\n"
        + "  }}};\n"
        + "state.runWaypoints = [{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4},\n"
        + "  {latitude: 5, longitude: 6}];\n"
        + "state.movementRunning = true;\n"
        + "moveRunWaypoint(1, 30, 40);\n"
        + "setTimeout(function () {\n"
        + "  const moved = state.runWaypoints.slice();\n"
        + "  const afterMove = pushed.slice();\n"
        + "  removeRunWaypoint(0);\n"
        + "  setTimeout(function () {\n"
        + "    const removed = state.runWaypoints.slice();\n"
        + "    const afterRemove = pushed.slice();\n"
        + "    state.movementRunning = false;\n"
        + "    moveRunWaypoint(0, 1, 1);\n"
        + "    const idle = state.runWaypoints.slice();\n"
        + "    console.log(JSON.stringify({moved: moved,\n"
        + "      afterMove: afterMove, removed: removed,\n"
        + "      afterRemove: afterRemove, idle: idle,\n"
        + "      pushed: pushed, status: logLatest()}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["moved"] == [
        {"latitude": 1, "longitude": 2},
        {"latitude": 30, "longitude": 40},
        {"latitude": 5, "longitude": 6},
    ]
    assert result["afterMove"] == [[[1, 2], [30, 40], [5, 6]]]
    assert result["removed"] == [
        {"latitude": 30, "longitude": 40},
        {"latitude": 5, "longitude": 6},
    ]
    assert result["afterRemove"] == [
        [[1, 2], [30, 40], [5, 6]],
        [[30, 40], [5, 6]],
    ]
    # An idle edit changes the route without a backend push.
    assert result["idle"] == [
        {"latitude": 1, "longitude": 1},
        {"latitude": 5, "longitude": 6},
    ]
    assert len(result["pushed"]) == 2
    assert result["status"] == "Waypoint removed."


def test_waypoint_markers_are_draggable_and_click_opens_options():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "const made = [];\n"
        + "L.marker = function (latlng, opts) {\n"
        + "  const marker = {latlng: latlng, opts: opts, handlers: {},\n"
        + "    popup: null,\n"
        + "    on: function (name, fn) { marker.handlers[name] = fn; },\n"
        + "    bindPopup: function (p) { marker.popup = p; return marker; },\n"
        + "    getLatLng: function () { return {lat: 9, lng: 8}; },\n"
        + "    addTo: function () { return marker; }};\n"
        + "  made.push(marker);\n"
        + "  return marker;\n"
        + "};\n"
        + "L.divIcon = function (opts) { return opts; };\n"
        + "state.runWaypoints = [{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4}];\n"
        + "renderWaypointMarkers();\n"
        + "const first = made[0];\n"
        + "const second = made[1];\n"
        + "const draggable = first.opts.draggable;\n"
        + "const title = first.opts.title;\n"
        + "const wired = typeof first.handlers.dragend === 'function' &&\n"
        + "  typeof first.handlers.click === 'function';\n"
        + "const popupBound = Boolean(first.popup && first.popup.childNodes);\n"
        + "first.handlers.dragend();\n"
        + "const afterDrag = state.runWaypoints.slice();\n"
        + "second.handlers.click({});\n"
        + "const afterClick = state.runWaypoints.slice();\n"
        + "console.log(JSON.stringify({draggable: draggable, title: title,\n"
        + "  wired: wired, popupBound: popupBound, afterDrag: afterDrag,\n"
        + "  afterClick: afterClick}));"
    )
    result = run_app_js(statements)
    assert result["draggable"] is True
    assert result["title"] == "Drag to move, click for waypoint options"
    assert result["wired"] is True
    # The marker carries its own options popup, and a click no longer
    # deletes the waypoint behind the user's back.
    assert result["popupBound"] is True
    assert result["afterDrag"] == [
        {"latitude": 9, "longitude": 8},
        {"latitude": 3, "longitude": 4},
    ]
    assert result["afterClick"] == [
        {"latitude": 9, "longitude": 8},
        {"latitude": 3, "longitude": 4},
    ]


def test_store_change_reloads_routes():
    statements = (
        js_page()
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  list_routes: function () { calls.push('routes');\n"
        + "    return Promise.resolve({ok: true, data: []}); },\n"
        + "  list_locations: function () { calls.push('locations');\n"
        + "    return Promise.resolve({ok: true, data: []}); },\n"
        + "  store_change_token: function () {\n"
        + "    return Promise.resolve({ok: true, data: 'tok-2'}); }}};\n"
        + "state.busy = false;\n"
        + "window.__onBackendEvent('locations_changed', {});\n"
        + "setTimeout(function () {\n"
        + "  const eventCalls = calls.slice();\n"
        + "  calls.length = 0;\n"
        + "  storeToken = 'tok-1';\n"
        + "  watchStoreChanges();\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({eventCalls: eventCalls,\n"
        + "      watchCalls: calls}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["eventCalls"] == ["locations", "routes"]
    assert result["watchCalls"] == ["locations", "routes"]


# --- Section 3B: favorites, tags, history, quick row UX ----------------

# The favorites star, tag pills and filter chips, the recent-applied
# history dropdown, the UTC offset, the row-menu copy action, the
# debounced filter and the input clear (×) buttons.

TAG_BAR_ELEMENTS = (
    "'tag-filter-bar': el({appendChild: function (n) {\n"
    "  this.childNodes.push(n); }})"
)

HISTORY_ELEMENTS = (
    "'history-section': el(),\n"
    "  'history-select': (function () {\n"
    "    const s = el({appendChild: function (n) {\n"
    "      this.childNodes.push(n); }});\n"
    "    Object.defineProperty(s, 'textContent', {\n"
    "      get: function () { return ''; },\n"
    "      set: function () { s.childNodes.length = 0; }});\n"
    "    return s; })()"
)

# A query stub that records all eight arguments, so tag/favorites
# filters can be asserted on.
QUERY_API_STUB_8 = (
    "const queries = [];\n"
    "window.pywebview = {api: {\n"
    "  query_locations: function (filter, sortKey, ascending, page, size,\n"
    "                              tag, favOnly, favFirst) {\n"
    "    queries.push([filter, sortKey, ascending, page, size, tag,\n"
    "      favOnly, favFirst]);\n"
    "    return Promise.resolve({ok: true, data: {\n"
    "      items: [], total: 0, page: 1, page_size: size,\n"
    "      total_pages: 1}});\n"
    "  },\n"
    "  list_locations: function () {\n"
    "    return Promise.resolve({ok: true, data: []});\n"
    "  }}};\n"
)


def test_index_has_favorites_tags_history_and_clear_controls():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="add-tags"' in html
    assert 'placeholder="Tags (comma-separated, optional)"' in html
    assert 'id="tag-filter-bar" class="tag-filter-bar hidden"' in html
    assert 'id="history-section" class="history-section hidden"' in html
    assert 'id="history-select"' in html
    assert 'id="history-go" type="button" data-needs-device="true">Go</button>' in html
    assert 'id="clear-history" type="button" class="link-button">Clear</button>' in html
    assert 'id="search-clear"' in html and 'id="filter-clear"' in html
    assert 'class="input-clear-wrap"' in html
    assert 'aria-label="Clear search"' in html
    assert 'aria-label="Clear filter"' in html
    # The filter, its chip bar and the table stay in that order.
    assert html.index('id="location-filter"') < html.index('id="tag-filter-bar"')
    assert html.index('id="tag-filter-bar"') < html.index('class="table-scroll"')


def test_style_has_favorites_tags_history_rules():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    for rule in (
        ".input-clear-wrap {",
        ".input-clear {",
        ".fav-toggle {",
        ".location-tags {",
        ".tag-pill {",
        ".tag-filter-bar {",
        ".filter-chip {",
        ".history-section {",
        ".history-row {",
        ".link-button {",
        ".tz-offset {",
    ):
        assert rule in css, rule


def test_new_controls_are_wired_in_init():
    js = read_app_js()
    wiring = js[js.index("function init()"):]
    for needle in (
        "byId('filter-clear').addEventListener('click', onFilterClearClick)",
        "byId('tag-filter-bar').addEventListener('click', onTagFilterBarClick)",
        "byId('history-go').addEventListener('click', onHistoryGoClick)",
        "byId('clear-history').addEventListener('click', onClearHistoryClick)",
        "byId('search-clear').addEventListener('click', onSearchClearClick)",
        "byId('search-input').addEventListener('input', onSearchInput)",
        "reloadTags()",
        "reloadHistory()",
    ):
        assert needle in wiring, needle


def test_render_tag_filter_bar_lists_favorites_and_tags():
    statements = (
        js_page(TAG_BAR_ELEMENTS)
        + "state.allTags = ['home', 'work'];\n"
        + "state.totalLocations = 2;\n"
        + "state.favoritesOnly = true;\n"
        + "state.activeTag = 'work';\n"
        + "renderTagFilterBar();\n"
        + "const chips = byId('tag-filter-bar').childNodes.map(function (n) {\n"
        + "  return [n.textContent,\n"
        + "    n.dataset.filter || n.dataset.action || n.dataset.tag,\n"
        + "    n.className]; });\n"
        + "console.log(JSON.stringify({chips: chips}));"
    )
    result = run_app_js(statements)
    assert result["chips"] == [
        ["★ Favorites", "favorites", "filter-chip active"],
        ["Pin ★ first", "favorites-first", "filter-chip"],
        ["home", "home", "filter-chip tag-chip"],
        ["work", "work", "filter-chip tag-chip active"],
    ]


def test_render_tag_filter_bar_hides_when_empty():
    statements = (
        js_page(TAG_BAR_ELEMENTS)
        + "state.allTags = [];\n"
        + "state.totalLocations = 0;\n"
        + "state.locations = [];\n"
        + "renderTagFilterBar();\n"
        + "console.log(JSON.stringify({\n"
        + "  count: byId('tag-filter-bar').childNodes.length}));"
    )
    assert run_app_js(statements) == {"count": 0}


def test_favorites_and_pin_first_chips_toggle_and_query():
    statements = (
        js_page(PAGER_ELEMENTS)
        + QUERY_API_STUB_8
        + QUERY_MAP_STUBS
        + "global.localStorage = {\n"
        + "  data: {}, getItem: function (k) { return this.data[k] || null; },\n"
        + "  setItem: function (k, v) { this.data[k] = v; }};\n"
        + "const favChip = {dataset: {filter: 'favorites'}};\n"
        + "const pinChip = {dataset: {action: 'favorites-first'}};\n"
        + "onTagFilterBarClick({target: {closest: function () {\n"
        + "  return favChip; }}});\n"
        + "setTimeout(function () {\n"
        + "  onTagFilterBarClick({target: {closest: function () {\n"
        + "    return pinChip; }}});\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({\n"
        + "      favoritesOnly: state.favoritesOnly,\n"
        + "      favoritesFirst: state.favoritesFirst,\n"
        + "      queries: queries,\n"
        + "      prefs: JSON.parse(localStorage.data['set-geo-loc-prefs'])}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["favoritesOnly"] is True
    assert result["favoritesFirst"] is True
    assert result["queries"][0][5:] == ["", True, False]
    assert result["queries"][1][5:] == ["", True, True]
    assert result["prefs"]["favoritesFirst"] is True


def test_tag_chip_toggles_active_tag_and_queries():
    statements = (
        js_page(PAGER_ELEMENTS)
        + QUERY_API_STUB_8
        + QUERY_MAP_STUBS
        + "const chip = {dataset: {tag: 'work'}};\n"
        + "onTagFilterBarClick({target: {closest: function () {\n"
        + "  return chip; }}});\n"
        + "const first = state.activeTag;\n"
        + "onTagFilterBarClick({target: {closest: function () {\n"
        + "  return chip; }}});\n"
        + "console.log(JSON.stringify({first: first, second: state.activeTag,\n"
        + "  queries: queries.map(function (q) { return q[5]; })}));"
    )
    result = run_app_js(statements)
    assert result["first"] == "work"
    assert result["second"] == ""
    assert result["queries"] == ["work", ""]


def test_toggle_tag_sets_and_clears_the_active_tag():
    statements = (
        js_page(PAGER_ELEMENTS)
        + QUERY_API_STUB_8
        + QUERY_MAP_STUBS
        + "toggleTag('home');\n"
        + "const on = state.activeTag;\n"
        + "toggleTag('home');\n"
        + "console.log(JSON.stringify({on: on, off: state.activeTag}));"
    )
    result = run_app_js(statements)
    assert result == {"on": "home", "off": ""}


def test_client_side_filter_honors_tags_and_favorites():
    statements = (
        js_page(TABLE_STUB + ",\n  'location-filter': el()")
        + "state.locations = [\n"
        + "  {id: 'a', name: 'Alpha', timezone: 'X', favorite: true,\n"
        + "    utc_offset_minutes: 0, tags: ['work']},\n"
        + "  {id: 'b', name: 'Beta', timezone: 'X', favorite: false,\n"
        + "    utc_offset_minutes: 0, tags: ['home']},\n"
        + "];\n"
        + "function rowIds() {\n"
        + "  return byId('location-table').rows.map(function (r) {\n"
        + "    return r.dataset.id; });\n"
        + "}\n"
        + "state.activeTag = 'work';\n"
        + "renderLocations();\n"
        + "const byTag = rowIds();\n"
        + "state.activeTag = '';\n"
        + "state.favoritesOnly = true;\n"
        + "renderLocations();\n"
        + "const byFav = rowIds();\n"
        + "state.favoritesOnly = false;\n"
        + "state.favoritesFirst = true;\n"
        + "renderLocations();\n"
        + "const ordered = rowIds();\n"
        + "state.favoritesFirst = false;\n"
        + "byId('location-filter').value = 'hom';\n"
        + "renderLocations();\n"
        + "console.log(JSON.stringify({byTag: byTag, byFav: byFav,\n"
        + "  ordered: ordered, byTagText: rowIds()}));"
    )
    result = run_app_js(statements)
    assert result["byTag"] == ["a"]
    assert result["byFav"] == ["a"]
    assert result["ordered"] == ["a", "b"]
    assert result["byTagText"] == ["b"]


def test_empty_table_message_for_tag_and_favorites_filters():
    statements = (
        js_page()
        + "state.locations = [];\n"
        + "state.activeTag = 'work';\n"
        + "renderLocations();\n"
        + "const byTag = byId('no-locations').textContent;\n"
        + "state.activeTag = '';\n"
        + "state.favoritesOnly = true;\n"
        + "renderLocations();\n"
        + "console.log(JSON.stringify({byTag: byTag,\n"
        + "  byFav: byId('no-locations').textContent}));"
    )
    result = run_app_js(statements)
    assert result == {
        "byTag": "No matching locations.",
        "byFav": "No matching locations.",
    }


def test_location_row_renders_star_and_tag_pills():
    statements = (
        js_page(TABLE_STUB)
        + CREATED_COLLECTOR
        + "state.locations = [{id: 'a', name: 'Home', latitude: 1,\n"
        + "  longitude: 2, utc_offset_minutes: 540, timezone: 'Asia/Tokyo',\n"
        + "  favorite: true, tags: ['work', 'home']}];\n"
        + "renderLocations();\n"
        + "const star = created.filter(function (n) {\n"
        + "  return n.className && n.className.indexOf('fav-toggle') >= 0;\n"
        + "})[0];\n"
        + "const pills = created.filter(function (n) {\n"
        + "  return n.className && n.className.indexOf('tag-pill') >= 0;\n"
        + "});\n"
        + "console.log(JSON.stringify({\n"
        + "  star: [star.textContent, star.className, star.title],\n"
        + "  pills: pills.map(function (n) { return n.textContent; })}));"
    )
    result = run_app_js(statements)
    assert result["star"] == ["★", "fav-toggle active", "Remove from favorites"]
    assert result["pills"] == ["work", "home"]


def test_toggle_favorite_calls_set_favorite_and_reloads():
    statements = (
        js_page(TABLE_STUB + ",\n  'location-filter': el(),\n  "
                + PAGER_ELEMENTS)
        + QUERY_MAP_STUBS
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  set_favorite: function (id, fav) {\n"
        + "    calls.push([id, fav]);\n"
        + "    return Promise.resolve({ok: true, data: {id: id}});\n"
        + "  },\n"
        + "  list_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  }}};\n"
        + "toggleFavorite({id: 'loc-1', name: 'Home', favorite: false});\n"
        + "setTimeout(function () {\n"
        + "  toggleFavorite({id: 'loc-2', name: 'Work', favorite: true});\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({calls: calls,\n"
        + "      status: logLatest()}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["calls"] == [["loc-1", True], ["loc-2", False]]
    assert result["status"] == "Removed from favorites."


def test_add_location_passes_tags_when_present_and_clears_them():
    statements = (
        js_page("'name': el({value: 'Home'}), "
                "'add-tags': el({value: 'work, home'})")
        + "state.searchPin = {name: null, latitude: 35.5, longitude: 139.5};\n"
        + "const saved = [];\n"
        + "window.pywebview = {api: {\n"
        + "  add_location: function () {\n"
        + "    saved.push(Array.prototype.slice.call(arguments));\n"
        + "    return Promise.resolve({ok: true, data: {id: 'loc-1'}});\n"
        + "  },\n"
        + "  list_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  }}};\n"
        + "addLocation({preventDefault: function () {}});\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({saved: saved,\n"
        + "    tags: byId('add-tags').value}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["saved"] == [["Home", "35.5", "139.5", "work, home"]]
    assert result["tags"] == ""


def test_add_location_omits_tags_when_empty():
    statements = (
        js_page("'name': el({value: 'Home'})")
        + "state.searchPin = {name: null, latitude: 35.5, longitude: 139.5};\n"
        + "const saved = [];\n"
        + "window.pywebview = {api: {\n"
        + "  add_location: function () {\n"
        + "    saved.push(Array.prototype.slice.call(arguments));\n"
        + "    return Promise.resolve({ok: true, data: {id: 'loc-1'}});\n"
        + "  },\n"
        + "  list_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  }}};\n"
        + "addLocation({preventDefault: function () {}});\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({saved: saved}));\n"
        + "}, 0);"
    )
    assert run_app_js(statements)["saved"] == [["Home", "35.5", "139.5"]]


def test_save_edit_passes_tags_when_present():
    statements = (
        js_page()
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  update_location: function () {\n"
        + "    calls.push(Array.prototype.slice.call(arguments));\n"
        + "    return Promise.resolve({ok: true});\n"
        + "  },\n"
        + "  list_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  }}};\n"
        + "saveEdit({name: {value: 'Home'}, latitude: {value: '35.6'},\n"
        + "  longitude: {value: '139.7'}, tags: {value: 'work, home'}},\n"
        + "  {id: 'loc-1', name: 'Home'});\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({calls: calls}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["calls"] == [
        ["loc-1", "Home", 35.6, 139.7, "work, home"]
    ]


def test_reload_tags_stores_tags_and_renders_the_bar():
    statements = (
        js_page(TAG_BAR_ELEMENTS)
        + "window.pywebview = {api: {list_tags: function () {\n"
        + "  return Promise.resolve({ok: true, data: ['home', 'work']});\n"
        + "}}};\n"
        + "reloadTags();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({allTags: state.allTags,\n"
        + "    chips: byId('tag-filter-bar').childNodes.map(function (n) {\n"
        + "      return n.textContent; })}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["allTags"] == ["home", "work"]
    assert result["chips"] == ["★ Favorites", "Pin ★ first", "home", "work"]


def test_reload_tags_without_the_api_is_a_noop():
    statements = (
        js_page()
        + "state.allTags = ['kept'];\n"
        + "reloadTags();\n"
        + "console.log(JSON.stringify({allTags: state.allTags}));"
    )
    assert run_app_js(statements) == {"allTags": ["kept"]}


def test_apply_prefs_restores_favorites_first():
    statements = (
        js_page()
        + "global.localStorage = {data: {},\n"
        + "  getItem: function (k) { return this.data[k] || null; },\n"
        + "  setItem: function (k, v) { this.data[k] = v; }};\n"
        + "localStorage.setItem('set-geo-loc-prefs',\n"
        + "  JSON.stringify({favoritesFirst: true}));\n"
        + "applyPrefs();\n"
        + "console.log(JSON.stringify({favoritesFirst: state.favoritesFirst}));"
    )
    assert run_app_js(statements) == {"favoritesFirst": True}


def test_reload_history_renders_options_and_hides_when_empty():
    statements = (
        js_page(HISTORY_ELEMENTS)
        + "const histories = [\n"
        + "  {id: 'h1', name: 'Home', latitude: 35.5, longitude: 139.5},\n"
        + "  {id: 'h2', name: '35.0000, 139.0000', latitude: 35,\n"
        + "    longitude: 139}];\n"
        + "window.pywebview = {api: {list_history: function () {\n"
        + "  return Promise.resolve({ok: true, data: histories});\n"
        + "}}};\n"
        + "reloadHistory();\n"
        + "setTimeout(function () {\n"
        + "  const options = byId('history-select').childNodes.map(\n"
        + "    function (n) { return n.textContent; });\n"
        + "  window.pywebview.api.list_history = function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  };\n"
        + "  reloadHistory();\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({options: options,\n"
        + "      count: byId('history-select').childNodes.length}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["options"] == [
        "Home (35.5000, 139.5000)",
        "35.0000, 139.0000",
    ]
    assert result["count"] == 0


def test_history_go_sends_the_selected_point():
    statements = (
        js_page(HISTORY_ELEMENTS)
        + "state.devices = [{name: 'test device', udid: 'u'}];\n"
        + "state.selectedUdid = 'u';\n"
        + "state.history = [{id: 'h1', name: 'Home', latitude: 35.5,\n"
        + "  longitude: 139.5}];\n"
        + "byId('history-select').value = '0';\n"
        + "const sent = [];\n"
        + "window.pywebview = {api: {\n"
        + "  set_coordinates: function () {\n"
        + "    sent.push(Array.prototype.slice.call(arguments));\n"
        + "    return Promise.resolve({ok: true});\n"
        + "  },\n"
        + "  device_position: function () {\n"
        + "    return Promise.resolve({ok: true, data: null});\n"
        + "  },\n"
        + "  list_history: function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  },\n"
        + "  list_locations: function () {\n"
        + "    return Promise.resolve({ok: true, data: []});\n"
        + "  }}};\n"
        + "onHistoryGoClick();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({sent: sent, status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["sent"] == [["u", "35.5", "139.5", "Home"]]
    assert result["status"] == "Sent 35.5000, 139.5000 to test device."


def test_clear_history_empties_the_section():
    statements = (
        js_page(HISTORY_ELEMENTS)
        + "state.history = [{id: 'h1', name: 'Home', latitude: 1,\n"
        + "  longitude: 2}];\n"
        + "let cleared = false;\n"
        + "window.pywebview = {api: {clear_history: function () {\n"
        + "  cleared = true; return Promise.resolve({ok: true});\n"
        + "}}};\n"
        + "onClearHistoryClick();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({cleared: cleared,\n"
        + "    history: state.history, status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["cleared"] is True
    assert result["history"] == []
    assert result["status"] == "Cleared recent history."


def test_go_to_passes_the_search_pin_label_when_named():
    statements = (
        js_page()
        + GO_TO_STUBS
        + "state.searchPin = {name: 'Tokyo Tower', latitude: 35.5,\n"
        + "  longitude: 139.5};\n"
        + "goTo();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({sent: sent}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["sent"] == [["u", "35.5", "139.5", "Tokyo Tower"]]


def test_fmt_utc_offset_formats():
    statements = (
        js_page()
        + "console.log(JSON.stringify([\n"
        + "  fmtUtcOffset(540), fmtUtcOffset(-300), fmtUtcOffset(330),\n"
        + "  fmtUtcOffset(0), fmtUtcOffset(null), fmtUtcOffset(undefined),\n"
        + "  fmtUtcOffset(-330)]));"
    )
    assert run_app_js(statements) == [
        "UTC+9", "UTC-5", "UTC+5:30", "UTC+0", "", "", "UTC-5:30",
    ]


def test_copy_coordinates_menu_action_copies_and_logs():
    statements = (
        js_page()
        + "const created = [];\n"
        + "document.createElement = function (tag) {\n"
        + "  const n = el();\n"
        + "  n.tag = tag; n.handlers = {};\n"
        + "  n.addEventListener = function (type, fn) {\n"
        + "    n.handlers[type] = fn; };\n"
        + "  n.appendChild = function (c) { n.childNodes.push(c); };\n"
        + "  created.push(n); return n;\n"
        + "};\n"
        + "document.body = el({appendChild: function (n) {\n"
        + "  this.childNodes.push(n); },\n"
        + "  removeChild: function (n) {\n"
        + "    const i = this.childNodes.indexOf(n);\n"
        + "    if (i >= 0) this.childNodes.splice(i, 1); }});\n"
        + "const execCalls = [];\n"
        + "document.execCommand = function (cmd) {\n"
        + "  execCalls.push(cmd); return true; };\n"
        + "openRowMenu(el(), {id: 'loc-1', name: 'Home', latitude: 35.5,\n"
        + "  longitude: 139.5});\n"
        + "const menu = document.body.childNodes[0];\n"
        + "const copyButton = menu.childNodes.filter(function (n) {\n"
        + "  return n.textContent === 'Copy coordinates'; })[0];\n"
        + "copyButton.handlers.click();\n"
        + "setTimeout(function () {\n"
        + "  const area = created.filter(function (n) {\n"
        + "    return n.tag === 'textarea'; })[0];\n"
        + "  console.log(JSON.stringify({text: area ? area.value : null,\n"
        + "    exec: execCalls, status: logLatest(),\n"
        + "    open: rowMenu !== null}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["text"] == "35.500000, 139.500000"
    assert result["exec"] == ["copy"]
    assert result["status"] == (
        "Copied coordinates: 35.500000, 139.500000")
    assert result["open"] is False


def test_filter_debounce_coalesces_rapid_keystrokes():
    statements = (
        js_page(PAGER_ELEMENTS)
        + QUERY_API_STUB_8
        + QUERY_MAP_STUBS
        + "byId('location-filter').value = 't';\n"
        + "onLocationFilterInput();\n"
        + "byId('location-filter').value = 'to';\n"
        + "onLocationFilterInput();\n"
        + "byId('location-filter').value = 'tok';\n"
        + "onLocationFilterInput();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({queries: queries,\n"
        + "    filter: state.filterText}));\n"
        + "}, 250);"
    )
    result = run_app_js(statements)
    assert len(result["queries"]) == 1
    assert result["queries"][0][0] == "tok"
    assert result["filter"] == "tok"


def test_filter_clear_cancels_the_debounce_and_reloads():
    statements = (
        js_page(PAGER_ELEMENTS)
        + QUERY_API_STUB_8
        + QUERY_MAP_STUBS
        + "byId('location-filter').value = 'tokyo';\n"
        + "state.filterText = 'tokyo';\n"
        + "state.page = 3;\n"
        + "onLocationFilterInput();\n"
        + "onFilterClearClick();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    value: byId('location-filter').value,\n"
        + "    filter: state.filterText, page: state.page,\n"
        + "    queries: queries}));\n"
        + "}, 250);"
    )
    result = run_app_js(statements)
    assert result["value"] == ""
    assert result["filter"] == ""
    assert result["page"] == 1
    assert result["queries"] == [["", None, True, 1, 25, "", False, False]]


def test_search_clear_button_clears_the_pin_and_input():
    statements = (
        js_page("'search-input': el({value: 'Tokyo'}), 'name': el()")
        + "const clears = [];\n"
        + "elements['search-clear'] = el({classList: {\n"
        + "  add: function (c) { clears.push('+' + c); },\n"
        + "  remove: function (c) { clears.push('-' + c); },\n"
        + "  toggle: function () {}}});\n"
        + "state.searchPin = {name: 'Tokyo', latitude: 35, longitude: 139};\n"
        + "state.searchResults = [{name: 'Tokyo'}];\n"
        + "onSearchClearClick();\n"
        + "console.log(JSON.stringify({\n"
        + "  input: byId('search-input').value, pin: state.searchPin,\n"
        + "  results: state.searchResults, clears: clears}));"
    )
    result = run_app_js(statements)
    assert result["input"] == ""
    assert result["pin"] is None
    assert result["results"] == []
    assert result["clears"] == ["+hidden"]


def test_search_input_toggles_the_clear_button():
    statements = (
        js_page("'search-input': el({value: 'a'})")
        + "const clears = [];\n"
        + "elements['search-clear'] = el({classList: {\n"
        + "  add: function (c) { clears.push('+' + c); },\n"
        + "  remove: function (c) { clears.push('-' + c); },\n"
        + "  toggle: function (c, on) {\n"
        + "    clears.push((on ? '+' : '-') + c); }}});\n"
        + "onSearchInput();\n"
        + "byId('search-input').value = '';\n"
        + "onSearchInput();\n"
        + "console.log(JSON.stringify({clears: clears}));"
    )
    assert run_app_js(statements) == {"clears": ["-hidden", "+hidden"]}


# --- Phase 4: splitter, drag-and-drop import, keyboard shortcuts -------


def test_index_has_map_splitter_between_map_and_locations_header():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="map-splitter"' in html
    assert 'role="separator"' in html
    assert 'aria-orientation="horizontal"' in html
    assert 'aria-label="Resize map and table"' in html
    assert 'tabindex="0"' in html
    # The handle sits directly under the map and above the table header.
    assert (
        html.index('id="map-panel"')
        < html.index('id="map-splitter"')
        < html.index('class="locations-header"')
    )


def test_index_has_drop_overlay():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="drop-overlay"' in html
    assert 'class="drop-overlay hidden"' in html
    assert 'aria-hidden="true"' in html
    assert "Drop a .gpx route or .json locations file to import" in html


def test_style_has_splitter_and_overlay_rules():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    assert ".map-splitter {" in css
    assert "cursor: row-resize" in css
    assert ".map-splitter::after {" in css
    assert ".map-splitter.dragging::after" in css
    # Collapsing the map must hide the handle and win over a dragged
    # inline flex-basis.
    assert ".map-panel.collapsed + .map-splitter {" in css
    assert "flex-basis: auto !important" in css
    assert ".drop-overlay {" in css
    assert "pointer-events: none" in css
    assert ".drop-overlay-card {" in css


def test_clamp_map_height_pct_bounds_and_rejects_non_numbers():
    statements = (
        js_page()
        + "console.log(JSON.stringify(["
        + "clampMapHeightPct(45), clampMapHeightPct(5),"
        + "clampMapHeightPct(99), clampMapHeightPct(20),"
        + "clampMapHeightPct(75), clampMapHeightPct(NaN),"
        + "clampMapHeightPct(Infinity), clampMapHeightPct('30'),"
        + "clampMapHeightPct(null), clampMapHeightPct(undefined)"
        + "]));"
    )
    assert run_app_js(statements) == [
        45, 20, 75, 20, 75, None, None, None, None, None,
    ]


def test_apply_map_height_pct_sets_basis_and_aria_value():
    statements = (
        js_page()
        + "elements['map-panel'] = el();\n"
        + "const aria = [];\n"
        + "elements['map-splitter'] = el({\n"
        + "  setAttribute: function (k, v) { aria.push([k, v]); }});\n"
        + "let invalidated = 0;\n"
        + "map = {invalidateSize: function () { invalidated += 1; }};\n"
        + "const applied = applyMapHeightPct(60);\n"
        + "const ignored = applyMapHeightPct(NaN);\n"
        + "console.log(JSON.stringify({applied: applied, ignored: ignored,\n"
        + "  basis: byId('map-panel').style.flexBasis, aria: aria,\n"
        + "  invalidated: invalidated}));"
    )
    result = run_app_js(statements)
    assert result["applied"] == 60
    assert result["ignored"] is None
    assert result["basis"] == "60%"
    assert result["aria"] == [["aria-valuenow", "60"]]
    assert result["invalidated"] == 1


def test_apply_prefs_restores_map_height_and_ignores_invalid_values():
    statements = (
        js_page()
        + "elements['map-panel'] = el();\n"
        + "elements['map-splitter'] = el();\n"
        + "map = {invalidateSize: function () {}};\n"
        + "global.localStorage = {data: {},\n"
        + "  getItem: function (k) { return this.data[k] || null; },\n"
        + "  setItem: function (k, v) { this.data[k] = v; }};\n"
        + "function restore(value) {\n"
        + "  byId('map-panel').style.flexBasis = '';\n"
        + "  const prefs = {};\n"
        + "  if (value !== undefined) prefs.mapHeightPct = value;\n"
        + "  localStorage.setItem('set-geo-loc-prefs', JSON.stringify(prefs));\n"
        + "  applyPrefs();\n"
        + "  return byId('map-panel').style.flexBasis;\n"
        + "}\n"
        + "console.log(JSON.stringify({valid: restore(60), min: restore(20),\n"
        + "  max: restore(75), low: restore(5), high: restore(95),\n"
        + "  text: restore('abc'), missing: restore(undefined)}));"
    )
    assert run_app_js(statements) == {
        "valid": "60%",
        "min": "20%",
        "max": "75%",
        "low": "",
        "high": "",
        "text": "",
        "missing": "",
    }


def test_map_splitter_drag_and_keyboard_resize_and_persist():
    statements = (
        js_page("'map-panel': el(), 'map-splitter': el({\n"
                "  listeners: {},\n"
                "  addEventListener: function (t, f) { this.listeners[t] = f; }\n"
                "})")
        + "const tablePanel = el({getBoundingClientRect: function () {\n"
        + "  return {top: 0, height: 400}; }});\n"
        + "const docListeners = {};\n"
        + "document.addEventListener = function (t, f) { docListeners[t] = f; };\n"
        + "document.querySelector = function () { return tablePanel; };\n"
        + "let invalidated = 0;\n"
        + "map = {invalidateSize: function () { invalidated += 1; }};\n"
        + "global.localStorage = {data: {},\n"
        + "  getItem: function (k) { return this.data[k] || null; },\n"
        + "  setItem: function (k, v) { this.data[k] = v; }};\n"
        + "initMapSplitter();\n"
        + "const splitter = byId('map-splitter');\n"
        + "splitter.listeners.mousedown({preventDefault: function () {}});\n"
        + "docListeners.mousemove({clientY: 100});\n"
        + "const during = byId('map-panel').style.flexBasis;\n"
        + "docListeners.mouseup({});\n"
        + "const savedDrag = JSON.parse(\n"
        + "  localStorage.getItem('set-geo-loc-prefs')).mapHeightPct;\n"
        + "splitter.listeners.keydown({key: 'ArrowDown',\n"
        + "  preventDefault: function () {}});\n"
        + "const afterDown = byId('map-panel').style.flexBasis;\n"
        + "const savedDown = JSON.parse(\n"
        + "  localStorage.getItem('set-geo-loc-prefs')).mapHeightPct;\n"
        + "splitter.listeners.keydown({key: 'ArrowUp',\n"
        + "  preventDefault: function () {}});\n"
        + "const afterUp = byId('map-panel').style.flexBasis;\n"
        + "console.log(JSON.stringify({during: during, savedDrag: savedDrag,\n"
        + "  afterDown: afterDown, savedDown: savedDown, afterUp: afterUp,\n"
        + "  invalidated: invalidated}));"
    )
    result = run_app_js(statements)
    # A 100 px pointer inside a 400 px panel is a 25% map.
    assert result["during"] == "25%"
    assert result["savedDrag"] == 25
    assert result["afterDown"] == "30%"
    assert result["savedDown"] == 30
    assert result["afterUp"] == "25%"
    # One invalidate per apply, plus the mouseup's own refit.
    assert result["invalidated"] == 4


def test_handle_dropped_gpx_file_routes_to_import_gpx():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "elements['movement-clear-gpx'] = el({classList: classListSpy()});\n"
        + "elements['movement-gpx-status'] = el();\n"
        + "global.FileReader = function () {\n"
        + "  this.readAsText = function () {\n"
        + "    this.result = '<gpx></gpx>';\n"
        + "    this.onload();\n"
        + "  };\n"
        + "};\n"
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  import_gpx: function (text) {\n"
        + "    calls.push(text);\n"
        + "    return Promise.resolve({ok: true, data: {\n"
        + "      points: [[35.0, 139.0], [35.001, 139.001]], count: 2}});\n"
        + "  }}};\n"
        + "handleDroppedFile({name: 'Morning Route.GPX'});\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({calls: calls, gpx: state.gpxPoints,\n"
        + "    status: byId('movement-gpx-status').textContent}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["calls"] == ["<gpx></gpx>"]
    assert result["gpx"] == [[35.0, 139.0], [35.001, 139.001]]
    assert result["status"] == (
        "Imported 2 points from Morning Route.GPX; "
        "the next run follows this route."
    )


def test_handle_dropped_json_file_routes_to_import_locations():
    statements = (
        js_page()
        + "global.FileReader = function () {\n"
        + "  this.readAsText = function () {\n"
        + "    this.result = '[{\"name\": \"Dublin\"}]';\n"
        + "    this.onload();\n"
        + "  };\n"
        + "};\n"
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  import_locations: function (text) {\n"
        + "    calls.push(text);\n"
        + "    return Promise.resolve({ok: false, error: 'stop here'});\n"
        + "  }}};\n"
        + "handleDroppedFile({name: 'locations.JSON'});\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({calls: calls,\n"
        + "    status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["calls"] == ['[{"name": "Dublin"}]']
    assert result["status"] == "Import failed: stop here"


def test_handle_dropped_file_rejects_unsupported_extensions():
    statements = (
        js_page()
        + "global.FileReader = function () {\n"
        + "  this.readAsText = function () {\n"
        + "    throw new Error('must not read an unsupported file'); };\n"
        + "};\n"
        + "handleDroppedFile({name: 'photo.png'});\n"
        + "handleDroppedFile({name: 'noextension'});\n"
        + "handleDroppedFile({});\n"
        + "console.log(JSON.stringify({status: logLatest(),\n"
        + "  lines: byId('log').childNodes.length}));"
    )
    result = run_app_js(statements)
    assert result["status"] == (
        "Unsupported file. Drop a .gpx route or .json locations file.")
    # A file without a name is ignored without a log line.
    assert result["lines"] == 2


def test_handle_dropped_file_skips_while_busy():
    statements = (
        js_page()
        + "global.FileReader = function () {\n"
        + "  this.readAsText = function () {\n"
        + "    throw new Error('must not read while busy'); };\n"
        + "};\n"
        + "state.busy = true;\n"
        + "handleDroppedFile({name: 'route.gpx'});\n"
        + "handleDroppedFile({name: 'locations.json'});\n"
        + "console.log(JSON.stringify({status: logLatest()}));"
    )
    assert run_app_js(statements) == {
        "status": "Wait for the current operation to finish."}


def test_on_key_down_focuses_the_filter_and_search_fields():
    statements = (
        js_page()
        + "const seen = [];\n"
        + "['location-filter', 'search-input'].forEach(function (id) {\n"
        + "  elements[id] = el({focus: function () {\n"
        + "    seen.push('focus:' + id); },\n"
        + "    select: function () { seen.push('select:' + id); }});\n"
        + "});\n"
        + "let prevented = 0;\n"
        + "const event = function (extra) {\n"
        + "  return Object.assign({preventDefault: function () {\n"
        + "    prevented += 1; }}, extra);\n"
        + "};\n"
        + "onKeyDown(event({key: 'f', metaKey: true}));\n"
        + "onKeyDown(event({key: 'k', ctrlKey: true}));\n"
        + "onKeyDown(event({key: 'F', ctrlKey: true}));\n"
        + "console.log(JSON.stringify({seen: seen, prevented: prevented}));"
    )
    result = run_app_js(statements)
    assert result["seen"] == [
        "focus:location-filter",
        "select:location-filter",
        "focus:search-input",
        "select:search-input",
        "focus:location-filter",
        "select:location-filter",
    ]
    assert result["prevented"] == 3


def test_on_key_down_space_toggles_pause_only_when_running_and_typing_free():
    statements = (
        js_page()
        + "let toggles = 0;\n"
        + "toggleMovementSimulationPause = function () { toggles += 1; };\n"
        + "let prevented = 0;\n"
        + "const event = function (extra) {\n"
        + "  return Object.assign({key: ' ', code: 'Space',\n"
        + "    preventDefault: function () { prevented += 1; }}, extra);\n"
        + "};\n"
        + "state.movementRunning = true;\n"
        + "onKeyDown(event({target: {tagName: 'BODY'}}));\n"
        + "onKeyDown(event({target: {tagName: 'INPUT'}}));\n"
        + "onKeyDown(event({target: {tagName: 'BUTTON'}}));\n"
        + "onKeyDown(event({target: {tagName: 'DIV',\n"
        + "  isContentEditable: true}}));\n"
        + "onKeyDown(event({target: {tagName: 'BODY'}, metaKey: true}));\n"
        + "state.movementRunning = false;\n"
        + "onKeyDown(event({target: {tagName: 'BODY'}}));\n"
        + "console.log(JSON.stringify({toggles: toggles,\n"
        + "  prevented: prevented}));"
    )
    assert run_app_js(statements) == {"toggles": 1, "prevented": 1}


def test_on_key_down_escape_cancels_menu_edit_and_route_form():
    statements = (
        js_page()
        + "const calls = [];\n"
        + "closeRowMenu = function () { calls.push('menu'); };\n"
        + "cancelEdit = function () { calls.push('edit'); };\n"
        + "cancelRouteForm = function () { calls.push('route'); };\n"
        + "let prevented = 0;\n"
        + "onKeyDown({key: 'Escape', preventDefault: function () {\n"
        + "  prevented += 1; }});\n"
        + "console.log(JSON.stringify({calls: calls, prevented: prevented}));"
    )
    assert run_app_js(statements) == {
        "calls": ["menu", "edit", "route"],
        "prevented": 0,
    }


def test_phase_four_controls_are_wired_in_init():
    js = read_app_js()
    wiring = js[js.index("function init()"):]
    assert "initMapSplitter();" in wiring
    assert "initFileDrop();" in wiring
    assert "document.addEventListener('keydown', onKeyDown)" in wiring
    assert "document.addEventListener('keydown', function (event) {" not in js


# --- Chunk 5B: speed cap, step interval, routing profile, remaining
# distance and ETA, per-device status and apply-to-all -------------------


def test_index_has_step_interval_and_routing_profile_controls():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="movement-step-seconds" type="number" min="1" max="10"' in html
    assert 'id="movement-routing-profile"' in html
    assert '>Driving (OSRM)<' in html
    assert '>Walking (OSM.de)<' in html
    assert '>Cycling (OSM.de)<' in html
    assert '>Custom URL<' in html
    # Step interval sits below the drift toggle; the profile sits above
    # the routing server field it feeds.
    assert html.index('id="movement-drift"') < html.index(
        'id="movement-step-seconds"')
    assert html.index('id="movement-routing-profile"') < html.index(
        'id="movement-routing-url"')
    assert 'id="apply-all-row"' in html
    assert 'id="apply-all-devices"' in html
    assert 'Apply to all connected devices' in html


def test_chunk_5b_controls_are_wired_in_init():
    js = read_app_js()
    wiring = js[js.index("function init()"):]
    assert ("byId('movement-step-seconds').addEventListener('change', "
            "onMovementSimulationStepChange)" in wiring)
    assert ("byId('movement-routing-profile').addEventListener('change', "
            "onRoutingProfileChange)" in wiring)
    assert ("byId('apply-all-devices').addEventListener('change', "
            "onApplyAllDevicesChange)" in wiring)
    assert "function refreshDeviceStatuses" in js


def test_speed_cap_is_160():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="movement-speed" type="number" min="0.5" max="160"' in html
    js = read_app_js()
    assert "speed > 160" in js
    assert "speed > 40" not in js
    assert "between 0.5 and 160 km/h" in js


def test_start_movement_simulation_accepts_160_and_rejects_161():
    statements = (
        js_page("'movement-speed': el({value: '160'}),\n"
                "  'movement-loop': el({checked: false}),\n"
                "  'movement-natural': el({checked: false}),\n"
                "  'movement-drift': el({checked: false})")
        + "const calls = [];\n"
        + "state.devices = [{name: 'iPhone', udid: 'UDID'}];\n"
        + "state.selectedUdid = 'UDID';\n"
        + "window.pywebview = {api: {start_movement_simulation: function () {\n"
        + "  calls.push(Array.prototype.slice.call(arguments));\n"
        + "  return Promise.resolve({ok: true, data: {running: false}});\n"
        + "  }}};\n"
        + "startMovementSimulation();\n"
        + "byId('movement-speed').value = '161';\n"
        + "startMovementSimulation();\n"
        + "const rejected = logLatest();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({calls: calls, rejected: rejected}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert len(result["calls"]) == 1
    assert result["calls"][0][1] == "160"
    assert "0.5 and 160" in result["rejected"]


def test_apply_prefs_restores_speed_step_profile_and_apply_all():
    statements = (
        js_page("'movement-speed': el(),\n"
                "  'movement-step-seconds': el(),\n"
                "  'movement-routing-profile': el(),\n"
                "  'apply-all-devices': el()")
        + "global.localStorage = {data: {},\n"
        + "  getItem: function (k) { return this.data[k] || null; },\n"
        + "  setItem: function (k, v) { this.data[k] = v; }};\n"
        + "localStorage.setItem('set-geo-loc-prefs', JSON.stringify({\n"
        + "  movementSpeed: 120, movementStepSeconds: 5,\n"
        + "  routingProfile: 'bike', applyAllDevices: true}));\n"
        + "applyPrefs();\n"
        + "console.log(JSON.stringify({\n"
        + "  speed: byId('movement-speed').value,\n"
        + "  step: byId('movement-step-seconds').value,\n"
        + "  profile: byId('movement-routing-profile').value,\n"
        + "  applyAll: state.applyAllDevices,\n"
        + "  checked: byId('apply-all-devices').checked}));"
    )
    assert run_app_js(statements) == {
        "speed": "120", "step": "5", "profile": "bike",
        "applyAll": True, "checked": True,
    }


def test_step_change_validates_saves_and_pushes_while_running():
    statements = (
        js_page("'movement-step-seconds': el({value: '5'}),\n"
                "  'movement-status': el()")
        + "global.localStorage = {data: {},\n"
        + "  getItem: function (k) { return this.data[k] || null; },\n"
        + "  setItem: function (k, v) { this.data[k] = v; }};\n"
        + "const calls = [];\n"
        + "window.pywebview = {api: {\n"
        + "  set_movement_simulation_step_seconds: function (v) {\n"
        + "    calls.push(v);\n"
        + "    return Promise.resolve({ok: true, data: {running: true,\n"
        + "      current: {lat: 35.0, lon: 139.0}, distance_m: 5,\n"
        + "      elapsed_s: 3, following_roads: false, paused: false}});\n"
        + "  }}};\n"
        + "onMovementSimulationStepChange();\n"
        + "const idle = calls.length;\n"
        + "state.movementRunning = true;\n"
        + "byId('movement-step-seconds').value = '11';\n"
        + "onMovementSimulationStepChange();\n"
        + "const invalid = calls.length;\n"
        + "byId('movement-step-seconds').value = '5';\n"
        + "onMovementSimulationStepChange();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({idle: idle, invalid: invalid,\n"
        + "    calls: calls, prefs: JSON.parse("
        + "localStorage.data['set-geo-loc-prefs'])}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    # Not running: only remembered. Out of range: rejected without a call.
    assert result["idle"] == 0
    assert result["invalid"] == 0
    assert result["calls"] == ["5"]
    assert result["prefs"]["movementStepSeconds"] == 5


def test_start_movement_simulation_passes_step_seconds_only_when_non_default():
    statements = (
        js_page("'movement-speed': el({value: '10'}),\n"
                "  'movement-step-seconds': el({value: '3'}),\n"
                "  'movement-loop': el({checked: false}),\n"
                "  'movement-natural': el({checked: false}),\n"
                "  'movement-drift': el({checked: false})")
        + "const calls = [];\n"
        + "state.devices = [{name: 'iPhone', udid: 'UDID'}];\n"
        + "state.selectedUdid = 'UDID';\n"
        + "window.pywebview = {api: {start_movement_simulation: function () {\n"
        + "  calls.push(Array.prototype.slice.call(arguments));\n"
        + "  return Promise.resolve({ok: true, data: {running: false}});\n"
        + "  }}};\n"
        + "startMovementSimulation();\n"
        + "byId('movement-step-seconds').value = '5';\n"
        + "startMovementSimulation();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({calls: calls}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    default_call, custom_call = result["calls"]
    # The default interval keeps the 9-argument shape; a non-default one
    # appends step_seconds as the tenth.
    assert len(default_call) == 9
    assert len(custom_call) == 10
    assert custom_call[9] == "5"


def test_routing_profile_change_calls_backend_and_fills_url():
    statements = (
        js_page("'movement-routing-profile': el({value: 'bike'}),\n"
                "  'movement-routing-url': el()")
        + "global.localStorage = {data: {},\n"
        + "  getItem: function (k) { return this.data[k] || null; },\n"
        + "  setItem: function (k, v) { this.data[k] = v; }};\n"
        + "const calls = [];\n"
        + "window.pywebview = {api: {set_routing_profile: function (p) {\n"
        + "  calls.push(p);\n"
        + "  return Promise.resolve({ok: true,\n"
        + "    data: {profile: 'bike', url: 'https://routing.example/bike'}});\n"
        + "  }}};\n"
        + "onRoutingProfileChange();\n"
        + "byId('movement-routing-profile').value = 'custom';\n"
        + "onRoutingProfileChange();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({calls: calls,\n"
        + "    url: byId('movement-routing-url').value,\n"
        + "    prefs: JSON.parse(localStorage.data['set-geo-loc-prefs']),\n"
        + "    status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    # The custom choice is only remembered; it never reaches the backend.
    assert result["calls"] == ["bike"]
    assert result["url"] == "https://routing.example/bike"
    assert result["prefs"]["routingProfile"] == "custom"
    assert result["prefs"]["routingUrl"] == "https://routing.example/bike"
    assert result["status"] == "Routing profile: bike."


def test_routing_url_change_marks_a_known_profile_as_custom():
    statements = (
        js_page("'movement-routing-profile': el({value: 'bike'}),\n"
                "  'movement-routing-url': el({value: 'https://mine.example/route'})")
        + "global.localStorage = {data: {},\n"
        + "  getItem: function (k) { return this.data[k] || null; },\n"
        + "  setItem: function (k, v) { this.data[k] = v; }};\n"
        + "window.pywebview = {api: {set_routing_url: function (url) {\n"
        + "  return Promise.resolve({ok: true, data: {url: url}});\n"
        + "  }}};\n"
        + "onRoutingUrlChange();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    profile: byId('movement-routing-profile').value,\n"
        + "    prefs: JSON.parse(localStorage.data['set-geo-loc-prefs'])}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["profile"] == "custom"
    assert result["prefs"]["routingProfile"] == "custom"


def test_movement_line_shows_remaining_distance_and_eta():
    statements = (
        js_page("'movement-status': el()")
        + "updateMovementSimulationLine({running: true, paused: false,\n"
        + "  current: {lat: 35.0, lon: 139.0}, distance_m: 500,\n"
        + "  elapsed_s: 90, following_roads: true,\n"
        + "  remaining_m: 1250, eta_s: 450});\n"
        + "const withEta = byId('movement-status').textContent;\n"
        + "updateMovementSimulationLine({running: true, paused: false,\n"
        + "  current: {lat: 35.0, lon: 139.0}, distance_m: 500,\n"
        + "  elapsed_s: 90, following_roads: true,\n"
        + "  remaining_m: 250, eta_s: null});\n"
        + "const noEta = byId('movement-status').textContent;\n"
        + "updateMovementSimulationLine({running: true, paused: false,\n"
        + "  current: {lat: 35.0, lon: 139.0}, distance_m: 500,\n"
        + "  elapsed_s: 90, following_roads: true,\n"
        + "  remaining_m: null, eta_s: null});\n"
        + "const freeRoam = byId('movement-status').textContent;\n"
        + "console.log(JSON.stringify({withEta: withEta, noEta: noEta,\n"
        + "  freeRoam: freeRoam}));"
    )
    result = run_app_js(statements)
    # The existing prefix is untouched; the suffix carries the remaining
    # distance and, when known, the ETA.
    assert result["withEta"] == (
        "Running (following roads) - 0.50 km, 01:30"
        " \u00b7 1.25 km left (ETA 07:30)")
    assert result["noEta"] == (
        "Running (following roads) - 0.50 km, 01:30 \u00b7 250 m left")
    assert result["freeRoam"] == (
        "Running (following roads) - 0.50 km, 01:30")


def test_device_label_shows_status_tags():
    statements = (
        js_page()
        + "state.deviceStatuses = {'u1': {simulating: true},\n"
        + "  'u2': {simulating: false}};\n"
        + "console.log(JSON.stringify([\n"
        + "  deviceLabel({udid: 'u1', name: 'A'}),\n"
        + "  deviceLabel({udid: 'u2', name: 'B'}),\n"
        + "  deviceLabel({udid: 'u3', name: 'C'})]));"
    )
    assert run_app_js(statements) == [
        "A - [simulating]", "B - [location set]", "C",
    ]


def test_render_devices_toggles_apply_all_row():
    statements = (
        js_page("'device-select': el(),\n"
                "  'apply-all-row': (function () {\n"
                "    const set = new Set(['hidden']);\n"
                "    return el({classList: {\n"
                "      add: function (c) { set.add(c); },\n"
                "      remove: function (c) { set.delete(c); },\n"
                "      toggle: function (c, on) {\n"
                "        if (on) { set.add(c); } else { set.delete(c); } },\n"
                "      contains: function (c) { return set.has(c); }},\n"
                "      has: function (c) { return set.has(c); }});\n"
                "  })(),\n"
                "  'apply-all-devices': el({checked: false})")
        + "state.devices = [{name: 'one', udid: 'u1'}];\n"
        + "renderDevices();\n"
        + "const oneHidden = byId('apply-all-row').has('hidden');\n"
        + "state.devices = [{name: 'one', udid: 'u1'},\n"
        + "  {name: 'two', udid: 'u2'}];\n"
        + "state.applyAllDevices = true;\n"
        + "renderDevices();\n"
        + "const twoHidden = byId('apply-all-row').has('hidden');\n"
        + "console.log(JSON.stringify({oneHidden: oneHidden,\n"
        + "  twoHidden: twoHidden,\n"
        + "  checked: byId('apply-all-devices').checked}));"
    )
    assert run_app_js(statements) == {
        "oneHidden": True, "twoHidden": False, "checked": True,
    }


def test_apply_location_uses_set_location_all_when_enabled():
    statements = (
        js_page()
        + "state.devices = [{name: 'a', udid: 'u1'},\n"
        + "  {name: 'b', udid: 'u2'}];\n"
        + "state.selectedUdid = 'u1';\n"
        + "state.applyAllDevices = true;\n"
        + "const single = [];\n"
        + "const all = [];\n"
        + "window.pywebview = {api: {\n"
        + "  set_location: function () { single.push(\n"
        + "    Array.prototype.slice.call(arguments));\n"
        + "    return Promise.resolve({ok: true}); },\n"
        + "  set_location_all: function (id) { all.push(id);\n"
        + "    return Promise.resolve({ok: true, data: {applied: ['u1', 'u2'],\n"
        + "      errors: {u2: 'nope'}}}); }}};\n"
        + "reloadLocations = function () { return Promise.resolve(); };\n"
        + "refreshDevicePosition = function () { return Promise.resolve(); };\n"
        + "reloadHistory = function () { return Promise.resolve(); };\n"
        + "applyLocation({id: 'loc-1', name: 'Home', latitude: 35.5,\n"
        + "  longitude: 139.5});\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({all: all, single: single,\n"
        + "    status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["all"] == ["loc-1"]
    assert result["single"] == []
    assert result["status"] == 'Applied "Home" to 2 device(s) (1 failed).'


def test_go_to_uses_set_coordinates_all_when_enabled():
    statements = (
        js_page(TABLE_STUB)
        + "state.devices = [{name: 'a', udid: 'u1'},\n"
        + "  {name: 'b', udid: 'u2'}];\n"
        + "state.selectedUdid = 'u1';\n"
        + "state.applyAllDevices = true;\n"
        + "state.searchPin = {name: 'Tokyo Tower', latitude: 35.5,\n"
        + "  longitude: 139.5};\n"
        + "const single = [];\n"
        + "const all = [];\n"
        + "window.pywebview = {api: {\n"
        + "  set_coordinates: function () { single.push(\n"
        + "    Array.prototype.slice.call(arguments));\n"
        + "    return Promise.resolve({ok: true}); },\n"
        + "  set_coordinates_all: function () { all.push(\n"
        + "    Array.prototype.slice.call(arguments));\n"
        + "    return Promise.resolve({ok: true, data: {applied: ['u1', 'u2'],\n"
        + "      errors: {}}}); },\n"
        + "  device_position: function () {\n"
        + "    return Promise.resolve({ok: true, data: null}); },\n"
        + "  list_history: function () {\n"
        + "    return Promise.resolve({ok: true, data: []}); }}};\n"
        + "reloadHistory = function () { return Promise.resolve(); };\n"
        + "goTo();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({all: all, single: single,\n"
        + "    status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    # The named label travels as the fourth argument; udids stay null so
    # the backend resolves the connected devices itself.
    assert result["all"] == [["35.5", "139.5", None, "Tokyo Tower"]]
    assert result["single"] == []
    assert result["status"] == "Sent 35.5000, 139.5000 to 2 device(s)."


def test_advanced_body_collapses_empty_form_rows_and_removes_double_gap():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    assert ".advanced-body .form-row {" in css
    assert ".advanced-body .form-row:not(:has(> :not(.hidden))) {" in css
    assert ".location-table tbody tr.menu-open {" in css


def test_open_row_menu_highlights_its_row_until_closed():
    statements = (
        js_page()
        + "const classes = new Set();\n"
        + "const row = {classList: {\n"
        + "  add: function (c) { classes.add(c); },\n"
        + "  remove: function (c) { classes.delete(c); }},\n"
        + "  has: function (c) { return classes.has(c); }};\n"
        + "const anchor = {\n"
        + "  getBoundingClientRect: function () {\n"
        + "    return {right: 200, top: 50, bottom: 70}; },\n"
        + "  closest: function (sel) { return sel === 'tr' ? row : null; }};\n"
        + "document.body = {appendChild: function () {}, removeChild: function () {}};\n"
        + "const loc = {id: '1', name: 'Tokyo', latitude: 35.68, longitude: 139.65};\n"
        + "openRowMenu(anchor, loc);\n"
        + "const whileOpen = row.has('menu-open');\n"
        + "closeRowMenu();\n"
        + "const afterClose = row.has('menu-open');\n"
        + "console.log(JSON.stringify({whileOpen: whileOpen, afterClose: afterClose}));"
    )
    result = run_app_js(statements)
    assert result == {"whileOpen": True, "afterClose": False}


# --- Chunk 7: compact toolbar, pin popup, on-map route editing ----------

# A class list that records the `hidden` state for elements created in a
# test (the shared js_page factory does not provide one).
CLASS_LIST_SPY = (
    "(function () {\n"
    "  const set = new Set(['hidden']);\n"
    "  return {add: function (c) { set.add(c); },\n"
    "    remove: function (c) { set.delete(c); },\n"
    "    toggle: function (c, on) {\n"
    "      if (on) { set.add(c); } else { set.delete(c); } },\n"
    "    contains: function (c) { return set.has(c); }};\n"
    "})()"
)

# A document.createElement that records the click handler wired to each
# created node, so a popup's buttons can be pressed in a test.
HANDLER_COLLECTOR = (
    "document.createElement = function (tag) {\n"
    "  const n = el();\n"
    "  n.tag = tag;\n"
    "  n.handlers = {};\n"
    "  n.appendChild = function (c) { n.childNodes.push(c); };\n"
    "  n.addEventListener = function (name, fn) { n.handlers[name] = fn; };\n"
    "  return n;\n"
    "};\n"
)


def test_index_has_compact_filter_toolbar_with_favorites_on_one_row():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert '<div class="filter-toolbar">' in html
    assert 'class="input-clear-wrap filter-input-wrap"' in html
    assert 'id="fav-filter-controls" class="fav-filter-controls hidden"' in html
    assert 'id="tag-filter-bar" class="tag-filter-bar hidden"' in html
    # The filter input and the favorite controls share the toolbar row;
    # the tag bar sits right below it, before the table.
    toolbar = html.index('class="filter-toolbar"')
    fav = html.index('id="fav-filter-controls"')
    tag_bar = html.index('id="tag-filter-bar"')
    assert toolbar < html.index('id="location-filter"') < fav < tag_bar
    assert tag_bar < html.index('class="table-scroll"')


def test_style_has_filter_toolbar_and_map_route_control_rules():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    for rule in (
        ".filter-toolbar {",
        ".filter-input-wrap {",
        ".fav-filter-controls {",
        ".fav-filter-controls.hidden {",
        ".map-route-control {",
        ".map-route-control button {",
        ".map-route-control button.active {",
    ):
        assert rule in css, rule
    # Action popups use a two-column grid instead of wrapping, so every
    # button shares the same vertical edges.
    assert re.search(r"\.popup-actions \{[^}]*display: grid;", css)
    assert re.search(
        r"\.popup-actions \{[^}]*grid-template-columns:", css)


def test_render_tag_filter_bar_splits_favorites_into_the_toolbar():
    statements = (
        js_page(
            "'fav-filter-controls': Object.assign(el({\n"
            "    classList: " + CLASS_LIST_SPY + ",\n"
            "    appendChild: function (n) { this.childNodes.push(n); }\n"
            "  }), {isConnected: true}),\n"
            "  " + TAG_BAR_ELEMENTS
        )
        + "state.allTags = ['home'];\n"
        + "state.totalLocations = 1;\n"
        + "state.favoritesOnly = true;\n"
        + "renderTagFilterBar();\n"
        + "const fav = byId('fav-filter-controls');\n"
        + "const bar = byId('tag-filter-bar');\n"
        + "console.log(JSON.stringify({\n"
        + "  favChips: fav.childNodes.map(function (n) { return n.textContent; }),\n"
        + "  favHidden: fav.classList.contains('hidden'),\n"
        + "  tagChips: bar.childNodes.map(function (n) { return n.textContent; })}));"
    )
    result = run_app_js(statements)
    assert result["favChips"] == ["★ Favorites", "Pin ★ first"]
    assert result["favHidden"] is False
    assert result["tagChips"] == ["home"]


def test_tag_filter_bar_hides_without_tags_when_toolbar_is_present():
    statements = (
        js_page(
            "'fav-filter-controls': Object.assign(el({appendChild: function (n) {\n"
            "    this.childNodes.push(n); }}), {isConnected: true}),\n"
            "  'tag-filter-bar': el({classList: " + CLASS_LIST_SPY + ",\n"
            "    appendChild: function (n) { this.childNodes.push(n); }})\n"
        )
        + "state.allTags = [];\n"
        + "state.totalLocations = 3;\n"
        + "renderTagFilterBar();\n"
        + "const bar = byId('tag-filter-bar');\n"
        + "const fav = byId('fav-filter-controls');\n"
        + "console.log(JSON.stringify({\n"
        + "  barHidden: bar.classList.contains('hidden'),\n"
        + "  tagCount: bar.childNodes.length,\n"
        + "  favCount: fav.childNodes.length}));"
    )
    result = run_app_js(statements)
    assert result == {"barHidden": True, "tagCount": 0, "favCount": 2}


def test_search_pin_popup_offers_pin_actions():
    statements = (
        js_page()
        + HANDLER_COLLECTOR
        + "const calls = [];\n"
        + "goTo = function () { calls.push('go'); };\n"
        + "setDestinationPoint = function (p, l) {\n"
        + "  calls.push(['dest', p.latitude, l]); };\n"
        + "addWaypointPoint = function (p, l) {\n"
        + "  calls.push(['wp', p.latitude, l]); };\n"
        + "clearSearchPin = function () { calls.push('clear'); };\n"
        + "const copied = [];\n"
        + "copyText = function (t) { copied.push(t); return Promise.resolve(); };\n"
        + "state.selectedUdid = null;\n"
        + "const result = {name: 'Tokyo', latitude: 35.681234,\n"
        + "  longitude: 139.767123};\n"
        + "const popup = searchPinPopup(result);\n"
        + "const header = popup.childNodes[0];\n"
        + "const actions = popup.childNodes[1];\n"
        + "const buttons = actions.childNodes;\n"
        + "const withoutDevice = buttons[0].disabled;\n"
        + "state.selectedUdid = 'u';\n"
        + "const withDevice = searchPinPopup(result).childNodes[1]"
        ".childNodes[0].disabled;\n"
        + "buttons[0].handlers.click();\n"
        + "buttons[1].handlers.click();\n"
        + "buttons[2].handlers.click();\n"
        + "buttons[3].handlers.click();\n"
        + "buttons[4].handlers.click();\n"
        + "console.log(JSON.stringify({\n"
        + "  headerCls: header.className,\n"
        + "  title: header.childNodes[0].textContent,\n"
        + "  titleCls: header.childNodes[0].className,\n"
        + "  coords: header.childNodes[1].textContent,\n"
        + "  coordsCls: header.childNodes[1].className,\n"
        + "  cls: actions.className,\n"
        + "  goCls: buttons[0].className,\n"
        + "  labels: buttons.map(function (b) { return b.textContent; }),\n"
        + "  needsDevice: buttons[0].dataset.needsDevice,\n"
        + "  withoutDevice: withoutDevice, withDevice: withDevice,\n"
        + "  calls: calls, copied: copied, status: logLatest()}));"
    )
    result = run_app_js(statements)
    assert result["headerCls"] == "popup-header"
    assert result["title"] == "Tokyo"
    assert result["titleCls"] == "popup-title"
    assert result["coords"] == "35.6812, 139.7671"
    assert result["coordsCls"] == "popup-coords"
    assert result["cls"] == "popup-actions"
    assert result["goCls"] == "primary popup-action-full"
    assert result["labels"] == [
        "Go here", "Set dest", "+ Waypoint", "Copy coords", "Clear pin"]
    assert result["needsDevice"] == "true"
    # Go here needs a device; the pin's other actions do not.
    assert result["withoutDevice"] is True
    assert result["withDevice"] is False
    assert result["calls"] == [
        "go",
        ["dest", 35.681234, "Tokyo"],
        ["wp", 35.681234, "Tokyo"],
        "clear",
    ]
    assert result["copied"] == ["35.681234, 139.767123"]
    assert result["status"] == "Copied coordinates: 35.681234, 139.767123"


def test_draw_search_marker_binds_the_pin_popup():
    statements = (
        js_page()
        + HANDLER_COLLECTOR
        + "const bound = [];\n"
        + "const events = [];\n"
        + "L.circleMarker = function () {\n"
        + "  return {addTo: function () { return this; },\n"
        + "    bindPopup: function (p) { bound.push(p); return this; },\n"
        + "    on: function (name, fn) { events.push(name); }};\n"
        + "};\n"
        + "drawSearchMarker({name: 'Pinned', latitude: 1, longitude: 2});\n"
        + "console.log(JSON.stringify({bound: bound.length,\n"
        + "  isPopup: Boolean(bound[0] && bound[0].childNodes),\n"
        + "  events: events}));"
    )
    result = run_app_js(statements)
    assert result["bound"] == 1
    assert result["isPopup"] is True
    assert result["events"] == ["click"]


def test_reorder_run_waypoint_swaps_bounds_and_pushes_live():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "const pushed = [];\n"
        + "window.pywebview = {api: {\n"
        + "  set_movement_simulation_waypoints: function (wps) {\n"
        + "    pushed.push(wps);\n"
        + "    return Promise.resolve({ok: true, data: {running: true}});\n"
        + "  }}};\n"
        + "state.runWaypoints = [{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4}, {latitude: 5, longitude: 6}];\n"
        + "reorderRunWaypoint(0, 2);\n"
        + "const swapped = state.runWaypoints.slice();\n"
        + "reorderRunWaypoint(-1, 1);\n"
        + "reorderRunWaypoint(0, 9);\n"
        + "reorderRunWaypoint(1, 1);\n"
        + "const unchanged = state.runWaypoints.slice();\n"
        + "state.movementRunning = true;\n"
        + "reorderRunWaypoint(0, 1);\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({swapped: swapped,\n"
        + "    unchanged: unchanged, live: state.runWaypoints,\n"
        + "    pushed: pushed, status: logLatest()}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["swapped"] == [
        {"latitude": 3, "longitude": 4},
        {"latitude": 5, "longitude": 6},
        {"latitude": 1, "longitude": 2},
    ]
    # Out-of-bounds and same-index calls leave the route alone.
    assert result["unchanged"] == result["swapped"]
    assert result["live"] == [
        {"latitude": 5, "longitude": 6},
        {"latitude": 3, "longitude": 4},
        {"latitude": 1, "longitude": 2},
    ]
    assert result["pushed"] == [[[5, 6], [3, 4], [1, 2]]]
    assert result["status"] == "Waypoint order updated."


def test_waypoint_popup_moves_and_removes_the_waypoint():
    statements = (
        js_page()
        + HANDLER_COLLECTOR
        + "const calls = [];\n"
        + "reorderRunWaypoint = function (f, t) {\n"
        + "  calls.push(['reorder', f, t]); };\n"
        + "removeRunWaypoint = function (i) { calls.push(['remove', i]); };\n"
        + "state.runWaypoints = [{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4}];\n"
        + "const first = waypointPopup({latitude: 1, longitude: 2}, 0);\n"
        + "const last = waypointPopup({latitude: 3, longitude: 4}, 1);\n"
        + "const firstButtons = first.childNodes[1].childNodes;\n"
        + "const lastButtons = last.childNodes[1].childNodes;\n"
        + "firstButtons[1].handlers.click();\n"
        + "lastButtons[0].handlers.click();\n"
        + "firstButtons[2].handlers.click();\n"
        + "console.log(JSON.stringify({\n"
        + "  headerCls: first.childNodes[0].className,\n"
        + "  title: first.childNodes[0].childNodes[0].textContent,\n"
        + "  titleCls: first.childNodes[0].childNodes[0].className,\n"
        + "  coords: first.childNodes[0].childNodes[1].textContent,\n"
        + "  coordsCls: first.childNodes[0].childNodes[1].className,\n"
        + "  labels: firstButtons.map(function (b) { return b.textContent; }),\n"
        + "  removeCls: firstButtons[2].className,\n"
        + "  firstEarlier: firstButtons[0].disabled,\n"
        + "  firstLater: firstButtons[1].disabled,\n"
        + "  lastEarlier: lastButtons[0].disabled,\n"
        + "  lastLater: lastButtons[1].disabled,\n"
        + "  calls: calls}));"
    )
    result = run_app_js(statements)
    assert result["headerCls"] == "popup-header"
    assert result["title"] == "Waypoint #1"
    assert result["titleCls"] == "popup-title"
    assert result["coords"] == "1.0000, 2.0000"
    assert result["coordsCls"] == "popup-coords"
    assert result["labels"] == ["↑ Earlier", "↓ Later", "Remove"]
    assert result["removeCls"] == "danger popup-action-full"
    # The first waypoint cannot move earlier, the last cannot move later.
    assert result["firstEarlier"] is True
    assert result["firstLater"] is False
    assert result["lastEarlier"] is False
    assert result["lastLater"] is True
    assert result["calls"] == [
        ["reorder", 0, 1], ["reorder", 1, 0], ["remove", 0]]


def test_toggle_route_draw_mode_and_map_click_appends_waypoints():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "toggleRouteDrawMode();\n"
        + "const enabled = {mode: state.routeDrawMode, status: logLatest()};\n"
        + "onMapClick({latlng: {lat: 10.5, lng: 20.5}});\n"
        + "const drawn = state.runWaypoints.slice();\n"
        + "toggleRouteDrawMode();\n"
        + "const disabled = {mode: state.routeDrawMode, status: logLatest()};\n"
        + "onMapClick({latlng: {lat: 30.123456, lng: 40.654321}});\n"
        + "console.log(JSON.stringify({enabled: enabled, drawn: drawn,\n"
        + "  disabled: disabled, pin: state.searchPin,\n"
        + "  input: byId('search-input').value,\n"
        + "  waypoints: state.runWaypoints}));"
    )
    result = run_app_js(statements)
    assert result["enabled"] == {
        "mode": True,
        "status": "Route draw mode on: click map to add waypoints.",
    }
    assert result["drawn"] == [{"latitude": 10.5, "longitude": 20.5}]
    assert result["disabled"] == {
        "mode": False, "status": "Route draw mode off."}
    # Draw mode off: the click pins a search result again.
    assert result["pin"] == {
        "name": None, "latitude": 30.12346, "longitude": 40.65432}
    assert result["input"] == "30.12346, 40.65432"
    assert result["waypoints"] == [{"latitude": 10.5, "longitude": 20.5}]


# A world-view click or a waypoint drag can report a longitude outside
# [-180, 180] (Leaflet does not wrap its click/drag points); the backend
# rejects those, so the frontend normalizes before it sends them.

def test_normalize_latlng_wraps_longitudes_and_clamps_latitude():
    statements = (
        js_page()
        + "function wrapStub(lat, lng) {\n"
        + "  return {lat: lat, lng: lng,\n"
        + "    wrap: function () { return {lat: lat, lng: -143.4375}; }};\n"
        + "}\n"
        + "console.log(JSON.stringify({\n"
        + "  east: normalizeLatLng({lat: 10, lng: 216.5625}),\n"
        + "  wraps: normalizeLatLng(wrapStub(10, 216.5625)),\n"
        + "  west: normalizeLatLng({lat: -5, lng: -210.25}),\n"
        + "  minus180: normalizeLatLng({lat: 1, lng: -180}),\n"
        + "  plus180: normalizeLatLng({lat: 1, lng: 180}),\n"
        + "  normal: normalizeLatLng({lat: 35.68, lng: 139.76}),\n"
        + "  north: normalizeLatLng({lat: 91, lng: 10}),\n"
        + "  south: normalizeLatLng({lat: -90.5, lng: 10})}));"
    )
    result = run_app_js(statements)
    assert result["east"] == {"lat": 10, "lng": -143.4375}
    assert result["wraps"] == {"lat": 10, "lng": -143.4375}
    assert result["west"] == {"lat": -5, "lng": 149.75}
    # The exact boundaries and in-range values pass through untouched.
    assert result["minus180"] == {"lat": 1, "lng": -180}
    assert result["plus180"] == {"lat": 1, "lng": 180}
    assert result["normal"] == {"lat": 35.68, "lng": 139.76}
    assert result["north"] == {"lat": 90, "lng": 10}
    assert result["south"] == {"lat": -90, "lng": 10}


def test_map_click_wraps_longitude_past_the_antimeridian():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "onMapClick({latlng: {lat: 10, lng: 216.5625}});\n"
        + "const pinned = state.searchPin;\n"
        + "const input = byId('search-input').value;\n"
        + "state.routeDrawMode = true;\n"
        + "onMapClick({latlng: {lat: 5, lng: -210.25}});\n"
        + "console.log(JSON.stringify({pinned: pinned, input: input,\n"
        + "  waypoints: state.runWaypoints}));"
    )
    result = run_app_js(statements)
    assert result["pinned"] == {
        "name": None, "latitude": 10, "longitude": -143.4375}
    assert result["input"] == "10, -143.4375"
    # Draw mode appends the same normalized point as a waypoint.
    assert result["waypoints"] == [{"latitude": 5, "longitude": 149.75}]


def test_waypoint_dragend_wraps_longitude_before_moving():
    statements = (
        js_page()
        + MAP_FIXTURES
        + "const calls = [];\n"
        + "moveRunWaypoint = function (index, latitude, longitude) {\n"
        + "  calls.push([index, latitude, longitude]);\n"
        + "};\n"
        + "const made = [];\n"
        + "L.marker = function (latlng, opts) {\n"
        + "  const marker = {latlng: latlng, opts: opts, handlers: {},\n"
        + "    on: function (name, fn) { marker.handlers[name] = fn; },\n"
        + "    bindPopup: function () { return marker; },\n"
        + "    getLatLng: function () { return {lat: 10, lng: 216.5625}; },\n"
        + "    addTo: function () { return marker; }};\n"
        + "  made.push(marker);\n"
        + "  return marker;\n"
        + "};\n"
        + "L.divIcon = function (opts) { return opts; };\n"
        + "state.runWaypoints = [{latitude: 1, longitude: 2}];\n"
        + "renderWaypointMarkers();\n"
        + "made[0].handlers.dragend();\n"
        + "console.log(JSON.stringify({calls: calls}));"
    )
    result = run_app_js(statements)
    assert result["calls"] == [[0, 10, -143.4375]]


def test_map_route_control_keeps_the_route_actions_on_the_map():
    js = read_app_js()
    assert "position: 'bottomleft'" in js
    assert "map.addControl(new RouteControl())" in js
    assert "disableClickPropagation(container)" in js
    assert "function updateMapRouteControl()" in js
    assert "'Draw route'" in js
    assert "'Done drawing ('" in js
    assert "'Done drawing'" in js
    # The control follows both route changes and the draw toggle.
    render_route = js[js.index("function renderRunRoute"):]
    render_route = render_route[:render_route.index("function updateReverseRouteVisibility")]
    assert "updateMapRouteControl();" in render_route
    toggle = js[js.index("function toggleRouteDrawMode"):]
    toggle = toggle[:toggle.index("function pushRunWaypoints")]
    assert "updateMapRouteControl()" in toggle


# --- Chunk 8: floating on-map draggable waypoint list -------------------

# A document.createElement that records attributes, classes and event
# handlers on each created node, so the floating waypoint list can be
# inspected and its buttons and drag events driven in a test.
WAYPOINT_DOM = (
    "document.createElement = function (tag) {\n"
    "  const n = el();\n"
    "  n.tag = tag;\n"
    "  n.handlers = {};\n"
    "  n.attributes = {};\n"
    "  const classes = new Set();\n"
    "  n.classList = {add: function (c) { classes.add(c); },\n"
    "    remove: function (c) { classes.delete(c); },\n"
    "    toggle: function (c, on) {\n"
    "      if (on) { classes.add(c); } else { classes.delete(c); } },\n"
    "    contains: function (c) { return classes.has(c); }};\n"
    "  n.appendChild = function (c) { n.childNodes.push(c); };\n"
    "  n.addEventListener = function (name, fn) { n.handlers[name] = fn; };\n"
    "  n.setAttribute = function (name, value) {\n"
    "    n.attributes[name] = String(value); };\n"
    "  let text = '';\n"
    "  Object.defineProperty(n, 'textContent', {\n"
    "    get: function () { return text; },\n"
    "    set: function (value) {\n"
    "      text = String(value);\n"
    "      n.childNodes.length = 0; }});\n"
    "  return n;\n"
    "};\n"
)

# The floating route control now stacks a header above the list, so its
# children are found by class instead of by position.
ROUTE_CONTROL_CHILD = (
    "function routeChild(parent, cls) {\n"
    "  return parent.childNodes.filter(function (c) {\n"
    "    return c.className === cls; })[0];\n"
    "}\n"
)


def test_map_route_control_renders_a_floating_waypoint_list():
    statements = (
        js_page()
        + WAYPOINT_DOM
        + ROUTE_CONTROL_CHILD
        + "const emptyContainer = document.createElement('div');\n"
        + "state.runWaypoints = [];\n"
        + "buildMapRouteControl(emptyContainer);\n"
        + "const emptyChildren = emptyContainer.childNodes.map(function (c) {\n"
        + "  return c.className; });\n"
        + "state.runWaypoints = [{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4}];\n"
        + "const container = document.createElement('div');\n"
        + "buildMapRouteControl(container);\n"
        + "const list = routeChild(container, 'map-waypoint-list');\n"
        + "const actions = routeChild(container, 'map-route-actions');\n"
        + "console.log(JSON.stringify({\n"
        + "  emptyChildren: emptyChildren,\n"
        + "  topClasses: container.childNodes.map(function (c) {\n"
        + "    return c.className; }),\n"
        + "  listClass: list.className, listRole: list.attributes.role,\n"
        + "  listMouseDown: typeof list.handlers.mousedown,\n"
        + "  items: list.childNodes.map(function (it) {\n"
        + "    return {cls: it.className, draggable: it.draggable,\n"
        + "      role: it.attributes.role, index: it.dataset.index,\n"
        + "      parts: it.childNodes.map(function (p) {\n"
        + "        return {cls: p.className, text: p.textContent}; }),\n"
        + "      removeCls: it.childNodes[3].className,\n"
        + "      removeLabel: it.childNodes[3].attributes['aria-label'],\n"
        + "      removeTitle: it.childNodes[3].title};\n"
        + "  }),\n"
        + "  actionsClass: actions.className,\n"
        + "  actionClasses: actions.childNodes.map(function (b) {\n"
        + "    return b.className; })}));"
    )
    result = run_app_js(statements)
    # No waypoints: the list is absent and only the action row renders.
    assert result["emptyChildren"] == ["map-route-actions"]
    assert result["topClasses"] == [
        "map-waypoint-header", "map-waypoint-list", "map-route-actions"]
    assert result["listClass"] == "map-waypoint-list"
    assert result["listRole"] == "list"
    assert result["listMouseDown"] == "function"
    assert [it["cls"] for it in result["items"]] == [
        "map-waypoint-item", "map-waypoint-item"]
    assert [it["draggable"] for it in result["items"]] == [True, True]
    assert [it["role"] for it in result["items"]] == ["listitem", "listitem"]
    assert [it["index"] for it in result["items"]] == ["0", "1"]
    first = result["items"][0]
    assert [p["cls"] for p in first["parts"]] == [
        "waypoint-grip", "waypoint-num", "waypoint-coords",
        "waypoint-remove"]
    assert first["parts"][1]["text"] == "1"
    assert first["parts"][2]["text"] == "1.0000, 2.0000"
    assert result["items"][1]["parts"][1]["text"] == "2"
    assert result["items"][1]["parts"][2]["text"] == "3.0000, 4.0000"
    assert first["removeCls"] == "waypoint-remove"
    assert first["parts"][3]["text"] == "\u00d7"
    assert first["removeLabel"] == "Remove waypoint 1"
    assert first["removeTitle"] == "Remove waypoint"
    # Draw always shows; reverse and clear follow the route length.
    assert result["actionsClass"] == "map-route-actions"
    assert result["actionClasses"] == [
        "map-route-draw", "map-route-reverse", "map-route-clear"]


def test_floating_waypoint_list_removes_and_clears():
    statements = (
        js_page()
        + MAP_FIXTURES
        + WAYPOINT_DOM
        + ROUTE_CONTROL_CHILD
        + "state.runWaypoints = [{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4}, {latitude: 5, longitude: 6}];\n"
        + "const container = document.createElement('div');\n"
        + "buildMapRouteControl(container);\n"
        + "const list = routeChild(container, 'map-waypoint-list');\n"
        + "const actions = routeChild(container, 'map-route-actions');\n"
        + "list.childNodes[1].childNodes[3].handlers.click();\n"
        + "const afterRemove = state.runWaypoints.slice();\n"
        + "const clearButton = actions.childNodes.filter(function (b) {\n"
        + "  return b.className === 'map-route-clear'; })[0];\n"
        + "clearButton.handlers.click();\n"
        + "console.log(JSON.stringify({afterRemove: afterRemove,\n"
        + "  afterClear: state.runWaypoints}));"
    )
    result = run_app_js(statements)
    assert result["afterRemove"] == [
        {"latitude": 1, "longitude": 2},
        {"latitude": 5, "longitude": 6},
    ]
    assert result["afterClear"] == []


def test_dragging_a_waypoint_item_reorders_the_route():
    statements = (
        js_page()
        + MAP_FIXTURES
        + WAYPOINT_DOM
        + ROUTE_CONTROL_CHILD
        + "state.runWaypoints = [{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4}, {latitude: 5, longitude: 6}];\n"
        + "const container = document.createElement('div');\n"
        + "buildMapRouteControl(container);\n"
        + "const list = routeChild(container, 'map-waypoint-list');\n"
        + "const source = list.childNodes[2];\n"
        + "const target = list.childNodes[0];\n"
        + "const set = [];\n"
        + "const dataTransfer = {effectAllowed: '', dropEffect: '',\n"
        + "  setData: function (t, v) { set.push([t, v]); },\n"
        + "  getData: function () { return ''; }};\n"
        + "source.handlers.dragstart({dataTransfer: dataTransfer});\n"
        + "const dragging = source.classList.contains('dragging');\n"
        + "target.handlers.dragover({preventDefault: function () {},\n"
        + "  dataTransfer: dataTransfer});\n"
        + "const over = target.classList.contains('drag-over');\n"
        + "target.handlers.dragleave({});\n"
        + "const afterLeave = target.classList.contains('drag-over');\n"
        + "target.handlers.dragover({preventDefault: function () {},\n"
        + "  dataTransfer: dataTransfer});\n"
        + "target.handlers.drop({preventDefault: function () {},\n"
        + "  dataTransfer: dataTransfer});\n"
        + "source.handlers.dragend({});\n"
        + "console.log(JSON.stringify({dragging: dragging, over: over,\n"
        + "  afterLeave: afterLeave, order: state.runWaypoints, set: set,\n"
        + "  effect: dataTransfer.effectAllowed,\n"
        + "  dropEffect: dataTransfer.dropEffect,\n"
        + "  draggingAfter: source.classList.contains('dragging')}));"
    )
    result = run_app_js(statements)
    assert result["dragging"] is True
    assert result["over"] is True
    assert result["afterLeave"] is False
    # Item 2 dropped on item 0: reorderRunWaypoint(2, 0).
    assert result["order"] == [
        {"latitude": 5, "longitude": 6},
        {"latitude": 1, "longitude": 2},
        {"latitude": 3, "longitude": 4},
    ]
    assert result["set"] == [["text/plain", "2"]]
    assert result["effect"] == "move"
    assert result["dropEffect"] == "move"
    assert result["draggingAfter"] is False


def test_map_route_control_has_waypoint_list_propagation_guards():
    js = read_app_js()
    assert "disableScrollPropagation(container)" in js
    assert "let draggedWaypointIndex = null;" in js
    assert "function buildWaypointList(points, simulatingRoute)" in js
    assert "'map-waypoint-list'" in js
    assert "'map-waypoint-item'" in js
    assert "reorderRunWaypoint(fromIndex, toIndex)" in js
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    assert ".map-waypoint-list {" in css
    assert ".map-waypoint-item.dragging {" in css
    assert ".map-waypoint-item.drag-over {" in css


# --- Chunk 12: expand/collapse toggle and live progress marking ---------


def test_floating_waypoint_list_toggles_collapsed_and_expanded():
    statements = (
        js_page()
        + WAYPOINT_DOM
        + ROUTE_CONTROL_CHILD
        + "state.runWaypoints = [{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4}];\n"
        + "const container = document.createElement('div');\n"
        + "routeControlContainer = container;\n"
        + "buildMapRouteControl(container);\n"
        + "const toggleOf = function () {\n"
        + "  const header = routeChild(container, 'map-waypoint-header');\n"
        + "  return header.childNodes[header.childNodes.length - 1]; };\n"
        + "const before = {collapsed: state.waypointListCollapsed,\n"
        + "  list: Boolean(routeChild(container, 'map-waypoint-list')),\n"
        + "  expanded: toggleOf().attributes['aria-expanded'],\n"
        + "  title: toggleOf().title, text: toggleOf().textContent};\n"
        + "toggleOf().handlers.click({stopPropagation: function () {}});\n"
        + "const collapsed = {collapsed: state.waypointListCollapsed,\n"
        + "  list: Boolean(routeChild(container, 'map-waypoint-list')),\n"
        + "  header: Boolean(routeChild(container, 'map-waypoint-header')),\n"
        + "  actions: Boolean(routeChild(container, 'map-route-actions')),\n"
        + "  expanded: toggleOf().attributes['aria-expanded'],\n"
        + "  title: toggleOf().title, text: toggleOf().textContent};\n"
        + "toggleOf().handlers.click({stopPropagation: function () {}});\n"
        + "const expanded = {collapsed: state.waypointListCollapsed,\n"
        + "  list: Boolean(routeChild(container, 'map-waypoint-list'))};\n"
        + "console.log(JSON.stringify({before: before,\n"
        + "  collapsed: collapsed, expanded: expanded}));"
    )
    result = run_app_js(statements)
    assert result["before"] == {
        "collapsed": False,
        "list": True,
        "expanded": "true",
        "title": "Collapse waypoints",
        "text": "\u25be",
    }
    # Collapsing hides only the list; the header and the action row stay.
    assert result["collapsed"] == {
        "collapsed": True,
        "list": False,
        "header": True,
        "actions": True,
        "expanded": "false",
        "title": "Expand waypoints",
        "text": "\u25b8",
    }
    assert result["expanded"] == {"collapsed": False, "list": True}


def test_route_progress_label_names_the_active_leg():
    statements = (
        js_page()
        + "const labels = {};\n"
        + "state.movementRunning = false;\n"
        + "state.runWaypoints = [{latitude: 1, longitude: 2}];\n"
        + "labels.idle = routeProgressLabel();\n"
        + "state.movementRunning = true;\n"
        + "state.routeWaypoints = [{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4}, {latitude: 5, longitude: 6}];\n"
        + "state.routeIndex = 0; labels.first = routeProgressLabel();\n"
        + "state.routeIndex = 1; labels.middle = routeProgressLabel();\n"
        + "state.routeIndex = -1; labels.loop = routeProgressLabel();\n"
        + "state.routeIndex = 1; state.movementPaused = true;\n"
        + "labels.paused = routeProgressLabel();\n"
        + "console.log(JSON.stringify(labels));"
    )
    result = run_app_js(statements)
    assert result["idle"] == "Waypoints (1)"
    assert result["first"] == "Moving: Start \u2192 #1"
    assert result["middle"] == "Moving: #1 \u2192 #2"
    assert result["loop"] == "Moving: #3 \u2192 Start"
    assert result["paused"] == "Paused: #1 \u2192 #2"


def test_sync_route_progress_keeps_names_and_clears_on_stop():
    statements = (
        js_page()
        + "state.routeWaypoints = [{latitude: 1, longitude: 2, name: 'Cafe'}];\n"
        + "state.runWaypoints = [{latitude: 3, longitude: 4, name: 'Park'}];\n"
        + "syncRouteProgress({running: true, route_index: 1, route_waypoints: [\n"
        + "  {lat: 1, lon: 2}, {lat: 3, lon: 4}, {lat: 5, lon: 6}]});\n"
        + "const running = {routeWaypoints: state.routeWaypoints,\n"
        + "  routeIndex: state.routeIndex};\n"
        + "syncRouteProgress({running: true,\n"
        + "  route_waypoints: [{lat: 9, lon: 9}]});\n"
        + "const missingIndex = {routeWaypoints: state.routeWaypoints,\n"
        + "  routeIndex: state.routeIndex};\n"
        + "syncRouteProgress({running: false});\n"
        + "const stopped = {routeWaypoints: state.routeWaypoints,\n"
        + "  routeIndex: state.routeIndex};\n"
        + "console.log(JSON.stringify({running: running,\n"
        + "  missingIndex: missingIndex, stopped: stopped}));"
    )
    result = run_app_js(statements)
    # Names follow the same coordinates; new points have none.
    assert result["running"] == {
        "routeWaypoints": [
            {"latitude": 1, "longitude": 2, "name": "Cafe"},
            {"latitude": 3, "longitude": 4, "name": "Park"},
            {"latitude": 5, "longitude": 6},
        ],
        "routeIndex": 1,
    }
    assert result["missingIndex"] == {
        "routeWaypoints": [{"latitude": 9, "longitude": 9}],
        "routeIndex": 0,
    }
    assert result["stopped"] == {"routeWaypoints": [], "routeIndex": None}


def test_floating_waypoint_list_marks_live_progress_and_clears_on_stop():
    statements = (
        js_page()
        + WAYPOINT_DOM
        + ROUTE_CONTROL_CHILD
        + "const snap = function () {\n"
        + "  const container = document.createElement('div');\n"
        + "  buildMapRouteControl(container);\n"
        + "  const header = routeChild(container, 'map-waypoint-header');\n"
        + "  const list = routeChild(container, 'map-waypoint-list');\n"
        + "  return {simulating: container.classList.contains('simulating'),\n"
        + "    paused: container.classList.contains('paused'),\n"
        + "    dot: Boolean(routeChild(header, 'route-live-dot')),\n"
        + "    title: routeChild(header, 'map-waypoint-title').textContent,\n"
        + "    items: list ? list.childNodes.map(function (it) {\n"
        + "      return {cls: it.className, num: it.childNodes[1].textContent,\n"
        + "        badge: it.childNodes[2].textContent, draggable: it.draggable,\n"
        + "        visited: it.classList.contains('visited'),\n"
        + "        activeTarget: it.classList.contains('active-target'),\n"
        + "        removeDisabled: Boolean(\n"
        + "          it.childNodes[it.childNodes.length - 1].disabled)};\n"
        + "    }) : []};\n"
        + "};\n"
        + "state.runWaypoints = [{latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4}, {latitude: 5, longitude: 6}];\n"
        + "state.movementRunning = true;\n"
        + "state.routeWaypoints = state.runWaypoints.slice();\n"
        + "state.routeIndex = 1;\n"
        + "const active = snap();\n"
        + "state.movementPaused = true;\n"
        + "const paused = snap();\n"
        + "state.movementRunning = false;\n"
        + "state.movementPaused = false;\n"
        + "state.routeWaypoints = [];\n"
        + "state.routeIndex = null;\n"
        + "const stopped = snap();\n"
        + "console.log(JSON.stringify({active: active, paused: paused,\n"
        + "  stopped: stopped}));"
    )
    result = run_app_js(statements)
    active = result["active"]
    assert active["simulating"] is True
    assert active["paused"] is False
    assert active["dot"] is True
    assert active["title"] == "Moving: #1 \u2192 #2"
    assert [it["cls"] for it in active["items"]] == [
        "map-waypoint-item", "map-waypoint-item", "map-waypoint-item"]
    assert [it["visited"] for it in active["items"]] == [True, False, False]
    assert [it["activeTarget"] for it in active["items"]] == [
        False, True, False]
    assert [it["num"] for it in active["items"]] == ["\u2713", "2", "3"]
    assert [it["badge"] for it in active["items"]] == ["", "\u2192", ""]
    assert [it["draggable"] for it in active["items"]] == [False, True, True]
    assert [it["removeDisabled"] for it in active["items"]] == [
        True, False, False]

    assert result["paused"]["paused"] is True
    assert result["paused"]["title"] == "Paused: #1 \u2192 #2"

    # Stopping clears the marking: no simulating class, no visited rows.
    assert result["stopped"]["simulating"] is False
    assert result["stopped"]["dot"] is False
    assert result["stopped"]["title"] == "Waypoints (3)"
    assert [it["cls"] for it in result["stopped"]["items"]] == [
        "map-waypoint-item", "map-waypoint-item", "map-waypoint-item"]
    assert [it["visited"] for it in result["stopped"]["items"]] == [
        False, False, False]
    assert [it["activeTarget"] for it in result["stopped"]["items"]] == [
        False, False, False]


# --- Chunk 9: UI taste precision (popups, concentric radii, alignment) ---


def test_style_has_popup_chrome_and_concentric_action_grid():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    for rule in (
        ".leaflet-popup-content-wrapper {",
        ".leaflet-popup-content {",
        ".leaflet-popup-tip {",
        ".leaflet-popup-close-button {",
        ".popup-header {",
        ".popup-title {",
        ".popup-coords {",
        ".popup-actions {",
        ".popup-actions button {",
        ".popup-action-full {",
    ):
        assert rule in css, rule
    # The card and its buttons are concentric: 12 - 8 = 4.
    wrapper = css[css.index(".leaflet-popup-content-wrapper {"):
                 css.index(".leaflet-popup-content {")]
    assert "border: 1px solid var(--panel-border);" in wrapper
    assert "border-radius: 12px;" in wrapper
    assert "padding: 8px;" in wrapper
    # Leaflet's bulky default margin is removed and a min width is set.
    content = css[css.index(".leaflet-popup-content {"):
                  css.index(".leaflet-popup-tip {")]
    assert "margin: 0;" in content
    assert "min-width: 196px;" in content
    # The header keeps its title clear of Leaflet's close button.
    header = css[css.index(".popup-header {"):]
    assert "padding-right: 20px;" in header[:header.index("}")]
    # The action grid stretches every button to a shared column edge.
    assert re.search(r"\.popup-actions \{[^}]*display: grid;", css)
    assert re.search(
        r"\.popup-actions \{[^}]*"
        r"grid-template-columns: repeat\(2, minmax\(0, 1fr\)\);", css)
    buttons = css[css.index(".popup-actions button {"):
                  css.index(".popup-action-full {")]
    assert "width: 100%;" in buttons
    assert "border-radius: 4px;" in buttons
    full = css[css.index(".popup-action-full {"):]
    assert "grid-column: 1 / -1;" in full[:full.index("}")]


def test_style_has_concentric_radii_across_containers():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")

    def block(selector, end):
        text = css[css.index(selector):]
        return text[:text.index(end)]

    row_menu = block(".row-menu {", ".row-menu button {")
    assert "border-radius: 10px;" in row_menu
    assert "padding: 4px;" in row_menu
    assert "border-radius: 6px;" in block(
        ".row-menu button {", "/* Route actions")

    route = block(".map-route-control {", ".map-route-actions {")
    assert "border-radius: 10px;" in route
    assert "padding: 4px;" in route
    assert "border-radius: 6px;" in block(
        ".map-waypoint-item {", ".map-waypoint-item.dragging")
    assert "border-radius: 6px;" in block(
        ".map-route-control button {", ".map-route-control button:hover")

    advanced = block(".advanced-settings {", ".advanced-summary {")
    assert "border-radius: 12px;" in advanced
    assert "padding: 6px;" in advanced

    for selector in (".panel {", ".table-panel {"):
        panel = block(selector, "}")
        assert "border-radius: 16px;" in panel
        assert "padding: 10px;" in panel
    assert "border-radius: 6px;" in block("\n.map {", "}")


def test_style_right_aligns_numeric_headers_and_stretches_row_buttons():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    assert ".location-table th.col-coord," in css
    assert ".location-table th.col-clock {" in css
    clock = css[css.index(".location-table th.col-clock {"):]
    assert "text-align: right;" in clock[:clock.index("}")]
    form_row = css[css.index(".advanced-body .form-row > button {"):]
    assert "width: 100%;" in form_row[:form_row.index("}")]
    sidebar = css[css.index(".sidebar {"):]
    assert "overscroll-behavior: contain;" in sidebar[:sidebar.index("}")]
    scroll = css[css.index(".table-scroll {"):]
    assert "overscroll-behavior: contain;" in scroll[:scroll.index("}")]
    toggle = css[css.index(".toggle-row {"):]
    assert "gap: 8px;" in toggle[:toggle.index("}")]


def test_style_lines_up_waypoint_columns_and_filter_chips():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")

    def block(selector):
        text = css[css.index(selector):]
        return text[:text.index("}")]

    assert "width: 12px;" in block(".waypoint-grip {")
    assert "width: 16px;" in block(".waypoint-num {")
    assert "font-variant-numeric: tabular-nums;" in block(".waypoint-num {")
    assert "min-width: 0;" in block(".waypoint-coords {")
    assert "width: 18px;" in block(".map-route-control .waypoint-remove {")
    chip = block(".filter-chip {")
    assert "min-height: 28px;" in chip
    assert "display: inline-flex;" in chip
    assert "align-items: center;" in chip
    # The name cell is a flex row and the tags share the name's left edge.
    name_row = css[css.index(".location-name-row {"):
                   css.index(".location-name {")]
    assert "display: flex;" in name_row
    fav = block(".fav-toggle {")
    assert "width: 18px;" in fav
    assert "flex-shrink: 0;" in fav
    tags = block(".location-tags {")
    assert "padding-left: 24px;" in tags


def test_map_popup_options_autopan_reach_every_bind_popup():
    js = read_app_js()
    assert "const MAP_POPUP_OPTIONS = {" in js
    assert "autoPan: true," in js
    assert "autoPanPaddingTopLeft: [16, 16]," in js
    assert "autoPanPaddingBottomRight: [16, 16]," in js
    assert "maxWidth: 260," in js
    assert "minWidth: 196," in js
    for call in (
        "marker.bindPopup(markerPopup(location), MAP_POPUP_OPTIONS)",
        "searchMarker.bindPopup(searchPinPopup(result), MAP_POPUP_OPTIONS)",
        "marker.bindPopup(waypointPopup(point, index, displayNumber),\n"
        "        MAP_POPUP_OPTIONS)",
    ):
        assert call in js, call


def test_fit_helpers_reserve_the_route_control_height():
    js = read_app_js()
    assert "function mapFitOptions(extra)" in js
    assert "map.fitBounds(bounds, mapFitOptions({ maxZoom: 12 }))" in js
    assert "map.fitBounds(L.latLngBounds(pairs), mapFitOptions(options))" in js
    # focusLocation keeps its exact existing fit.
    assert "fitBounds(L.latLngBounds(points), {maxZoom: 14})" in js


def test_map_fit_options_fall_back_and_measure_the_route_control():
    statements = (
        js_page()
        + "routeControlContainer = null;\n"
        + "const plain = mapFitOptions({maxZoom: 12});\n"
        + "routeControlContainer = {offsetHeight: 120};\n"
        + "const withControl = mapFitOptions({});\n"
        + "routeControlContainer = {offsetHeight: 0};\n"
        + "const zeroHeight = mapFitOptions({});\n"
        + "console.log(JSON.stringify({plain: plain,\n"
        + "  withControl: withControl, zeroHeight: zeroHeight}));"
    )
    result = run_app_js(statements)
    assert result["plain"] == {"maxZoom": 12, "padding": [30, 30]}
    assert result["withControl"] == {
        "paddingTopLeft": [30, 30],
        "paddingBottomRight": [30, 136],
    }
    assert result["zeroHeight"] == {"padding": [30, 30]}


def test_location_row_puts_the_star_before_the_name():
    statements = (
        js_page(TABLE_STUB)
        + CREATED_COLLECTOR
        + "state.locations = [{id: 'a', name: 'Home', latitude: 1,\n"
        + "  longitude: 2, utc_offset_minutes: 540, timezone: 'Asia/Tokyo',\n"
        + "  favorite: true, tags: ['work']}];\n"
        + "renderLocations();\n"
        + "const row = created.filter(function (n) {\n"
        + "  return n.className &&\n"
        + "    n.className.indexOf('location-name-row') >= 0;\n"
        + "})[0];\n"
        + "const name = created.filter(function (n) {\n"
        + "  return n.className === 'location-name';\n"
        + "})[0];\n"
        + "const star = created.filter(function (n) {\n"
        + "  return n.className && n.className.indexOf('fav-toggle') >= 0;\n"
        + "})[0];\n"
        + "console.log(JSON.stringify({\n"
        + "  rowCls: row && row.className,\n"
        + "  first: Boolean(row && row.childNodes[0] === star),\n"
        + "  second: Boolean(row && row.childNodes[1] === name),\n"
        + "  nameText: name && name.textContent,\n"
        + "  starCls: star && star.className}));"
    )
    result = run_app_js(statements)
    assert result["rowCls"] == "location-name-row"
    assert result["first"] is True
    assert result["second"] is True
    assert result["nameText"] == "Home"
    assert result["starCls"] == "fav-toggle active"


def test_center_open_popup_pans_anchor_and_popup_into_center():
    js = read_app_js()
    assert "map.on('popupopen', centerOpenPopup);" in js
    statements = (
        js_page()
        + "const panned = [];\n"
        + "map = {\n"
        + "  getZoom: function () { return 15; },\n"
        + "  project: function (ll, z) { return {x: ll.lng * 100, y: ll.lat * 100}; },\n"
        + "  unproject: function (pt, z) { return {lat: pt[1] / 100, lng: pt[0] / 100}; },\n"
        + "  panTo: function (ll, opts) { panned.push([ll, opts]); },\n"
        + "};\n"
        + "centerOpenPopup({popup: {\n"
        + "  getLatLng: function () { return {lat: 10, lng: 20}; },\n"
        + "  getElement: function () { return {offsetHeight: 160}; },\n"
        + "}});\n"
        + "console.log(JSON.stringify({panned: panned}));"
    )
    result = run_app_js(statements)
    assert result["panned"] == [
        [{"lat": 9.2, "lng": 20}, {"animate": True}],
    ]


def test_removing_waypoint_in_draw_mode_stops_propagation_and_ignores_control_clicks():
    statements = (
        js_page()
        + MAP_FIXTURES
        + WAYPOINT_DOM
        + ROUTE_CONTROL_CHILD
        + "let domStopped = 0;\n"
        + "let leafletStopped = 0;\n"
        + "L.DomEvent = {stopPropagation: function () { leafletStopped += 1; }};\n"
        + "state.routeDrawMode = true;\n"
        + "state.runWaypoints = [\n"
        + "  {latitude: 1, longitude: 2},\n"
        + "  {latitude: 3, longitude: 4},\n"
        + "  {latitude: 5, longitude: 6},\n"
        + "];\n"
        + "const container = document.createElement('div');\n"
        + "buildMapRouteControl(container);\n"
        + "const list = routeChild(container, 'map-waypoint-list');\n"
        + "const removeBtn = list.childNodes[1].childNodes[3];\n"
        + "removeBtn.handlers.click({\n"
        + "  stopPropagation: function () { domStopped += 1; }});\n"
        + "// Even if a control click ever reached onMapClick, it must be ignored.\n"
        + "onMapClick({\n"
        + "  latlng: {lat: 99, lng: 99},\n"
        + "  originalEvent: {target: {closest: function (sel) {\n"
        + "    return sel.indexOf('.leaflet-control') >= 0 ? {} : null; }}},\n"
        + "});\n"
        + "console.log(JSON.stringify({\n"
        + "  domStopped: domStopped,\n"
        + "  leafletStopped: leafletStopped,\n"
        + "  waypoints: state.runWaypoints}));"
    )
    result = run_app_js(statements)
    assert result["domStopped"] == 1
    assert result["leafletStopped"] == 1
    assert result["waypoints"] == [
        {"latitude": 1, "longitude": 2},
        {"latitude": 5, "longitude": 6},
    ]


def test_active_accent_buttons_keep_contrast_on_hover():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    assert ".map-route-control button.active:hover:not(:disabled)" in css
    assert ".tag-pill.active:hover:not(:disabled)" in css
    assert ".filter-chip.active:hover:not(:disabled)" in css


# --- Chunk 11: current device location and row-menu polish -------------


def test_is_current_device_location_matches_id_or_device_point():
    statements = (
        js_page()
        + "const loc = {id: 'loc-1', name: 'Home', latitude: 35.5,\n"
        + "  longitude: 139.5};\n"
        + "state.lastAppliedId = 'loc-1';\n"
        + "const matchById = isCurrentDeviceLocation(loc);\n"
        + "state.lastAppliedId = 'loc-2';\n"
        + "const matchByOtherId = isCurrentDeviceLocation(loc);\n"
        + "state.lastAppliedId = null;\n"
        + "state.devicePosition = {latitude: 35.5, longitude: 139.5};\n"
        + "const matchByCoords = isCurrentDeviceLocation(loc);\n"
        + "state.devicePosition = {latitude: 35.500004, longitude: 139.499999};\n"
        + "const matchNearCoords = isCurrentDeviceLocation(loc);\n"
        + "state.devicePosition = {latitude: 35.6, longitude: 139.5};\n"
        + "const matchFarCoords = isCurrentDeviceLocation(loc);\n"
        + "state.devicePosition = null;\n"
        + "const matchNoLocation = isCurrentDeviceLocation(null);\n"
        + "console.log(JSON.stringify({matchById: matchById,\n"
        + "  matchByOtherId: matchByOtherId,\n"
        + "  matchByCoords: matchByCoords, matchNearCoords: matchNearCoords,\n"
        + "  matchFarCoords: matchFarCoords,\n"
        + "  matchNoLocation: matchNoLocation}));"
    )
    result = run_app_js(statements)
    assert result == {
        "matchById": True,
        "matchByOtherId": False,
        "matchByCoords": True,
        "matchNearCoords": True,
        "matchFarCoords": False,
        "matchNoLocation": False,
    }


def test_marker_popup_badges_and_trims_the_current_device_location():
    statements = (
        js_page()
        + CREATED_COLLECTOR
        + "function parts(popup) {\n"
        + "  return {\n"
        + "    header: popup.childNodes[0].childNodes.map(function (n) {\n"
        + "      return [n.className, n.textContent]; }),\n"
        + "    buttons: popup.childNodes[1].childNodes.map(function (b) {\n"
        + "      return [b.textContent, b.className]; })};\n"
        + "}\n"
        + "state.lastAppliedId = 'loc-1';\n"
        + "const current = parts(markerPopup({id: 'loc-1', name: 'Home',\n"
        + "  latitude: 35.68, longitude: 139.76}));\n"
        + "state.lastAppliedId = 'loc-2';\n"
        + "const other = parts(markerPopup({id: 'loc-1', name: 'Home',\n"
        + "  latitude: 35.68, longitude: 139.76}));\n"
        + "console.log(JSON.stringify({current: current, other: other}));"
    )
    result = run_app_js(statements)
    assert result["current"] == {
        "header": [
            ["popup-title", "Home"],
            ["popup-coords", "35.6800, 139.7600"],
            ["popup-current-badge", "Current device location"],
        ],
        "buttons": [["+ Waypoint", "popup-action-full"]],
    }
    assert result["other"] == {
        "header": [
            ["popup-title", "Home"],
            ["popup-coords", "35.6800, 139.7600"],
        ],
        "buttons": [["Set dest", ""], ["+ Waypoint", ""]],
    }


def test_set_device_position_refreshes_marker_popups():
    statements = (
        js_page()
        + DEVICE_MARKER_STUBS
        + CREATED_COLLECTOR
        + "state.mapLocations = [\n"
        + "  {id: 'loc-1', name: 'Home', latitude: 35.68, longitude: 139.76},\n"
        + "  {id: 'loc-2', name: 'Work', latitude: 1.0, longitude: 2.0},\n"
        + "];\n"
        + "const rebound = [];\n"
        + "markerById = {\n"
        + "  'loc-1': {setPopupContent: function (p) {\n"
        + "    rebound.push(['loc-1', p.childNodes[0].childNodes.length,\n"
        + "      p.childNodes[1].childNodes.map(function (b) {\n"
        + "        return b.textContent; })]); }},\n"
        + "  'loc-2': {bindPopup: function (p) {\n"
        + "    rebound.push(['loc-2', p.childNodes[0].childNodes.length,\n"
        + "      p.childNodes[1].childNodes.map(function (b) {\n"
        + "        return b.textContent; })]); return this; }},\n"
        + "};\n"
        + "setDevicePosition({latitude: 35.68, longitude: 139.76});\n"
        + "console.log(JSON.stringify({rebound: rebound}));"
    )
    result = run_app_js(statements)
    # loc-1 carries the badge and a lone waypoint action; loc-2 keeps the
    # full two-column grid. Both popups are rebuilt from the new point.
    assert result["rebound"] == [
        ["loc-1", 3, ["+ Waypoint"]],
        ["loc-2", 2, ["Set dest", "+ Waypoint"]],
    ]


def test_row_menu_omits_destination_for_the_current_device_location():
    statements = (
        js_page()
        + CREATED_COLLECTOR
        + "document.body = el({appendChild: function (n) {\n"
        + "  this.childNodes.push(n); },\n"
        + "  removeChild: function (n) {\n"
        + "    const i = this.childNodes.indexOf(n);\n"
        + "    if (i >= 0) this.childNodes.splice(i, 1); }});\n"
        + "function menuItems() {\n"
        + "  return document.body.childNodes[0].childNodes.map(function (n) {\n"
        + "    return n.textContent; });\n"
        + "}\n"
        + "state.lastAppliedId = 'loc-1';\n"
        + "openRowMenu(el(), {id: 'loc-1', name: 'Home'});\n"
        + "const current = menuItems();\n"
        + "closeRowMenu();\n"
        + "state.lastAppliedId = null;\n"
        + "openRowMenu(el(), {id: 'loc-1', name: 'Home'});\n"
        + "const other = menuItems();\n"
        + "console.log(JSON.stringify({current: current, other: other}));"
    )
    result = run_app_js(statements)
    assert result["current"] == [
        "Add as waypoint",
        "Edit",
        "Copy coordinates",
        "Remove",
    ]
    assert result["other"] == [
        "Set as destination",
        "Add as waypoint",
        "Edit",
        "Copy coordinates",
        "Remove",
    ]


def test_style_elevates_the_row_menu_and_defines_its_tokens():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")

    def block(selector):
        text = css[css.index(selector):]
        return text[:text.index("}")]

    for token in ("--menu-bg", "--menu-border", "--menu-shadow"):
        assert css.count(token + ":") == 2, token
    assert "--menu-bg: #36363c;" in css
    assert "--menu-border: #52525b;" in css
    assert "--menu-shadow: 0 12px 32px rgba(0, 0, 0, 0.55);" in css
    assert "--menu-bg: #ffffff;" in css
    assert "--menu-border: #c6c6ce;" in css
    assert "--menu-shadow: 0 10px 28px rgba(0, 0, 0, 0.18);" in css

    menu = block(".row-menu {")
    assert "gap: 1px;" in menu
    assert "padding: 4px;" in menu
    assert "background: var(--menu-bg);" in menu
    assert "border: 1px solid var(--menu-border);" in menu
    assert "box-shadow: var(--menu-shadow);" in menu
    assert "border-radius: 10px;" in menu

    buttons = css[css.index(".row-menu button {"):
                  css.index(".row-menu button:hover")]
    assert "border: 0;" in buttons
    assert "background: transparent;" in buttons
    assert "padding: 5px 10px;" in buttons
    assert "border-radius: 6px;" in buttons

    hover = block(".row-menu button:hover:not(:disabled) {")
    assert "background: var(--accent);" in hover
    assert "color: var(--accent-text);" in hover
    remove = block(".row-menu button.remove:hover:not(:disabled) {")
    assert "background: var(--danger);" in remove
    assert "color: #ffffff;" in remove
    # The armed confirm state still wins over the flat base rule.
    assert "button.remove.armed {" in css


# --- reverse geocoding: place names in the UI -------------------------


def test_resolve_place_name_caches_and_deduplicates_in_flight_requests():
    statements = (
        js_page()
        + "const pendingResolvers = [];\n"
        + "const calls = [];\n"
        + "window.pywebview = {api: {reverse_geocode: function (lat, lon) {\n"
        + "  calls.push(lat + ',' + lon);\n"
        + "  return new Promise(function (resolve) {\n"
        + "    pendingResolvers.push(function () {\n"
        + "      resolve({ok: true, data: {name: 'Tokyo Tower, Shibakoen'}});\n"
        + "    });\n"
        + "  });\n"
        + "}}};\n"
        + "let first, second;\n"
        + "resolvePlaceName(35.658581, 139.745433).then(function (n) { first = n; });\n"
        + "resolvePlaceName(35.658581, 139.745433).then(function (n) { second = n; });\n"
        + "setTimeout(function () {\n"
        + "  const inFlight = calls.length;\n"
        + "  const pendingKeys = Object.keys(placeNamePending).length;\n"
        + "  pendingResolvers.forEach(function (r) { r(); });\n"
        + "  setTimeout(function () {\n"
        + "    resolvePlaceName(35.658581, 139.745433).then(function (n) {\n"
        + "      console.log(JSON.stringify({\n"
        + "        inFlight: inFlight, pendingKeys: pendingKeys,\n"
        + "        calls: calls.length, first: first, second: second,\n"
        + "        cached: n, cacheKeys: Object.keys(placeNameCache)}));\n"
        + "    });\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["inFlight"] == 1  # the second request joined the first
    assert result["pendingKeys"] == 1
    assert result["calls"] == 1  # the third call is served by the cache
    assert result["first"] == "Tokyo Tower, Shibakoen"
    assert result["second"] == "Tokyo Tower, Shibakoen"
    assert result["cached"] == "Tokyo Tower, Shibakoen"
    assert result["cacheKeys"] == ["35.6586,139.7454"]


def test_resolve_place_name_is_null_and_silent_without_the_bridge():
    statements = (
        js_page()
        + "window.pywebview = {api: {}};\n"
        + "resolvePlaceName(1, 2).then(function (n) {\n"
        + "  console.log(JSON.stringify({name: n,\n"
        + "    cache: Object.keys(placeNameCache).length,\n"
        + "    pending: Object.keys(placeNamePending).length,\n"
        + "    log: byId('log').childNodes.length}));\n"
        + "});"
    )
    result = run_app_js(statements)
    assert result == {"name": None, "cache": 0, "pending": 0, "log": 0}


def test_resolve_place_name_falls_back_silently_on_failure():
    statements = (
        js_page()
        + "window.pywebview = {api: {reverse_geocode: function () {\n"
        + "  return Promise.resolve({ok: false, error: 'network is down'});\n"
        + "}}};\n"
        + "resolvePlaceName(1, 2).then(function (n) {\n"
        + "  console.log(JSON.stringify({name: n,\n"
        + "    log: byId('log').childNodes.length,\n"
        + "    cache: Object.keys(placeNameCache).length,\n"
        + "    pending: Object.keys(placeNamePending).length}));\n"
        + "});"
    )
    result = run_app_js(statements)
    assert result["name"] is None
    assert result["log"] == 0  # never logs a noisy error to #log
    assert result["cache"] == 0  # a transient failure is not remembered
    assert result["pending"] == 0


def test_map_click_resolves_the_pin_place_name_and_popup():
    statements = (
        js_page("'name': el({value: ''}), 'search-input': el({value: ''})")
        + MAP_FIXTURES
        + CREATED_COLLECTOR
        + "let resolveReverse = null;\n"
        + "window.pywebview = {api: {reverse_geocode: function () {\n"
        + "  return new Promise(function (resolve) { resolveReverse = resolve; });\n"
        + "}}};\n"
        + "onMapClick({latlng: {lat: 35.6586, lng: 139.7454}});\n"
        + "const landed = {pin: {name: state.searchPin.name,\n"
        + "  latitude: state.searchPin.latitude,\n"
        + "  longitude: state.searchPin.longitude}, name: byId('name').value};\n"
        + "const captured = [];\n"
        + "searchMarker.setPopupContent = function (p) { captured.push(p); };\n"
        + "setTimeout(function () {\n"
        + "  resolveReverse({ok: true, data: {name: 'Tokyo Tower, Shibakoen'}});\n"
        + "  setTimeout(function () {\n"
        + "    const popup = captured[0];\n"
        + "    console.log(JSON.stringify({\n"
        + "      landedPin: landed.pin,\n"
        + "      landedName: landed.name,\n"
        + "      pinName: state.searchPin.name,\n"
        + "      field: byId('name').value,\n"
        + "      popupTitle: popup.childNodes[0].childNodes[0].textContent}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    # The pin lands immediately, before the lookup finishes.
    assert result["landedPin"] == {
        "name": None, "latitude": 35.6586, "longitude": 139.7454}
    assert result["landedName"] == ""
    assert result["pinName"] == "Tokyo Tower, Shibakoen"
    assert result["field"] == "Tokyo Tower, Shibakoen"
    assert result["popupTitle"] == "Tokyo Tower, Shibakoen"


def test_resolved_pin_name_never_overwrites_typed_text():
    statements = (
        js_page("'name': el({value: 'My office'})")
        + MAP_FIXTURES
        + "let resolveReverse = null;\n"
        + "window.pywebview = {api: {reverse_geocode: function () {\n"
        + "  return new Promise(function (resolve) { resolveReverse = resolve; });\n"
        + "}}};\n"
        + "pinSearchResult({name: null, latitude: 1.5, longitude: 2.5}, null);\n"
        + "setTimeout(function () {\n"
        + "  resolveReverse({ok: true, data: {name: 'Somewhere'}});\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({field: byId('name').value,\n"
        + "      pinName: state.searchPin.name}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["field"] == "My office"  # text the user typed is kept
    assert result["pinName"] == "Somewhere"  # the pin still learns the name


def test_resolved_pin_name_replaces_the_previous_auto_name():
    statements = (
        js_page("'name': el({value: ''})")
        + MAP_FIXTURES
        + "let resolveReverse = null;\n"
        + "window.pywebview = {api: {reverse_geocode: function () {\n"
        + "  return new Promise(function (resolve) { resolveReverse = resolve; });\n"
        + "}}};\n"
        + "pinSearchResult({name: 'First Place', latitude: 1, longitude: 2}, null);\n"
        + "pinSearchResult({name: null, latitude: 3, longitude: 4}, null);\n"
        + "setTimeout(function () {\n"
        + "  resolveReverse({ok: true, data: {name: 'Second Place'}});\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({field: byId('name').value}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["field"] == "Second Place"


def test_go_to_passes_a_resolved_place_name_as_the_history_label():
    statements = (
        js_page()
        + GO_TO_STUBS
        + "state.searchPin = {name: 'Tokyo Tower', latitude: 35.5,\n"
        + "  longitude: 139.5};\n"
        + "goTo();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({sent: sent}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["sent"] == [["u", "35.5", "139.5", "Tokyo Tower"]]


def test_save_device_position_prefills_a_resolved_place_name():
    statements = (
        js_page("'name': el({value: ''})")
        + MAP_FIXTURES
        + "state.devicePosition = {latitude: 35.1, longitude: 139.1};\n"
        + "window.pywebview = {api: {reverse_geocode: function () {\n"
        + "  return Promise.resolve({ok: true, data: {name: 'Tokyo Tower'}});\n"
        + "}}};\n"
        + "saveDevicePosition();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({field: byId('name').value,\n"
        + "    pinName: state.searchPin.name}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["field"] == "Tokyo Tower"
    assert result["pinName"] == "Tokyo Tower"


def test_waypoint_list_shows_resolved_place_names_with_coordinate_fallback():
    statements = (
        js_page()
        + CREATED_COLLECTOR
        + "placeNameCache[placeNameKey(1, 2)] = 'Cafe, Tokyo';\n"
        + "const named = buildWaypointListItem("
        "{latitude: 1, longitude: 2}, 0, false);\n"
        + "const fallback = buildWaypointListItem("
        "{latitude: 3, longitude: 4}, 1, false);\n"
        + "function coordsOf(item) {\n"
        + "  return item.childNodes.filter(function (c) {\n"
        + "    return c.className === 'waypoint-coords'; })[0];\n"
        + "}\n"
        + "console.log(JSON.stringify({\n"
        + "  namedText: coordsOf(named).textContent,\n"
        + "  namedTitle: coordsOf(named).title,\n"
        + "  fallbackText: coordsOf(fallback).textContent,\n"
        + "  fallbackTitle: coordsOf(fallback).title || null}));"
    )
    result = run_app_js(statements)
    assert result["namedText"] == "Cafe, Tokyo"
    assert result["namedTitle"] == "Cafe, Tokyo (1.0000, 2.0000)"
    assert result["fallbackText"] == "3.0000, 4.0000"
    assert result["fallbackTitle"] is None


def test_route_hint_shows_resolved_place_names_with_coordinate_fallback():
    statements = (
        js_page()
        + "placeNameCache[placeNameKey(35.2, 139.2)] = 'Shibakoen';\n"
        + "state.runWaypoints = [\n"
        + "  {latitude: 35.1, longitude: 139.1, name: 'Tokyo Tower'},\n"
        + "  {latitude: 35.2, longitude: 139.2}];\n"
        + "const hint = routeHint();\n"
        + "state.runWaypoints = [{latitude: 1, longitude: 2,\n"
        + "  name: 'Cafe, Tokyo'}];\n"
        + "const single = routeHint();\n"
        + "state.runWaypoints = [];\n"
        + "console.log(JSON.stringify({hint: hint, single: single,\n"
        + "  empty: routeHint(), label: formatPointLabel(\n"
        + "    {latitude: 5, longitude: 6})}));"
    )
    result = run_app_js(statements)
    assert result["hint"] == "Waypoints: Tokyo Tower > Shibakoen"
    assert result["single"] == "Destination: Cafe, Tokyo"
    assert result["empty"] == "No destination: free roam."
    assert result["label"] == "5.0000, 6.0000"


def test_route_points_receive_background_place_names():
    statements = (
        js_page()
        + "let resolveReverse = null;\n"
        + "window.pywebview = {api: {reverse_geocode: function () {\n"
        + "  return new Promise(function (resolve) { resolveReverse = resolve; });\n"
        + "}}};\n"
        + "setRunWaypoints([{latitude: 35.1, longitude: 139.1}]);\n"
        + "state.routeWaypoints = [{latitude: 35.1, longitude: 139.1}];\n"
        + "const before = state.runWaypoints[0].name || null;\n"
        + "setTimeout(function () {\n"
        + "  resolveReverse({ok: true, data: {name: 'Tokyo Tower'}});\n"
        + "  setTimeout(function () {\n"
        + "    console.log(JSON.stringify({before: before,\n"
        + "      runName: state.runWaypoints[0].name,\n"
        + "      routeName: state.routeWaypoints[0].name}));\n"
        + "  }, 0);\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["before"] is None
    assert result["runName"] == "Tokyo Tower"
    assert result["routeName"] == "Tokyo Tower"
