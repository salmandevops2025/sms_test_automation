"""Retry helper with exponential backoff and jitter (Phase 2)."""

from __future__ import annotations

import random
import time
from typing import Callable, TypeVar

T = TypeVar("T")


def retry_with_backoff(
    fn: Callable[[], T],
    max_attempts: int = 3,
    base_delay_sec: float = 0.25,
    max_delay_sec: float = 4.0,
    jitter_ratio: float = 0.25,
    retry_exceptions: tuple[type[BaseException], ...] = (Exception,),
) -> T:
    """Execute `fn` with exponential backoff and full/bounded jitter."""
    last_exc: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except retry_exceptions as exc:
            last_exc = exc
            if attempt >= max_attempts:
                break
            delay = min(max_delay_sec, base_delay_sec * (2 ** (attempt - 1)))
            jitter = delay * jitter_ratio * random.random()
            time.sleep(delay + jitter)
    assert last_exc is not None
    raise last_exc
