"""Real headless-Chrome end-to-end tests for the set-geo-loc web app.

These tests exercise the shipped frontend exactly as pywebview loads it:
the real ``index.html``, ``style.css``, the bundled Leaflet, and all six
app scripts, served by a local ``ThreadingHTTPServer``. A tiny injected
shim replaces ``window.pywebview.api`` with a ``fetch`` proxy that calls a
REAL ``Api`` instance (a temp SQLite store, fake ``devicectl`` runner and
fake OSRM fetch) over ``POST /__api/<method>``. A Node CDP driver
(``tests/e2e_driver.mjs``) drives the real Chrome: real mouse clicks,
hovers, keys, HTML5 drag, DOM layout and computed styles.

Nothing under ``src/`` is touched: this is a black-box test of the
current working tree. Chrome and Node are the only external tools; if
Chrome is missing the whole module skips so headless CI stays green.
"""

import json
import mimetypes
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from set_geo_loc.api import Api

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "src" / "set_geo_loc" / "web"
DRIVER = Path(__file__).resolve().parent / "e2e_driver.mjs"

NODE = shutil.which("node")


def find_chrome():
    """First usable Chrome/Chromium path, or None."""
    candidates = [
        os.environ.get("CHROME_BIN"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("google-chrome"),
        shutil.which("google-chrome-stable"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
    ]
    for candidate in candidates:
        if not candidate:
            continue
        if Path(candidate).is_file():
            return candidate
    return None


CHROME = find_chrome()

pytestmark = pytest.mark.skipif(
    not CHROME or not NODE,
    reason="headless Chrome and Node are required for the browser E2E suite",
)

# --- fake backend seams -------------------------------------------------

DEVICE_PAYLOADS = [
    {
        "identifier": "SIM-1",
        "properties": {
            "state": {"name": "Test iPhone 15", "bootState": "booted"},
            "hardware": {
                "udid": "00008110-0000000000000001",
                "marketingName": "iPhone 15 Pro",
                "productType": "iPhone16,1",
                "platform": "iOS",
            },
            "software": {"osVersionNumber": {"stringValue": "18.1"}},
            "connection": {"state": "connected"},
        },
    },
    {
        "identifier": "SIM-2",
        "properties": {
            "state": {"name": "Test iPhone 13", "bootState": "booted"},
            "hardware": {
                "udid": "00008110-0000000000000002",
                "marketingName": "iPhone 13",
                "productType": "iPhone14,5",
                "platform": "iOS",
            },
            "software": {"osVersionNumber": {"stringValue": "17.5"}},
            "connection": {"state": "connected"},
        },
    },
]


class FakeDevicectlRunner:
    """A subprocess runner that answers devicectl without a device.

    ``list devices`` and ``device info details`` write the JSON payload
    devicectl would write to ``--json-output``; simulate-location calls
    are recorded and succeed so the movement simulation has a device.
    """

    def __init__(self, devices=None):
        self.calls = []
        self.devices = devices if devices is not None else DEVICE_PAYLOADS

    def __call__(self, argv):
        argv = list(argv)
        self.calls.append(argv)
        if "--json-output" in argv:
            out_path = Path(argv[argv.index("--json-output") + 1])
            if "info" in argv:
                payload = {
                    "result": {"properties": {"connection": {"state": "connected"}}}
                }
            else:
                payload = {"result": {"devices": self.devices}}
            out_path.write_text(json.dumps(payload), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def location_calls(self):
        """The simulate-location coordinate calls, newest last."""
        return [
            call
            for call in self.calls
            if "simulate" in call and "coordinate" in call
        ]


# Reverse-geocode stub state: one readable name per coordinate bucket,
# assigned in first-seen order so two distinct map clicks can never
# resolve to the same label (which the three-waypoint draw test relies
# on). The bucket matches the backend's four-decimal cache key (~11 m).
_REVERSE_NAME_BY_BUCKET = {}


def _reverse_place_name(latitude, longitude):
    """A stable, distinct place name for a coordinate bucket.

    Distinct coordinates get distinct names ("Spot A", "Spot B", ...),
    so the resolved labels never collapse two points into one.
    """
    bucket = (round(latitude, 4), round(longitude, 4))
    name = _REVERSE_NAME_BY_BUCKET.get(bucket)
    if name is None:
        index = len(_REVERSE_NAME_BY_BUCKET)
        letter = chr(ord("A") + index % 26)
        suffix = "" if index < 26 else str(index // 26 + 1)
        name = "Spot %s%s" % (letter, suffix)
        _REVERSE_NAME_BY_BUCKET[bucket] = name
    return name


def fake_fetch_json(url, headers=None):
    """An offline stand-in for OSRM routing and Nominatim reverse geocoding.

    Routing URLs (``.../route/v1/<profile>/lon,lat;lon,lat?...``) get a
    straight polyline start -> end with GeoJSON ``[lon, lat]`` pairs,
    matching what routing.py parses. Reverse URLs
    (``.../reverse?...&lat=..&lon=..``) get a realistic JSONv2 payload
    whose short name varies by coordinate bucket.
    """
    if "/reverse" in url:
        query = parse_qs(urlparse(url).query)
        name = _reverse_place_name(
            float(query["lat"][0]), float(query["lon"][0])
        )
        return {
            "name": name,
            "display_name": name + ", Auckland",
            "address": {"suburb": name, "city": "Auckland"},
        }
    tail = url.split("/route/v1/", 1)[1].split("/", 1)[1].split("?")[0]
    points = []
    for pair in tail.split(";"):
        lon, lat = pair.split(",")
        points.append((float(lon), float(lat)))
    start, end = points[0], points[-1]
    steps = 6
    coordinates = []
    for index in range(steps):
        fraction = index / (steps - 1)
        coordinates.append(
            [
                start[0] + (end[0] - start[0]) * fraction,
                start[1] + (end[1] - start[1]) * fraction,
            ]
        )
    return {"routes": [{"geometry": {"coordinates": coordinates}}]}


# 34 saved locations: 12 Tokyo entries (a predictable filter group) plus
# world cities across timezones, with tags and favorites for the chips.
SEED_LOCATIONS = [
    ("Tokyo Office", 35.6812, 139.7671, ["japan", "work"], True),
    ("Tokyo Cafe", 35.6595, 139.7005, ["japan", "food"], False),
    ("Tokyo Hotel", 35.6909, 139.7003, ["japan", "travel"], True),
    ("Tokyo Station", 35.6812, 139.7671, ["japan", "travel"], False),
    ("Tokyo Tower", 35.6586, 139.7454, ["japan", "sight"], False),
    ("Tokyo Gym", 35.7101, 139.8107, ["japan", "work"], False),
    ("Tokyo Park", 35.7148, 139.7737, ["japan", "park"], False),
    ("Tokyo Museum", 35.7188, 139.7745, ["japan", "sight"], True),
    ("Tokyo Market", 35.6654, 139.7707, ["japan", "food"], False),
    ("Tokyo Library", 35.7088, 139.7754, ["japan", "work"], False),
    ("Tokyo Shrine", 35.7147, 139.7966, ["japan", "sight"], False),
    ("Tokyo Apartment", 35.6900, 139.7000, ["japan", "home"], True),
    ("Sydney Harbour", -33.8523, 151.2108, ["australia", "travel"], True),
    ("Auckland Viaduct", -36.8430, 174.7650, ["newzealand", "travel"], False),
    ("London Bridge", 51.5079, -0.0877, ["uk", "travel"], False),
    ("Paris Louvre", 48.8606, 2.3376, ["eu", "sight"], True),
    ("Berlin Gate", 52.5163, 13.3777, ["eu", "sight"], False),
    ("Dubai Mall", 25.1985, 55.2796, ["uae", "shopping"], False),
    ("New York Central", 40.7527, -73.9772, ["us", "travel"], True),
    ("San Francisco Bay", 37.8080, -122.4177, ["us", "sight"], False),
    ("Los Angeles Beach", 33.9850, -118.4695, ["us", "beach"], False),
    ("Chicago Loop", 41.8837, -87.6324, ["us", "work"], False),
    ("Toronto CN", 43.6426, -79.3871, ["canada", "sight"], False),
    ("Mexico City Zocalo", 19.4326, -99.1332, ["mexico", "sight"], True),
    ("Sao Paulo Avenue", -23.5614, -46.6559, ["brazil", "work"], False),
    ("Cape Town Bay", -33.9067, 18.4232, ["southafrica", "travel"], False),
    ("Moscow Red Square", 55.7539, 37.6208, ["russia", "sight"], False),
    ("Istanbul Bazaar", 41.0100, 28.9680, ["turkey", "shopping"], False),
    ("Mumbai Station", 19.0760, 72.8777, ["india", "travel"], False),
    ("Singapore Marina", 1.2834, 103.8607, ["singapore", "sight"], True),
    ("Bangkok Palace", 13.7500, 100.4914, ["thailand", "sight"], False),
    ("Seoul Palace", 37.5796, 126.9770, ["korea", "sight"], False),
    ("Reykjavik Harbour", 64.1466, -21.9426, ["iceland", "travel"], False),
    ("Honolulu Beach", 21.2793, -157.8292, ["us", "beach"], True),
]


def seed_locations(api):
    for name, latitude, longitude, tags, favorite in SEED_LOCATIONS:
        result = api.add_location(
            name, latitude, longitude, tags=tags, favorite=favorite
        )
        assert result["ok"], result


# --- HTTP bridge --------------------------------------------------------


def build_shim(method_names):
    """A pywebview.api proxy that posts every call to the local bridge.

    The method list comes from the real Api instance, so the frontend's
    presence probes (``typeof api.device_statuses === 'function'``) see
    exactly the production surface.
    """
    return (
        "<script>\n"
        "window.__apiMethods = " + json.dumps(method_names) + ";\n"
        "window.pywebview = { api: new Proxy({}, {\n"
        "  get: function (target, name) {\n"
        "    if (typeof name !== 'string' || window.__apiMethods.indexOf(name) === -1) return undefined;\n"
        "    return function () {\n"
        "      var args = Array.prototype.slice.call(arguments);\n"
        "      return fetch('/__api/' + encodeURIComponent(name), {\n"
        "        method: 'POST',\n"
        "        headers: {'Content-Type': 'application/json'},\n"
        "        body: JSON.stringify(args)\n"
        "      }).then(function (response) { return response.json(); });\n"
        "    };\n"
        "  }\n"
        "}) };\n"
        "</script>\n"
    )


class _Handler(BaseHTTPRequestHandler):
    api = None
    shim = ""

    def log_message(self, *args):  # keep the test output clean
        pass

    def _send(self, code, content_type, body):
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html"):
            html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
            html = html.replace(
                '<script src="state.js"></script>',
                self.shim + '<script src="state.js"></script>',
            )
            self._send(200, "text/html; charset=utf-8", html.encode("utf-8"))
            return
        target = (WEB_DIR / path.lstrip("/")).resolve()
        if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
            self._send(404, "text/plain", b"not found")
            return
        content_type = (
            mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        )
        self._send(200, content_type, target.read_bytes())

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        if not path.startswith("/__api/"):
            self._send(404, "text/plain", b"not found")
            return
        method = path[len("/__api/"):]
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"[]"
        try:
            args = json.loads(raw or b"[]")
            if not isinstance(args, list):
                args = [args]
        except (ValueError, TypeError):
            args = []
        function = getattr(self.api, method, None)
        if not callable(function):
            self._send(
                200,
                "application/json",
                json.dumps({"ok": False, "error": "unknown method"}).encode(),
            )
            return
        try:
            result = function(*args)
        except Exception as exc:  # mirror the bridge's single result shape
            result = {"ok": False, "error": str(exc)}
        self._send(200, "application/json", json.dumps(result).encode())


class AppServer:
    def __init__(self, api):
        methods = [
            name
            for name in dir(api)
            if not name.startswith("_") and callable(getattr(api, name))
        ]
        self._handler = type(
            "BoundHandler", (_Handler,), {"api": api, "shim": build_shim(methods)}
        )
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = "http://127.0.0.1:%d/" % self.port
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


# --- CDP driver client --------------------------------------------------


class Browser:
    """Line-JSON client for tests/e2e_driver.mjs."""

    def __init__(self, chrome_path, url, timeout=30):
        self.proc = subprocess.Popen(
            [NODE, str(DRIVER), chrome_path, url],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._lines = []
        self._condition = threading.Condition()
        self._next_id = 0
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._drain_stderr, daemon=True).start()
        ready = self._await(0, timeout)
        if not ready.get("ok"):
            raise RuntimeError("driver failed to start: %s" % ready.get("error"))
        self.user_data_dir = ready.get("userDataDir")

    def _read_stdout(self):
        for line in self.proc.stdout:
            with self._condition:
                self._lines.append(line)
                self._condition.notify_all()

    def _drain_stderr(self):
        for _line in self.proc.stderr:
            pass

    def _await(self, want_id, timeout):
        deadline = time.time() + timeout
        with self._condition:
            while True:
                for line in self._lines:
                    try:
                        message = json.loads(line)
                    except ValueError:
                        continue
                    if message.get("id") == want_id:
                        self._lines.remove(line)
                        return message
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise TimeoutError(
                        "driver timeout waiting for reply %s" % want_id
                    )
                self._condition.wait(remaining)

    def send(self, command, timeout=30):
        self._next_id += 1
        command = dict(command)
        command["id"] = self._next_id
        self.proc.stdin.write(json.dumps(command) + "\n")
        self.proc.stdin.flush()
        message = self._await(self._next_id, timeout)
        if not message.get("ok"):
            raise RuntimeError(message.get("error"))
        return message.get("result")

    # -- convenience wrappers -------------------------------------------

    def eval(self, expression):
        return self.send({"cmd": "eval", "expression": expression})

    def wait(self, expression, timeout=5000):
        return self.send(
            {"cmd": "waitFor", "expression": expression, "timeout": timeout}
        )

    def navigate(self, url):
        return self.send({"cmd": "navigate", "url": url}, timeout=40)

    def reload(self):
        return self.send({"cmd": "reload"}, timeout=40)

    def click(self, selector, index=0):
        return self.send({"cmd": "click", "selector": selector, "index": index})

    def mouse_click(self, x, y):
        return self.send({"cmd": "mouseClick", "x": x, "y": y})

    def mouse_moved(self, x, y):
        return self.send({"cmd": "mouseMoved", "x": x, "y": y})

    def key(self, key, code, vk=0, modifiers=0):
        return self.send(
            {"cmd": "key", "key": key, "code": code, "vk": vk, "modifiers": modifiers}
        )

    def sleep(self, ms):
        return self.send({"cmd": "sleep", "ms": ms})

    def errors(self):
        return self.send({"cmd": "errors"})

    def clear_errors(self):
        return self.send({"cmd": "clearErrors"})

    def close(self):
        try:
            self.send({"cmd": "close"}, timeout=15)
        except (RuntimeError, TimeoutError):
            pass
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        # Belt and suspenders: the driver removes its own temp profile,
        # but a SIGKILLed Chrome can leave files behind.
        if self.user_data_dir:
            shutil.rmtree(self.user_data_dir, ignore_errors=True)


# --- fixtures and helpers ----------------------------------------------


@pytest.fixture(scope="module")
def browser():
    if not CHROME or not NODE:
        pytest.skip("headless Chrome and Node are required")
    instance = Browser(CHROME, "about:blank")
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def app(tmp_path, browser):
    runner = FakeDevicectlRunner()
    api = Api(
        runner=runner,
        store_path=tmp_path / "locations.db",
        fetch_json=fake_fetch_json,
        now=lambda: datetime(2025, 6, 15, 12, 0, 0, tzinfo=timezone.utc),
    )
    seed_locations(api)
    server = AppServer(api)
    server.start()
    try:
        yield SimpleNamespace(
            api=api, runner=runner, server=server, url=server.url, browser=browser
        )
    finally:
        try:
            api.stop_movement_simulation()
        except Exception:
            pass
        server.stop()


def open_app(browser, url):
    """Load the app with a clean localStorage and wait for it to settle.

    A browser start can occasionally deliver the very first navigation
    before the page target is fully wired, so the load is retried once
    before the suite fails.
    """
    last_error = None
    browser.clear_errors()  # drop anything a previous test left behind
    for _attempt in range(2):
        browser.navigate(url)
        browser.eval("localStorage.clear(); true")
        browser.reload()
        try:
            browser.wait(
                "typeof state !== 'undefined' && state.devices.length >= 2",
                10000,
            )
            browser.wait(
                "document.querySelectorAll('#location-table tr.location').length > 0",
                10000,
            )
            last_error = None
            break
        except RuntimeError as exc:
            last_error = exc
    if last_error is not None:
        diagnostics = browser.eval(
            "({href: location.href, ready: document.readyState,"
            " stateType: typeof state,"
            " deviceCount: typeof state !== 'undefined' ? state.devices.length : -1,"
            " apiCount: Array.isArray(window.__apiMethods)"
            "   ? window.__apiMethods.length : -1})"
        )
        raise AssertionError(
            "app did not become ready: %s (errors=%s)"
            % (diagnostics, browser.errors())
        )
    # The first render runs fitBounds; wait out the zoom animation so map
    # markers have a stable screen position before any click.
    browser.wait(
        "typeof map !== 'undefined' && map && !map._animatingZoom",
        5000,
    )
    wait_stable_rect(browser, ".map-marker")
    # The app must load with zero JS exceptions and zero console errors.
    assert_no_browser_errors(browser)


def wait_stable_rect(browser, selector, timeout=4000):
    """Wait until an element's rect stops changing between two polls."""
    browser.wait(
        "(() => {"
        " const el = document.querySelector(%s);"
        " if (!el) return false;"
        " const r = el.getBoundingClientRect();"
        " const key = [r.left, r.top, r.width, r.height]"
        "   .map(v => v.toFixed(2)).join(',');"
        " const slot = '__stableRect_' + %s;"
        " const previous = window[slot];"
        " window[slot] = key;"
        " return previous === key;"
        "})()" % (json.dumps(selector), json.dumps(selector)),
        timeout,
    )


def assert_no_browser_errors(browser):
    errors = browser.errors()
    assert errors == [], "browser reported errors: " + json.dumps(errors, indent=2)
    browser.clear_errors()


def map_rect(browser):
    return browser.eval(
        "(() => {"
        " const r = document.getElementById('map').getBoundingClientRect();"
        " return {left: r.left, top: r.top, right: r.right, bottom: r.bottom,"
        " width: r.width, height: r.height};"
        "})()"
    )


def click_map_fraction(browser, rect, fraction_x, fraction_y):
    browser.mouse_click(
        rect["left"] + rect["width"] * fraction_x,
        rect["top"] + rect["height"] * fraction_y,
    )


def element_center(browser, selector, index=0):
    return browser.eval(
        "(() => {"
        " const el = document.querySelectorAll(%s)[%d];"
        " if (!el) return null;"
        " const r = el.getBoundingClientRect();"
        " return {x: r.left + r.width / 2, y: r.top + r.height / 2};"
        "})()" % (json.dumps(selector), index)
    )


def html5_drag(from_selector, from_index, to_selector, to_index):
    return (
        "(() => {"
        " const src = document.querySelectorAll(%s)[%d];"
        " const dst = document.querySelectorAll(%s)[%d];"
        " if (!src || !dst) return false;"
        " const dt = new DataTransfer();"
        " const fire = (node, type) => node.dispatchEvent(new DragEvent(type,"
        "   {bubbles: true, cancelable: true, dataTransfer: dt}));"
        " fire(src, 'dragstart');"
        " fire(dst, 'dragover');"
        " fire(dst, 'drop');"
        " fire(src, 'dragend');"
        " return true;"
        "})()"
        % (
            json.dumps(from_selector),
            from_index,
            json.dumps(to_selector),
            to_index,
        )
    )


def set_value_and_dispatch(browser, element_id, value, event_type="input"):
    browser.eval(
        "(() => {"
        " const el = document.getElementById(%s);"
        " el.value = %s;"
        " el.dispatchEvent(new Event(%s, {bubbles: true}));"
        " return true;"
        "})()" % (json.dumps(element_id), json.dumps(value), json.dumps(event_type))
    )


# --- scenario 1: startup, table alignment and library UX ----------------


def test_startup_table_alignment_and_library_ux(app):
    browser = app.browser
    open_app(browser, app.url)

    # Page 1 of 2 holds 25 rows; devices load and Apply-to-all appears.
    assert browser.eval(
        "document.querySelectorAll('#location-table tr.location').length"
    ) == 25
    assert browser.eval(
        "document.getElementById('location-pager').classList.contains('hidden')"
    ) is False
    assert (
        browser.eval("document.getElementById('page-info').textContent")
        == "Page 1 of 2 (34)"
    )
    assert (
        browser.eval("document.querySelectorAll('#device-select option').length") == 2
    )
    assert browser.eval(
        "!document.getElementById('apply-all-row').classList.contains('hidden')"
    ) is True

    # Numeric headers right-align with their values.
    for column in ("col-coord", "col-clock"):
        alignments = browser.eval(
            "Array.from(document.querySelectorAll('th.%s'))"
            ".map(th => getComputedStyle(th).textAlign)" % column
        )
        assert alignments, column
        assert all(value == "right" for value in alignments), (
            column,
            alignments,
        )

    # Every favorite star shares one left edge and sits left of its name.
    stars = browser.eval(
        "(() => {"
        " const rows = Array.from(document.querySelectorAll('#location-table tr.location'));"
        " const lefts = rows.map(r => r.querySelector('.fav-toggle').getBoundingClientRect().left);"
        " const gaps = rows.map(r => {"
        "   const star = r.querySelector('.fav-toggle').getBoundingClientRect();"
        "   const name = r.querySelector('.location-name').getBoundingClientRect();"
        "   return name.left - star.right;"
        " });"
        " return {lefts: lefts, gaps: gaps};"
        "})()"
    )
    assert max(stars["lefts"]) - min(stars["lefts"]) <= 1
    assert all(gap > 0 for gap in stars["gaps"])

    # The filter input and the favorite chips share one horizontal row.
    vertical_overlap = browser.eval(
        "(() => {"
        " const input = document.getElementById('location-filter').getBoundingClientRect();"
        " const controls = document.getElementById('fav-filter-controls').getBoundingClientRect();"
        " return Math.min(input.bottom, controls.bottom) - Math.max(input.top, controls.top);"
        "})()"
    )
    assert vertical_overlap > 0
    assert browser.eval(
        "document.querySelectorAll('#tag-filter-bar .filter-chip.tag-chip').length"
    ) > 0

    # Sort by Local time: offsets come back non-decreasing.
    browser.click("th.col-clock .sort-header")
    browser.wait(
        "document.querySelector('th.col-clock .sort-header').classList.contains('sorted')"
    )
    assert browser.eval("state.sortKey") == "local_time"
    offsets = browser.eval(
        "Array.from(document.querySelectorAll('#location-table tr.location'))"
        ".map(r => Number(r.dataset.offset))"
    )
    assert offsets == sorted(offsets)

    # ★ Favorites toggles to favorites-only, then back off.
    browser.click("#fav-filter-controls [data-filter='favorites']")
    browser.wait("state.favoritesOnly === true")
    browser.wait(
        "state.locations.length > 0 && state.locations.every(l => l.favorite)"
    )
    favorites = browser.eval(
        "Array.from(document.querySelectorAll('#location-table tr.location .fav-toggle'))"
        ".map(t => t.classList.contains('active'))"
    )
    assert favorites and all(favorites)
    browser.click("#fav-filter-controls [data-filter='favorites']")
    browser.wait("state.favoritesOnly === false")

    # Text filter debounces: the query is not applied on the first tick.
    tokyo_count = len(
        [
            record
            for record in app.api.list_locations()["data"]
            if "tokyo" in record["name"].lower()
        ]
    )
    assert tokyo_count == 12
    set_value_and_dispatch(browser, "location-filter", "Tokyo")
    assert browser.eval("state.filterText") == ""  # debounce has not fired
    browser.wait(
        "document.querySelectorAll('#location-table tr.location').length === %d"
        % tokyo_count
    )
    assert browser.eval(
        "!document.getElementById('filter-clear').classList.contains('hidden')"
    ) is True

    # The × clears the filter and restores the full page.
    browser.click("#filter-clear")
    browser.wait("document.getElementById('location-filter').value === ''")
    browser.wait(
        "document.querySelectorAll('#location-table tr.location').length === 25"
    )
    assert browser.eval(
        "document.getElementById('filter-clear').classList.contains('hidden')"
    ) is True

    # Next page resets the table's scroll position.
    browser.eval("document.querySelector('.table-scroll').scrollTop = 100000")
    assert browser.eval("document.querySelector('.table-scroll').scrollTop") > 0
    browser.click("#page-next")
    browser.wait(
        "document.getElementById('page-info').textContent.indexOf('Page 2 of 2') === 0"
    )
    assert browser.eval("document.querySelector('.table-scroll').scrollTop") == 0

    # A 10-row page size gives four pages.
    set_value_and_dispatch(browser, "page-size", "10", event_type="change")
    browser.wait(
        "document.querySelectorAll('#location-table tr.location').length === 10"
    )
    assert (
        browser.eval("document.getElementById('page-info').textContent")
        == "Page 1 of 4 (34)"
    )

    assert_no_browser_errors(browser)


# --- scenario 2: map click pin and auto-centered popup ------------------


def test_map_click_pin_and_auto_centered_popup(app):
    browser = app.browser
    open_app(browser, app.url)

    rect = map_rect(browser)
    # Click near the top edge of the map: the pin and popup start at the
    # edge, the hardest case for the auto-pan.
    browser.mouse_click(rect["left"] + rect["width"] * 0.5, rect["top"] + 40)
    browser.wait("document.querySelector('.search-pin') !== null")
    wait_stable_rect(browser, ".search-pin")

    browser.click(".search-pin")
    browser.wait("document.querySelector('.leaflet-popup-content-wrapper') !== null")
    browser.sleep(500)  # let the Leaflet pan animation finish

    labels = browser.eval(
        "Array.from(document.querySelectorAll('.leaflet-popup-content button'))"
        ".map(b => b.textContent)"
    )
    for label in ("Go here", "Set dest", "+ Waypoint", "Copy coords", "Clear pin"):
        assert label in labels, (label, labels)

    fit = browser.eval(
        "(() => {"
        " const map = document.getElementById('map').getBoundingClientRect();"
        " const popup = document.querySelector('.leaflet-popup-content-wrapper')"
        "   .getBoundingClientRect();"
        " return {popupTop: popup.top, popupBottom: popup.bottom,"
        "   popupLeft: popup.left, popupRight: popup.right,"
        "   mapTop: map.top, mapBottom: map.bottom,"
        "   mapLeft: map.left, mapRight: map.right};"
        "})()"
    )
    assert fit["popupTop"] >= fit["mapTop"] - 1, fit
    assert fit["popupBottom"] <= fit["mapBottom"] + 1, fit
    assert fit["popupLeft"] >= fit["mapLeft"] - 1, fit
    assert fit["popupRight"] <= fit["mapRight"] + 1, fit

    actions = browser.eval(
        "(() => {"
        " const wrapper = document.querySelector('.popup-actions');"
        " const go = Array.from(wrapper.querySelectorAll('button'))"
        "   .find(b => b.textContent === 'Go here');"
        " return {display: getComputedStyle(wrapper).display,"
        "   wrapperWidth: wrapper.getBoundingClientRect().width,"
        "   goWidth: go.getBoundingClientRect().width};"
        "})()"
    )
    assert actions["display"] == "grid"
    assert abs(actions["wrapperWidth"] - actions["goWidth"]) <= 2, actions

    assert_no_browser_errors(browser)


# --- scenario 3: draw route mode and the floating waypoint list ---------


def test_draw_route_mode_waypoint_list_and_clear(app):
    browser = app.browser
    open_app(browser, app.url)
    rect = map_rect(browser)

    browser.click(".map-route-draw")
    browser.wait("document.querySelector('.map-route-draw').classList.contains('active')")

    # Real hover: the active button must keep readable text.
    center = element_center(browser, ".map-route-draw")
    browser.mouse_moved(center["x"], center["y"])
    contrast = browser.eval(
        "(() => {"
        " const button = document.querySelector('.map-route-draw.active');"
        " const style = getComputedStyle(button);"
        " return {color: style.color, background: style.backgroundColor};"
        "})()"
    )
    assert contrast["color"] != contrast["background"], contrast

    # Three map clicks append three distinct waypoints. Each raw point
    # resolves a background place name, so wait for the in-flight lookups
    # to settle before reading the labels: the assertion below is about
    # distinct spots, not about which of the two labels a row shows. (A
    # world-view click can land past the antimeridian, which the backend
    # rejects; that row keeps its coordinate label.)
    for index, (fraction_x, fraction_y) in enumerate(
        [(0.45, 0.25), (0.70, 0.40), (0.50, 0.55)]
    ):
        click_map_fraction(browser, rect, fraction_x, fraction_y)
        browser.wait(
            "document.querySelectorAll('.map-waypoint-item').length === %d"
            % (index + 1)
        )
    browser.wait(
        "state.runWaypoints.length === 3 && "
        "Object.keys(placeNamePending).length === 0",
        8000,
    )

    labels = browser.eval(
        "Array.from(document.querySelectorAll('.map-waypoint-item .waypoint-coords'))"
        ".map(c => c.textContent)"
    )
    assert len(labels) == 3
    assert len(set(labels)) == 3, labels
    assert (
        browser.eval("document.querySelectorAll('.map-marker.waypoint').length") == 3
    )
    assert (
        browser.eval("document.querySelector('.map-route-draw').textContent")
        == "Done drawing (3)"
    )

    # Remove row #2 with a real mouse click: exactly one row goes away
    # and no ghost waypoint lands on the map under the ×.
    browser.click(".waypoint-remove", index=1)
    browser.wait("document.querySelectorAll('.map-waypoint-item').length === 2")
    remaining = browser.eval(
        "Array.from(document.querySelectorAll('.map-waypoint-item .waypoint-coords'))"
        ".map(c => c.textContent)"
    )
    assert remaining == [labels[0], labels[2]], remaining
    assert (
        browser.eval("document.querySelectorAll('.map-marker.waypoint').length") == 2
    )

    # Drag item #2 onto item #1: the order reverses cleanly.
    assert browser.eval(html5_drag(".map-waypoint-item", 1, ".map-waypoint-item", 0))
    expected = remaining[1] + "|" + remaining[0]
    browser.wait(
        "Array.from(document.querySelectorAll('.map-waypoint-item .waypoint-coords'))"
        ".map(c => c.textContent).join('|') === " + json.dumps(expected)
    )

    # Clear while still drawing: the route empties and the list unmounts.
    assert browser.eval("state.routeDrawMode") is True
    browser.click(".map-route-clear")
    browser.wait("document.querySelectorAll('.map-waypoint-item').length === 0")
    assert browser.eval("document.querySelector('.map-waypoint-list') === null") is True

    assert_no_browser_errors(browser)


# --- scenario 4: advanced settings gaps and saved routes round-trip -----


def _open_advanced(browser):
    browser.click("summary.advanced-summary")
    browser.wait("document.querySelector('details.advanced-settings').open === true")


def _add_waypoints_via_draw(browser, points):
    rect = map_rect(browser)
    browser.click(".map-route-draw")
    browser.wait("state.routeDrawMode === true")
    for index, (fraction_x, fraction_y) in enumerate(points):
        click_map_fraction(browser, rect, fraction_x, fraction_y)
        browser.wait(
            "document.querySelectorAll('.map-waypoint-item').length === %d"
            % (index + 1)
        )
    browser.click(".map-route-draw")
    browser.wait("state.routeDrawMode === false")


def test_advanced_settings_gaps_and_saved_routes_round_trip(app):
    browser = app.browser
    open_app(browser, app.url)
    _open_advanced(browser)

    # No empty gap: every advanced form row whose children are all hidden
    # must be display:none with zero height.
    empty_gaps = browser.eval(
        "(() => {"
        " const rows = Array.from(document.querySelectorAll('.advanced-body .form-row'));"
        " const bad = [];"
        " rows.forEach(row => {"
        "   const children = Array.from(row.children);"
        "   const allHidden = children.length > 0 &&"
        "     children.every(child => child.classList.contains('hidden'));"
        "   if (!allHidden) return;"
        "   const style = getComputedStyle(row);"
        "   if (style.display !== 'none' || row.offsetHeight !== 0) {"
        "     bad.push({className: row.className, display: style.display,"
        "       height: row.offsetHeight});"
        "   }"
        " });"
        " return bad;"
        "})()"
    )
    assert empty_gaps == [], empty_gaps

    # Build a two-waypoint route and save it under a name.
    _add_waypoints_via_draw(browser, [(0.45, 0.25), (0.65, 0.45)])
    browser.click("#movement-save-route")
    browser.wait(
        "!document.getElementById('route-name-form').classList.contains('hidden')"
    )
    set_value_and_dispatch(browser, "route-name-input", "Morning Loop")
    browser.click("#route-name-submit")
    browser.wait(
        "Array.from(document.querySelectorAll('#saved-route-select option'))"
        ".some(o => o.textContent === 'Morning Loop (2 pts)')",
        8000,
    )

    # Reload the page: the route must come back from real SQLite.
    browser.reload()
    browser.wait(
        "typeof state !== 'undefined' && state.devices.length >= 2", 10000
    )
    browser.wait(
        "document.querySelectorAll('#location-table tr.location').length > 0",
        10000,
    )
    browser.wait(
        "Array.from(document.querySelectorAll('#saved-route-select option'))"
        ".some(o => o.textContent === 'Morning Loop (2 pts)')",
        8000,
    )
    assert browser.eval(
        "Array.from(document.querySelectorAll('#saved-route-select option'))"
        ".filter(o => o.textContent === 'Morning Loop (2 pts)').length"
    ) == 1

    _open_advanced(browser)

    # Load the saved route: its two waypoints return to the map.
    browser.click("#saved-route-load")
    browser.wait("document.querySelectorAll('.map-waypoint-item').length === 2")

    # Rename it inline.
    browser.click("#saved-route-rename")
    browser.wait(
        "!document.getElementById('route-name-form').classList.contains('hidden')"
    )
    set_value_and_dispatch(browser, "route-name-input", "Evening Loop")
    browser.click("#route-name-submit")
    browser.wait(
        "Array.from(document.querySelectorAll('#saved-route-select option'))"
        ".some(o => o.textContent === 'Evening Loop (2 pts)')",
        8000,
    )

    # Two-step delete: the first click arms, the second removes.
    browser.click("#saved-route-delete")
    browser.wait(
        "document.getElementById('saved-route-delete').textContent === 'Confirm?'"
    )
    browser.click("#saved-route-delete")
    browser.wait(
        "document.getElementById('saved-route-select').textContent"
        ".indexOf('No saved routes') === 0",
        8000,
    )

    assert_no_browser_errors(browser)


# --- scenario 5: row menu, inline edit and keyboard shortcuts -----------


def test_row_menu_inline_edit_and_keyboard_shortcuts(app):
    browser = app.browser
    open_app(browser, app.url)

    browser.click(".row-menu-button", index=0)
    browser.wait(
        "document.querySelector('#location-table tr.location.menu-open') !== null"
    )
    assert browser.eval(
        "document.querySelectorAll('#location-table tr.location')[0]"
        ".classList.contains('menu-open')"
    ) is True

    # The open row uses the same highlight token as a hovered row.
    opened = browser.eval(
        "(() => {"
        " const open = document.querySelector('#location-table tr.location.menu-open');"
        " const probe = document.createElement('div');"
        " probe.style.background = 'var(--row-hover)';"
        " document.body.appendChild(probe);"
        " const token = getComputedStyle(probe).backgroundColor;"
        " probe.remove();"
        " return {open: getComputedStyle(open).backgroundColor, token: token};"
        "})()"
    )
    assert opened["open"] == opened["token"], opened
    assert opened["open"] not in ("rgba(0, 0, 0, 0)", "transparent")

    # The menu stays inside the viewport.
    fits = browser.eval(
        "(() => {"
        " const menu = document.querySelector('.row-menu').getBoundingClientRect();"
        " return {right: menu.right, bottom: menu.bottom,"
        "   width: window.innerWidth, height: window.innerHeight};"
        "})()"
    )
    assert fits["right"] <= fits["width"], fits
    assert fits["bottom"] <= fits["height"], fits

    # A click elsewhere closes the menu.
    map = map_rect(browser)
    browser.mouse_click(map["left"] + map["width"] * 0.5, map["top"] + 40)
    browser.wait(
        "document.querySelector('#location-table tr.location.menu-open') === null"
    )

    # A real hover on the first (fully visible) row paints the same
    # highlight token the open row used.
    hover_center = element_center(browser, "#location-table tr.location", index=0)
    browser.mouse_moved(hover_center["x"], hover_center["y"])
    browser.sleep(120)  # hover styling lands a frame after the move
    hovered = browser.eval(
        "(() => {"
        " const row = document.querySelectorAll('#location-table tr.location')[0];"
        " const probe = document.createElement('div');"
        " probe.style.background = 'var(--row-hover)';"
        " document.body.appendChild(probe);"
        " const token = getComputedStyle(probe).backgroundColor;"
        " probe.remove();"
        " return {hovered: getComputedStyle(row).backgroundColor,"
        "   token: token, isHover: row.matches(':hover')};"
        "})()"
    )
    assert hovered["isHover"] is True, hovered
    assert hovered["hovered"] == hovered["token"], hovered

    # Inline edit: open the menu, click Edit, change the name, save.
    browser.click(".row-menu-button", index=0)
    browser.wait("document.querySelector('.row-menu') !== null")
    browser.click(".row-menu button", index=2)  # Edit
    browser.wait("document.querySelector('#location-table tr.location.editing') !== null")
    browser.eval(
        "(() => {"
        " const input = document.querySelector('tr.editing input[data-field=\"name\"]');"
        " input.value = 'Renamed Site';"
        " return true;"
        "})()"
    )
    browser.click("tr.editing button.primary")  # Save
    browser.wait(
        "Array.from(document.querySelectorAll('#location-table .location-name'))"
        ".some(n => n.textContent === 'Renamed Site')",
        8000,
    )

    # Ctrl+F focuses the location filter; Ctrl+K focuses the search box.
    browser.key("f", "KeyF", vk=70, modifiers=2)
    browser.wait(
        "document.activeElement && document.activeElement.id === 'location-filter'"
    )
    browser.key("k", "KeyK", vk=75, modifiers=2)
    browser.wait(
        "document.activeElement && document.activeElement.id === 'search-input'"
    )

    assert_no_browser_errors(browser)


# --- scenario 6: movement simulation end to end -------------------------


def test_movement_simulation_end_to_end(app):
    browser = app.browser
    open_app(browser, app.url)

    first = app.api.list_locations()["data"][0]

    # Go applies the first saved location through the fake devicectl.
    browser.click(".location-actions button", index=0)
    browser.wait(
        "!document.getElementById('history-section').classList.contains('hidden')",
        10000,
    )
    browser.wait(
        "document.querySelectorAll('#history-select option').length > 0"
    )

    calls = app.runner.location_calls()
    assert calls, "devicectl never received a simulate-location call"
    latitude_arg = next(
        argument for argument in calls[0] if argument.startswith("--latitude=")
    )
    longitude_arg = next(
        argument for argument in calls[0] if argument.startswith("--longitude=")
    )
    assert latitude_arg.split("=")[1] == "%.6f" % first["latitude"]
    assert longitude_arg.split("=")[1] == "%.6f" % first["longitude"]
    assert first["name"] in browser.eval(
        "document.getElementById('history-select').textContent"
    )

    # A pinned point becomes the destination, at 60 km/h. The dest
    # button lives inside the advanced settings, so expand them first.
    _open_advanced(browser)
    rect = map_rect(browser)
    click_map_fraction(browser, rect, 0.55, 0.45)
    browser.wait("state.searchPin !== null")
    browser.click("#movement-dest-button")
    browser.wait("state.runWaypoints.length === 1")
    set_value_and_dispatch(browser, "movement-speed", "60", event_type="change")

    browser.click("#movement-start-button")
    browser.wait(
        "document.getElementById('movement-status').textContent"
        ".indexOf('Running') >= 0",
        10000,
    )
    status = browser.eval("document.getElementById('movement-status').textContent")
    assert "left" in status and "ETA" in status, status
    assert browser.eval("state.movementRunning") is True

    # Space outside an input pauses, then resumes.
    browser.eval("document.activeElement && document.activeElement.blur(); true")
    browser.key(" ", "Space", vk=32)
    browser.wait(
        "document.getElementById('movement-status').textContent"
        ".indexOf('Paused') >= 0",
        10000,
    )
    assert (
        browser.eval("document.getElementById('movement-pause-button').textContent")
        == "Resume"
    )
    browser.key(" ", "Space", vk=32)
    browser.wait(
        "document.getElementById('movement-status').textContent"
        ".indexOf('Running') >= 0",
        10000,
    )

    # Stop ends the run.
    browser.click("#movement-stop-button")
    browser.wait(
        "document.getElementById('movement-status').textContent"
        ".indexOf('Stopped') >= 0",
        10000,
    )
    assert browser.eval("state.movementRunning") is False

    assert_no_browser_errors(browser)


# --- scenario 7: the current device location is distinguished -----------


def applied_and_other_row(browser):
    """(applied row index, a different row index) in the rendered table."""
    ids = browser.eval(
        "Array.from(document.querySelectorAll('#location-table tr.location'))"
        ".map(r => r.dataset.id)"
    )
    applied = browser.eval("state.lastAppliedId")
    assert applied in ids, (applied, ids)
    applied_index = ids.index(applied)
    other_index = next(i for i, value in enumerate(ids) if value != applied)
    return applied_index, other_index


def test_current_device_location_popup_and_row_menu(app):
    browser = app.browser
    open_app(browser, app.url)

    # Go applies row 0's location, so that pin is where the iPhone is.
    browser.click(".location-actions button", index=0)
    browser.wait("state.lastAppliedId !== null", 10000)
    browser.wait("state.devicePosition !== null", 10000)
    applied_index, other_index = applied_and_other_row(browser)

    # Clicking the applied row opens its marker popup: the badge shows,
    # "Set dest" is gone and the lone waypoint action fills the grid.
    browser.click("#location-table tr.location .location-name", index=applied_index)
    browser.wait("document.querySelector('.leaflet-popup-content-wrapper') !== null")
    browser.sleep(500)  # let the Leaflet pan animation settle
    popup = browser.eval(
        "(() => {"
        " const badge = document.querySelector('.popup-current-badge');"
        " const wrapper = document.querySelector('.popup-actions');"
        " const buttons = Array.from(wrapper.querySelectorAll('button'));"
        " const waypoint = buttons.find(b => b.textContent === '+ Waypoint');"
        " return {"
        "  badgeText: badge ? badge.textContent : null,"
        "  badgeWidth: badge ? badge.getBoundingClientRect().width : 0,"
        "  labels: buttons.map(b => b.textContent),"
        "  waypointClass: waypoint ? waypoint.className : null,"
        "  waypointWidth: waypoint ? waypoint.getBoundingClientRect().width : 0,"
        "  wrapperWidth: wrapper.getBoundingClientRect().width};"
        "})()"
    )
    assert popup["badgeText"] == "Current device location", popup
    assert popup["badgeWidth"] > 0, popup
    assert popup["labels"] == ["+ Waypoint"], popup
    assert "popup-action-full" in popup["waypointClass"], popup
    assert abs(popup["waypointWidth"] - popup["wrapperWidth"]) <= 2, popup

    # The applied location's row menu drops "Set as destination"...
    browser.click(".row-menu-button", index=applied_index)
    browser.wait("document.querySelector('.row-menu') !== null")
    current_items = browser.eval(
        "Array.from(document.querySelectorAll('.row-menu button'))"
        ".map(b => b.textContent)"
    )
    assert current_items == [
        "Add as waypoint",
        "Edit",
        "Copy coordinates",
        "Remove",
    ], current_items
    browser.eval("closeRowMenu(); true")

    # ...while a different, non-current row keeps it.
    browser.click(".row-menu-button", index=other_index)
    browser.wait("document.querySelector('.row-menu') !== null")
    other_items = browser.eval(
        "Array.from(document.querySelectorAll('.row-menu button'))"
        ".map(b => b.textContent)"
    )
    assert other_items == [
        "Set as destination",
        "Add as waypoint",
        "Edit",
        "Copy coordinates",
        "Remove",
    ], other_items
    browser.eval("closeRowMenu(); true")

    assert_no_browser_errors(browser)


# --- scenario 8: the elevated compact row menu --------------------------


def test_row_menu_is_elevated_flat_and_spaced(app):
    browser = app.browser
    open_app(browser, app.url)

    browser.click(".row-menu-button", index=0)
    browser.wait("document.querySelector('.row-menu') !== null")

    styles = browser.eval(
        "(() => {"
        " const probe = document.createElement('div');"
        " document.body.appendChild(probe);"
        " probe.style.background = 'var(--menu-bg)';"
        " const menuToken = getComputedStyle(probe).backgroundColor;"
        " probe.style.background = 'var(--panel)';"
        " const panelToken = getComputedStyle(probe).backgroundColor;"
        " probe.remove();"
        " const menu = document.querySelector('.row-menu');"
        " const menuStyle = getComputedStyle(menu);"
        " const buttonStyle = getComputedStyle(menu.querySelector('button'));"
        " const panel = getComputedStyle(document.querySelector('.table-panel'));"
        " return {menuBg: menuStyle.backgroundColor,"
        "  menuToken: menuToken, panelToken: panelToken,"
        "  panelBg: panel.backgroundColor,"
        "  gap: menuStyle.gap, padding: menuStyle.padding,"
        "  radius: menuStyle.borderRadius, border: menuStyle.borderTopWidth,"
        "  shadow: menuStyle.boxShadow,"
        "  buttonBorderTop: buttonStyle.borderTopWidth,"
        "  buttonBg: buttonStyle.backgroundColor};"
        "})()"
    )
    # The menu paints the elevated surface token, not the panel surface.
    assert styles["menuBg"] == styles["menuToken"], styles
    # In dark mode the elevated token is visibly lighter than the panel;
    # in light mode the border and shadow carry the elevation instead, so
    # only demand a colour difference when the tokens really differ.
    if styles["menuToken"] != styles["panelToken"]:
        assert styles["menuBg"] != styles["panelBg"], styles
    assert styles["gap"] == "1px", styles
    assert styles["padding"] == "4px", styles
    assert styles["radius"] == "10px", styles
    assert styles["border"] == "1px", styles
    assert styles["shadow"] != "none", styles
    # The rows are flat: no per-button border and a transparent fill.
    assert styles["buttonBorderTop"] == "0px", styles
    assert styles["buttonBg"] == "rgba(0, 0, 0, 0)", styles

    assert_no_browser_errors(browser)


# --- scenario 9: waypoint panel collapse and live run progress ----------


def test_waypoint_panel_collapse_and_live_run_progress(app):
    browser = app.browser
    open_app(browser, app.url)

    # A run needs a device position to start from.
    browser.click(".location-actions button", index=0)
    browser.wait("state.devicePosition !== null", 10000)
    browser.wait("typeof map !== 'undefined' && map && !map._animatingZoom", 5000)

    _add_waypoints_via_draw(browser, [(0.45, 0.25), (0.65, 0.45)])

    # Expanded by default: header, list and action row all show.
    panel = browser.eval(
        "(() => ({"
        " aria: document.querySelector('.map-waypoint-toggle')"
        "   .getAttribute('aria-expanded'),"
        " toggle: document.querySelector('.map-waypoint-toggle').textContent,"
        " header: document.querySelector('.map-waypoint-header') !== null,"
        " list: document.querySelector('.map-waypoint-list') !== null,"
        " actions: document.querySelector('.map-route-actions') !== null,"
        " rows: document.querySelectorAll('.map-waypoint-item').length}))()"
    )
    assert panel == {
        "aria": "true",
        "toggle": "\u25be",
        "header": True,
        "list": True,
        "actions": True,
        "rows": 2,
    }, panel

    # Collapsing hides only the list; the header and the action row stay.
    browser.click(".map-waypoint-toggle")
    browser.wait(
        "document.querySelector('.map-waypoint-toggle')"
        ".getAttribute('aria-expanded') === 'false'"
    )
    collapsed = browser.eval(
        "(() => ({"
        " toggle: document.querySelector('.map-waypoint-toggle').textContent,"
        " header: document.querySelector('.map-waypoint-header') !== null,"
        " list: document.querySelector('.map-waypoint-list') !== null,"
        " actions: document.querySelector('.map-route-actions') !== null}))()"
    )
    assert collapsed == {
        "toggle": "\u25b8",
        "header": True,
        "list": False,
        "actions": True,
    }, collapsed

    # Expanding brings every row back.
    browser.click(".map-waypoint-toggle")
    browser.wait("document.querySelector('.map-waypoint-list') !== null")
    assert browser.eval(
        "document.querySelector('.map-waypoint-toggle')"
        ".getAttribute('aria-expanded')"
    ) == "true"
    assert browser.eval(
        "document.querySelectorAll('.map-waypoint-item').length"
    ) == 2

    # Starting the run marks the panel live and the leg being walked.
    browser.click("#movement-start-button")
    browser.wait(
        "document.getElementById('movement-status').textContent"
        ".indexOf('Running') >= 0",
        10000,
    )
    browser.wait(
        "document.querySelector('.map-route-control')"
        ".classList.contains('simulating')",
        5000,
    )
    live = browser.eval(
        "(() => {"
        " const dot = document.querySelector('.route-live-dot');"
        " return {"
        "  dot: dot !== null,"
        "  dotWidth: dot ? dot.getBoundingClientRect().width : 0,"
        "  title: document.querySelector('.map-waypoint-title').textContent,"
        "  active: Array.from(document.querySelectorAll('.map-waypoint-item'))"
        "    .map(i => i.classList.contains('active-target'))};"
        "})()"
    )
    assert live["dot"] is True and live["dotWidth"] > 0, live
    assert live["title"] == "Moving: Start \u2192 #1", live
    assert live["active"] == [True, False], live

    # Space pauses the run: the panel turns to the paused state and the
    # header names the paused leg.
    browser.eval("document.activeElement && document.activeElement.blur(); true")
    browser.key(" ", "Space", vk=32)
    browser.wait(
        "document.querySelector('.map-route-control').classList.contains('paused')",
        10000,
    )
    paused = browser.eval(
        "(() => ({"
        " title: document.querySelector('.map-waypoint-title').textContent,"
        " simulating: document.querySelector('.map-route-control')"
        "   .classList.contains('simulating')}))()"
    )
    assert paused["title"] == "Paused: Start \u2192 #1", paused
    assert paused["simulating"] is True, paused

    # Stopping clears the live marking and the pulse dot.
    browser.click("#movement-stop-button")
    browser.wait(
        "document.getElementById('movement-status').textContent"
        ".indexOf('Stopped') >= 0",
        10000,
    )
    assert browser.eval(
        "document.querySelector('.map-route-control')"
        ".classList.contains('simulating')"
    ) is False
    assert browser.eval("document.querySelector('.route-live-dot') === null") is True

    assert_no_browser_errors(browser)


# --- scenario 10: reverse-geocoded place names --------------------------


def test_reverse_geocoded_place_names_on_pins_and_waypoints(app):
    browser = app.browser
    open_app(browser, app.url)

    # An empty spot near the map's top edge (the world view's marker-free
    # band) drops a pin whose place name resolves in the background.
    rect = map_rect(browser)
    browser.mouse_click(rect["left"] + rect["width"] * 0.5, rect["top"] + 40)
    browser.wait("state.searchPin !== null")
    browser.wait(
        "state.searchPin.name !== null && state.searchPin.name !== undefined",
        8000,
    )
    name = browser.eval("state.searchPin.name")
    assert name and name != "Pinned point", name

    # The pin popup and the add form both show the resolved name.
    browser.click(".search-pin")
    browser.wait("document.querySelector('.leaflet-popup-content-wrapper') !== null")
    browser.sleep(300)
    assert browser.eval(
        "document.querySelector('.popup-title').textContent"
    ) == name
    assert browser.eval("document.getElementById('name').value") == name

    # Adding the pin as a waypoint keeps the name in the floating list
    # and in the destination hint instead of bare coordinates.
    labels = browser.eval(
        "Array.from(document.querySelectorAll('.popup-actions button'))"
        ".map(b => b.textContent)"
    )
    browser.click(".popup-actions button", index=labels.index("+ Waypoint"))
    browser.wait("state.runWaypoints.length === 1")
    browser.wait("document.querySelector('.map-waypoint-list') !== null")
    browser.wait(
        "state.runWaypoints[0].name !== undefined && "
        "state.runWaypoints[0].name !== 'pinned point'",
        8000,
    )
    assert browser.eval(
        "document.querySelector('.map-waypoint-item .waypoint-coords')"
        ".textContent"
    ) == name
    assert browser.eval(
        "document.getElementById('movement-dest').textContent"
    ) == "Destination: " + name

    assert_no_browser_errors(browser)


def test_world_view_click_past_the_antimeridian_normalizes(app):
    """A world-view click past +/-180 reports an out-of-range Leaflet
    longitude; the frontend must wrap it so the backend-validated
    reverse_geocode and add_location both accept the point."""
    browser = app.browser
    open_app(browser, app.url)
    rect = map_rect(browser)

    # Pan the world view so its center sits past the antimeridian.
    # Leaflet does not wrap a programmatic center, so the raw longitude
    # stays out of range and a click there reproduces the bug.
    browser.eval("map.setView([10, 216.5625], 2, {animate: false}); true")
    browser.wait("map.getCenter().lng > 180")
    raw_lng = browser.eval("map.getCenter().lng")
    assert raw_lng > 180, raw_lng

    click_map_fraction(browser, rect, 0.5, 0.5)
    browser.wait("state.searchPin !== null")
    pin = browser.eval(
        "({latitude: state.searchPin.latitude,"
        " longitude: state.searchPin.longitude})"
    )
    # The pin carries the wrapped longitude, not the raw >180 value.
    assert -180 <= pin["longitude"] <= 180, pin
    assert abs(pin["longitude"] - -143.4375) < 0.5, pin

    # reverse_geocode accepts the normalized point and resolves a name.
    browser.wait(
        "state.searchPin.name !== null && state.searchPin.name !== undefined",
        8000,
    )
    name = browser.eval("state.searchPin.name")
    assert name and name != "Pinned point", name

    # add_location accepts the same point: the saved row keeps the
    # normalized longitude and lands in the table.
    browser.eval(
        "document.getElementById('name').value = 'Antimeridian spot'; true"
    )
    browser.click("#add-button")
    browser.wait(
        "state.mapLocations.some(l => l.name === 'Antimeridian spot')",
        8000,
    )
    saved = browser.eval(
        "(() => { const l = state.mapLocations.find("
        "l => l.name === 'Antimeridian spot');"
        " return {latitude: l.latitude, longitude: l.longitude}; })()"
    )
    assert -180 <= saved["longitude"] <= 180, saved
    assert abs(saved["longitude"] - -143.4375) < 0.5, saved

    # The store holds the normalized point too, proving the frontend
    # sent a value the backend accepted rather than the raw >180 one.
    stored = [
        record
        for record in app.api.list_locations()["data"]
        if record["name"] == "Antimeridian spot"
    ]
    assert len(stored) == 1, stored
    assert -180 <= stored[0]["longitude"] <= 180, stored[0]

    assert_no_browser_errors(browser)


# --- scenario 11: a route starts from waypoint #1 without Go ------------


def test_start_movement_simulation_from_waypoint_one_without_go(app):
    browser = app.browser
    open_app(browser, app.url)

    # No location has been applied to the device. Draw a 3-waypoint
    # route and start the run straight away: no Go click first.
    _add_waypoints_via_draw(browser, [(0.45, 0.25), (0.70, 0.40), (0.50, 0.55)])
    waypoints = browser.eval(
        "state.runWaypoints.map(p => [p.latitude, p.longitude])"
    )
    assert len(waypoints) == 3, waypoints

    browser.click("#movement-start-button")
    browser.wait(
        "document.getElementById('movement-status').textContent"
        ".indexOf('Running') >= 0",
        10000,
    )
    assert browser.eval("state.movementRunning") is True

    # The run's first devicectl push is waypoint #1, not a stale or
    # missing position.
    deadline = time.monotonic() + 10.0
    while not app.runner.location_calls() and time.monotonic() < deadline:
        time.sleep(0.05)
    calls = app.runner.location_calls()
    assert calls, "devicectl never received a simulate-location call"
    latitude_arg = next(a for a in calls[0] if a.startswith("--latitude="))
    longitude_arg = next(a for a in calls[0] if a.startswith("--longitude="))
    assert latitude_arg.split("=")[1] == "%.6f" % waypoints[0][0]
    assert longitude_arg.split("=")[1] == "%.6f" % waypoints[0][1]

    # The panel keeps every stop: waypoint #1 is behind the run (visited,
    # check mark) and #2 is the active target, so the header names the
    # leg #1 -> #2. The map markers keep their original numbers too: the
    # remaining stops are #2 and #3, never renumbered to 1 and 2.
    browser.wait(
        "document.querySelectorAll('.map-waypoint-item').length === 3",
        5000,
    )
    panel = browser.eval(
        "(() => ({"
        " count: document.querySelectorAll('.map-waypoint-item').length,"
        " nums: Array.from(document.querySelectorAll('.map-waypoint-item .waypoint-num'))"
        "   .map(n => n.textContent),"
        " visited: Array.from(document.querySelectorAll('.map-waypoint-item'))"
        "   .map(i => i.classList.contains('visited')),"
        " active: Array.from(document.querySelectorAll('.map-waypoint-item'))"
        "   .map(i => i.classList.contains('active-target')),"
        " title: document.querySelector('.map-waypoint-title').textContent,"
        " route: state.routeWaypoints.map(p => [p.latitude, p.longitude]),"
        " markers: Array.from(document.querySelectorAll('.map-marker.waypoint'))"
        "   .map(m => m.textContent),"
        " index: state.routeIndex"
        "}))()"
    )
    assert panel["count"] == 3, panel
    assert panel["nums"] == ["\u2713", "2", "3"], panel
    assert panel["visited"] == [True, False, False], panel
    assert panel["active"] == [False, True, False], panel
    assert panel["title"] == "Moving: #1 \u2192 #2", panel
    assert panel["route"] == waypoints, panel
    assert panel["index"] == 1, panel
    assert panel["markers"] == ["2", "3"], panel

    browser.click("#movement-stop-button")
    browser.wait(
        "document.getElementById('movement-status').textContent"
        ".indexOf('Stopped') >= 0",
        10000,
    )

    assert_no_browser_errors(browser)


def test_reaching_waypoint_one_keeps_the_remaining_marker_numbers(app):
    browser = app.browser
    open_app(browser, app.url)

    # Apply a saved location so the run has a device position to start
    # from: the route's first leg runs from there to waypoint #1.
    browser.click(".location-actions button", index=0)
    browser.wait("state.devicePosition !== null", 10000)
    device = browser.eval(
        "({latitude: state.devicePosition.latitude,"
        " longitude: state.devicePosition.longitude})"
    )

    # A three-stop route whose first stop is the device's own position:
    # the run reaches #1 on its first step and advances route_index from
    # 0 to 1, then walks on toward #2.
    route = [
        [device["latitude"], device["longitude"]],
        [device["latitude"] + 0.002, device["longitude"]],
        [device["latitude"] + 0.004, device["longitude"]],
    ]
    browser.eval(
        "setRunWaypoints(%s.map(p => ({latitude: p[0], longitude: p[1]})))"
        % json.dumps(route)
    )
    browser.wait("state.runWaypoints.length === 3")

    browser.click("#movement-start-button")
    browser.wait(
        "document.getElementById('movement-status').textContent"
        ".indexOf('Running') >= 0",
        10000,
    )

    # Waypoint #1 is reached: the map markers must NOT renumber, so the
    # remaining stops still read #2 and #3 and match the floating panel.
    browser.wait("state.routeIndex === 1", 15000)
    reached = browser.eval(
        "(() => ({"
        " title: document.querySelector('.map-waypoint-title').textContent,"
        " nums: Array.from(document.querySelectorAll('.map-waypoint-item .waypoint-num'))"
        "   .map(n => n.textContent),"
        " active: Array.from(document.querySelectorAll('.map-waypoint-item'))"
        "   .map(i => i.classList.contains('active-target')),"
        " markers: Array.from(document.querySelectorAll('.map-marker.waypoint'))"
        "   .map(m => m.textContent)"
        "}))()"
    )
    assert reached["title"] == "Moving: #1 \u2192 #2", reached
    assert reached["nums"] == ["\u2713", "2", "3"], reached
    assert reached["active"] == [False, True, False], reached
    assert reached["markers"] == ["2", "3"], reached

    browser.click("#movement-stop-button")
    browser.wait(
        "document.getElementById('movement-status').textContent"
        ".indexOf('Stopped') >= 0",
        10000,
    )

    # Once stopped the markers go idle and number from 1 again.
    idle = browser.eval(
        "(() => ({"
        " markers: Array.from("
        "   document.querySelectorAll('.map-marker.waypoint'))"
        "   .map(m => m.textContent),"
        " remaining: state.runWaypoints.length"
        "}))()"
    )
    assert idle["markers"] == [str(i + 1) for i in range(idle["remaining"])], idle

    assert_no_browser_errors(browser)
