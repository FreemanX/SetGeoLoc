"""Application entry point: run the CLI, or create the window and start pywebview."""

import logging
import sys
from pathlib import Path

import webview

from . import applog, cli
from .api import Api

WINDOW_TITLE = "set-geo-loc"
WEB_DIR = Path(__file__).parent / "web"
INDEX_PATH = WEB_DIR / "index.html"
ICON_PATH = WEB_DIR / "logo.png"


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    # macOS LaunchServices passes -psn_... when opening the .app bundle;
    # it is not a user command, so the window still launches.
    args = [arg for arg in args if not arg.startswith("-psn_")]
    if args:
        # Returning the code lets the console script exit with it and keeps
        # app.main([...]) callable in tests without a SystemExit.
        return cli.run(args)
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
