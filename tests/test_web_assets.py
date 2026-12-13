"""Frontend asset checks: Leaflet is bundled locally and app.js parses."""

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
