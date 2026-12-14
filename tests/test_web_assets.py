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
    # The row click must ignore clicks on the row buttons and edit fields.
    assert "event.target.closest('button')" in js
    focus = js[js.index("function focusLocation"):]
    assert "fitBounds(L.latLngBounds(points), {maxZoom: 14})" in focus
    assert "openPopup()" in focus


def test_locate_control_button_on_the_map():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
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


def test_logo_button_is_wired_to_the_log_window():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    wiring = js[js.index("function init()") :]
    assert "byId('open-log').addEventListener('click', openLogWindow)" in wiring
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="open-log"' in html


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
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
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
    assert result["items"] == ["Edit", "Remove"]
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


def test_city_run_line_hides_the_error_text():
    statements = (
        js_page("'city-run-status': el()")
        + "updateCityRunLine({running: false, current: {lat: 35.0, lon: 139.0},\n"
        + "  distance_m: 20, elapsed_s: 30, following_roads: false,\n"
        + "  error: 'boom'});\n"
        + "console.log(JSON.stringify({line: byId('city-run-status').textContent}));"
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
    """Load app.js in node with stub globals, then run statements inside
    its scope; statements must print exactly one JSON line to stdout."""
    script = (
        "const fs = require('fs');\n"
        # coords.js exports via module.exports only while window is
        # undefined, so it must be required BEFORE the window stub.
        "global.parseCoordinates = require('./coords.js').parseCoordinates;\n"
        "global.window = {addEventListener: function () {}};\n"
        # L.Control.extend runs at app.js top level; circleMarker draws pins.
        "global.L = {Control: {extend: function () { return function () {}; }},\n"
        "  circleMarker: function () {"
        " return {addTo: function () { return this; }}; }};\n"
        "eval(fs.readFileSync('app.js', 'utf8') + " + json.dumps(statements)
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
        js_page("'city-run-status': el()")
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
        + "state.cityRunRunning = true;\n"
        + "window.pywebview = {api: {city_run_status: function () {\n"
        + "  return Promise.resolve({ok: true, data: {\n"
        + "    running: true,\n"
        + "    start: {lat: 35.0, lon: 139.0},\n"
        + "    current: {lat: 35.001, lon: 139.001},\n"
        + "    distance_m: 132, elapsed_s: 12, speed_kmh: 10,\n"
        + "    following_roads: true, error: null}});\n"
        + "}}};\n"
        + "pollCityRunStatus();\n"
        + "pollCityRunStatus();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({\n"
        + "    devicePosition: state.devicePosition,\n"
        + "    markerCount: markers.length,\n"
        + "    markerAt: markers.length ? markers[0].latlng : null,\n"
        + "    moves: markers.length ? markers[0].moves : [],\n"
        + "    trailCount: trails.length,\n"
        + "    trailStart: trails.length ? trails[0].points : [],\n"
        + "    trailUpdates: trails.length ? trails[0].updates : [],\n"
        + "    statusLine: byId('city-run-status').textContent}));\n"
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
        js_page("'city-run-status': el(),\n  'city-run-speed': el({value: '10'})")
        + DEVICE_MARKER_STUBS
        + "const views = [];\n"
        + "map.setView = function (latlng, zoom) { views.push([latlng, zoom]); };\n"
        + "state.devices = [{name: 'test device', udid: 'u'}];\n"
        + "state.selectedUdid = 'u';\n"
        + "window.pywebview = {api: {start_city_run: function () {\n"
        + "  return Promise.resolve({ok: true, data: {running: true,\n"
        + "    start: {lat: 35.0, lon: 139.0},\n"
        + "    current: {lat: 35.0, lon: 139.0}, distance_m: 0,\n"
        + "    elapsed_s: 0, speed_kmh: 10, following_roads: true,\n"
        + "    error: null}});\n"
        + "}}};\n"
        + "startCityRun();\n"
        + "setTimeout(function () {\n"
        + "  console.log(JSON.stringify({views: views, follow: followDevice}));\n"
        + "}, 0);"
    )
    result = run_app_js(statements)
    assert result["views"] == [[[35.0, 139.0], 16]]
    assert result["follow"] is True


def test_poll_follows_the_dot_until_a_drag_or_the_stop():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    # The drag handler must be wired to the map, not just defined.
    assert "map.on('dragstart', cancelDeviceFollow)" in js
    statements = (
        js_page("'city-run-status': el()")
        + DEVICE_MARKER_STUBS
        + "const pans = [];\n"
        + "map.panTo = function (latlng) { pans.push(latlng); };\n"
        + "state.cityRunRunning = true;\n"
        + "followDevice = true;\n"
        + "const status = {value: {running: true, current: {lat: 35.0, lon: 139.0}}};\n"
        + "window.pywebview = {api: {city_run_status: function () {\n"
        + "  return Promise.resolve({ok: true, data: Object.assign({\n"
        + "    start: {lat: 35.0, lon: 139.0}, distance_m: 1, elapsed_s: 1,\n"
        + "    speed_kmh: 10, following_roads: true, error: null},\n"
        + "    status.value)});\n"
        + "}}};\n"
        + "pollCityRunStatus();\n"
        + "setTimeout(function () {\n"
        + "  const whileRunning = pans.slice();\n"
        + "  cancelDeviceFollow();\n"
        + "  status.value.current = {lat: 35.1, lon: 139.1};\n"
        + "  pollCityRunStatus();\n"
        + "  setTimeout(function () {\n"
        + "    const afterDrag = pans.slice();\n"
        + "    followDevice = true;\n"
        + "    status.value.running = false;\n"
        + "    pollCityRunStatus();\n"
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
        js_page("'city-run-status': el()")
        + DEVICE_MARKER_STUBS
        + "state.devices = [{name: 'test device', udid: 'u'}];\n"
        + "state.selectedUdid = 'u';\n"
        + "state.cityRunRunning = true;\n"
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
        + "  city_run_status: function () {\n"
        + "    return Promise.resolve({ok: true, data: {\n"
        + "      running: false, start: {lat: 35.0, lon: 139.0},\n"
        + "      current: {lat: 35.0, lon: 139.0}, distance_m: 10,\n"
        + "      elapsed_s: 5, following_roads: false, error: null}});\n"
        + "  }}};\n"
        + "state.nextDevicePos = null;\n"
        + "clearSimulatedLocation();\n"
        + "setTimeout(function () {\n"
        + "  pollCityRunStatus();\n"
        + "  setTimeout(function () {\n"
        + "    const afterClear = {\n"
        + "      running: state.cityRunRunning,\n"
        + "      follow: followDevice,\n"
        + "      pos: state.devicePosition,\n"
        + "      trailLen: deviceTrailPoints.length\n"
        + "    };\n"
        + "    state.cityRunRunning = true;\n"
        + "    followDevice = true;\n"
        + "    state.searchPin = {latitude: 48.85, longitude: 2.35};\n"
        + "    state.nextDevicePos = {latitude: 48.85, longitude: 2.35};\n"
        + "    goTo();\n"
        + "    setTimeout(function () {\n"
        + "      pollCityRunStatus();\n"
        + "      setTimeout(function () {\n"
        + "        console.log(JSON.stringify({\n"
        + "          afterClear: afterClear,\n"
        + "          afterGoTo: {\n"
        + "            running: state.cityRunRunning,\n"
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
