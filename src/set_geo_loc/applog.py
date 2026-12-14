"""Logging setup: info, warning and error messages go to a log file.

The file lives next to the location store in the project directory and is
covered by the repository-wide ``*.log`` ignore rule.
"""

import logging
import logging.handlers
import sys
from pathlib import Path

from .store import PROJECT_ROOT

LOG_PATH = PROJECT_ROOT / "set_geo_loc.log"
LOG_MAX_BYTES = 1_000_000
LOG_BACKUP_COUNT = 2
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
# The log window splits its view into sessions at this message; the web
# page keeps the same literal in its SESSION_START constant.
SESSION_START_MESSAGE = "set-geo-loc starting"


def configure(path=LOG_PATH):
    """Send INFO and above to the log file and stderr; idempotent."""
    path = Path(path)
    root = logging.getLogger()
    if any(
        getattr(handler, "baseFilename", None) == str(path)
        for handler in root.handlers
    ):
        return root
    root.setLevel(logging.INFO)
    formatter = logging.Formatter(LOG_FORMAT)
    file_handler = logging.handlers.RotatingFileHandler(
        path,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler(sys.stderr)
    stream_handler.setFormatter(formatter)
    root.addHandler(file_handler)
    root.addHandler(stream_handler)
    return root