"""Phase 5: Configurable Normalization, Fuzzy Matching, Timing/Timezone Checks, and Optional Semantic Interface."""

from __future__ import annotations

import os
import re
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any
from zoneinfo import ZoneInfo


@dataclass
class NormalizationConfig:
    collapse_whitespace: bool = False
    normalize_smart_quotes: bool = False
    case_insensitive: bool = False
    unicode_form: str | None = None  # None, "NFC", or "NFKC"
    strip_prefixes: tuple[str, ...] = ()

    def is_active(self) -> bool:
        return any([self.collapse_whitespace, self.normalize_smart_quotes, self.case_insensitive, self.unicode_form, self.strip_prefixes])

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["strip_prefixes"] = list(self.strip_prefixes)
        return d


def normalize_text(text: str, cfg: NormalizationConfig | None = None) -> str:
    if not cfg or not cfg.is_active():
        return text
    out = text
    for prefix in cfg.strip_prefixes:
        if prefix and out.startswith(prefix):
            out = out[len(prefix):]
            break
    if cfg.unicode_form in ("NFC", "NFKC", "NFD", "NFKD"):
        out = unicodedata.normalize(cfg.unicode_form, out)
    if cfg.normalize_smart_quotes:
        out = (
            out.replace("\u2018", "'")
            .replace("\u2019", "'")
            .replace("\u201c", '"')
            .replace("\u201d", '"')
            .replace("\u2013", "-")
            .replace("\u2014", "-")
        )
    if cfg.collapse_whitespace:
        out = re.sub(r"\s+", " ", out).strip()
    if cfg.case_insensitive:
        out = out.lower()
    return out


def levenshtein_distance(a: str, b: str) -> int:
    """Compute exact Levenshtein edit distance between two strings."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def similarity_score(a: str, b: str) -> float:
    return round(SequenceMatcher(None, a, b).ratio(), 4)


def classify_mismatch(expected: str, received: str, near_miss_threshold: float = 0.80) -> dict[str, Any]:
    """Classify a content mismatch as 'near_miss' or 'total_mismatch' with edit distance & similarity."""
    score = similarity_score(expected, received)
    dist = levenshtein_distance(expected, received)
    category = "near_miss" if score >= near_miss_threshold else "total_mismatch"
    return {
        "classification": category,
        "similarity": score,
        "edit_distance": dist,
        "threshold": near_miss_threshold,
    }


def check_schedule_timing(
    scheduled_iso: str,
    actual_iso: str,
    tolerance_seconds: int = 60,
    target_tz: str = "UTC",
) -> tuple[bool, float, str]:
    """
    Compare scheduled vs actual send timestamps (supporting IST, UTC, and US DST timezones).
    Returns (within_tolerance, delta_seconds, detail_message).
    """
    tz = ZoneInfo(target_tz)
    sched_dt = datetime.fromisoformat(scheduled_iso)
    actual_dt = datetime.fromisoformat(actual_iso)
    if sched_dt.tzinfo is None:
        sched_dt = sched_dt.replace(tzinfo=tz)
    if actual_dt.tzinfo is None:
        actual_dt = actual_dt.replace(tzinfo=tz)

    sched_utc = sched_dt.astimezone(ZoneInfo("UTC"))
    actual_utc = actual_dt.astimezone(ZoneInfo("UTC"))
    delta = (actual_utc - sched_utc).total_seconds()
    within = abs(delta) <= tolerance_seconds
    msg = (
        f"Timing OK (delta={delta:.1f}s <= {tolerance_seconds}s)"
        if within
        else f"Schedule timing violation (delta={delta:.1f}s > {tolerance_seconds}s)"
    )
    return within, delta, msg


class SemanticCheckerInterface(ABC):
    """Optional LLM-based semantic equivalence checker (disabled by default)."""

    @abstractmethod
    def is_semantically_equivalent(self, expected: str, received: str) -> tuple[bool, str]:
        """Return (equivalent, explanation)."""


class NoOpSemanticChecker(SemanticCheckerInterface):
    """Default disabled semantic checker. Never calls external APIs."""

    def __init__(self) -> None:
        self.enabled = (
            os.getenv("LLM_SEMANTIC_ENABLED", "false").lower() == "true"
            and os.getenv("LLM_SEMANTIC_APPROVED", "false").lower() == "true"
            and bool(os.getenv("LLM_SEMANTIC_API_KEY", "").strip())
        )

    def is_semantically_equivalent(self, expected: str, received: str) -> tuple[bool, str]:
        if not self.enabled:
            return False, "LLM semantic check disabled."
        return False, "No external LLM provider configured."
