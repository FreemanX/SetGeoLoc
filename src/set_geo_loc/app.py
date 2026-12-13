"""Application entry point: create the window and start pywebview."""

from pathlib import Path

import webview

from .api import Api

WINDOW_TITLE = "set-geo-loc"
WEB_DIR = Path(__file__).parent / "web"
INDEX_PATH = WEB_DIR / "index.html"
ICON_PATH = WEB_DIR / "logo.png"


def main():
    webview.create_window(
        WINDOW_TITLE,
        str(INDEX_PATH),
        js_api=Api(),
        width=1040,
        height=680,
        min_size=(860, 520),
    )
    webview.start(icon=str(ICON_PATH))
