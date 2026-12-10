"""Structured rotating JSONL telemetry logger for live debugging and Drive sync."""
from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
import os
from datetime import datetime, timezone, timedelta
from typing import Any

DHAKA_TZ = timezone(timedelta(hours=6))


class TelemetryLogger:
    """Writes bounded structured JSONL events to logs/night_watch.jsonl."""

    def __init__(self, log_dir: str = "logs", filename: str = "night_watch.jsonl", max_bytes: int = 10 * 1024 * 1024, backup_count: int = 2) -> None:
        self.log_dir = log_dir
        self.log_path = os.path.join(log_dir, filename)
        os.makedirs(log_dir, exist_ok=True)

        self._logger = logging.getLogger("night_watch.telemetry")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False

        if not self._logger.handlers:
            handler = RotatingFileHandler(
                self.log_path,
                maxBytes=max_bytes,
                backupCount=backup_count,
                encoding="utf-8",
            )
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._logger.addHandler(handler)

    def log(self, event_kind: str, **fields: Any) -> None:
        record = {
            "logged_at": datetime.now(DHAKA_TZ).isoformat(timespec="milliseconds"),
            "kind": event_kind,
            **fields,
        }
        try:
            self._logger.info(json.dumps(record, ensure_ascii=False, default=str))
        except Exception:
            pass


telemetry = TelemetryLogger()
