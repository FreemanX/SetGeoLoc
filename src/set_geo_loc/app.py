"""Application entry point: create the window and start pywebview."""

import logging
from pathlib import Path

import webview

from . import applog
from .api import Api

WINDOW_TITLE = "set-geo-loc"
WEB_DIR = Path(__file__).parent / "web"
INDEX_PATH = WEB_DIR / "index.html"
ICON_PATH = WEB_DIR / "logo.png"


def main():
    applog.configure()
    logging.getLogger(__name__).info(applog.SESSION_START_MESSAGE)
    api = Api()
    window = webview.create_window(
        WINDOW_TITLE,
        str(INDEX_PATH),
        js_api=api,
        width=1040,
        height=780,
        min_size=(860, 620),
    )
    # Push run status and store changes to the page; the window close
    # event detaches the api so the store watcher thread stops.
    api.attach_window(window)
    events = getattr(window, "events", None)
    if events is not None and hasattr(events, "closed"):
        events.closed += api.detach_window
    webview.start(icon=str(ICON_PATH))
