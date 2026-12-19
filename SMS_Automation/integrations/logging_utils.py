"""Phase 6: Structured JSON Logging with campaign_id and execution_id in every log line."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any


class JsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON with campaign_id and execution_id."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "campaign_id": getattr(record, "campaign_id", ""),
            "execution_id": getattr(record, "execution_id", ""),
            "message": record.getMessage(),
        }
        return json.dumps(payload, ensure_ascii=False)


def get_structured_logger(name: str, log_file: Path | None = None) -> logging.Logger:
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fmt = JsonFormatter()
        stream_h = logging.StreamHandler()
        stream_h.setFormatter(fmt)
        logger.addHandler(stream_h)
        if log_file is not None:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            file_h = logging.FileHandler(log_file, encoding="utf-8")
            file_h.setFormatter(fmt)
            logger.addHandler(file_h)
    return logger


def log_with_context(
    logger: logging.Logger,
    level: int,
    message: str,
    campaign_id: str = "",
    execution_id: str = "",
) -> None:
    logger.log(level, message, extra={"campaign_id": campaign_id, "execution_id": execution_id})
