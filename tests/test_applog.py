"""applog.configure sends info and error messages to a log file."""

import logging

from set_geo_loc import applog


def test_configure_writes_info_and_error(tmp_path):
    path = tmp_path / "app.log"
    root = applog.configure(path)
    added = root.handlers[-2:]
    try:
        logging.getLogger("test").info("hello file")
        logging.getLogger("test").error("boom")
        for handler in added:
            handler.flush()
        text = path.read_text(encoding="utf-8")
        assert "hello file" in text
        assert "boom" in text
    finally:
        for handler in added:
            root.removeHandler(handler)


def test_configure_is_idempotent(tmp_path):
    path = tmp_path / "app.log"
    applog.configure(path)
    first = len([
        h for h in logging.getLogger().handlers
        if getattr(h, "baseFilename", None) == str(path)
    ])
    applog.configure(path)
    second = len([
        h for h in logging.getLogger().handlers
        if getattr(h, "baseFilename", None) == str(path)
    ])
    assert first == second == 1


def test_configure_uses_rotating_file_handler(tmp_path):
    import logging.handlers

    path = tmp_path / "app.log"
    root = applog.configure(path)
    added = root.handlers[-2:]
    try:
        file_handlers = [
            h for h in added
            if isinstance(h, logging.handlers.RotatingFileHandler)
        ]
        assert len(file_handlers) == 1
        assert file_handlers[0].maxBytes == applog.LOG_MAX_BYTES
    finally:
        for handler in added:
            root.removeHandler(handler)