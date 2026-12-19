"""Configurable Fault-Injection Layer for MockSMSGateway (Phase 1)."""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

SUPPORTED_FAULTS = {
    "drop_message",
    "duplicate_message",
    "delay_message",
    "reorder_messages",
    "truncate_message",
    "corrupt_encoding",
    "swap_name",
    "swap_date",
    "swap_time",
    "wrong_phone_number",
    "wrong_recipient_id",
    "wrong_execution_id",
}


@dataclass
class FaultRule:
    type: str
    recipient_id: str | None = None  # None = apply to campaign / random recipient
    probability: float = 1.0
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class FaultConfig:
    seed: int = 42
    faults: list[FaultRule] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FaultConfig:
        seed = int(data.get("seed", 42))
        rules: list[FaultRule] = []
        for item in data.get("faults", []):
            ftype = item["type"]
            if ftype not in SUPPORTED_FAULTS:
                raise ValueError(f"Unsupported fault type: {ftype}")
            rules.append(
                FaultRule(
                    type=ftype,
                    recipient_id=item.get("recipient_id"),
                    probability=float(item.get("probability", 1.0)),
                    params=dict(item.get("params", {})),
                )
            )
        return cls(seed=seed, faults=rules)

    @classmethod
    def from_file(cls, path: Path, profile: str | None = None) -> FaultConfig:
        raw_text = path.read_text(encoding="utf-8")
        if path.suffix.lower() in (".yaml", ".yml"):
            data = yaml.safe_load(raw_text) or {}
        else:
            data = json.loads(raw_text)
        if profile and "profiles" in data:
            if profile not in data["profiles"]:
                raise KeyError(f"Fault profile '{profile}' not found in {path.name}")
            return cls.from_dict(data["profiles"][profile])
        return cls.from_dict(data)


class FaultInjector:
    """Deterministic, seeded fault injector operating on simulated received SMS batches."""

    def __init__(self, config: FaultConfig | None = None):
        self.config = config or FaultConfig()
        self.rng = random.Random(self.config.seed)
        self.applied_faults: list[dict[str, Any]] = []

    def _matches_recipient(self, rule: FaultRule, recipient_id: str) -> bool:
        if rule.recipient_id and rule.recipient_id != recipient_id:
            return False
        return self.rng.random() <= rule.probability

    def apply(self, received_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Apply configured per-recipient and campaign-level faults deterministically."""
        output: list[dict[str, Any]] = []
        reorder_requested = False

        for row in received_rows:
            rid = row.get("recipient_id", "")
            current_rows = [dict(row)]

            for rule in self.config.faults:
                if rule.type == "reorder_messages":
                    reorder_requested = True
                    continue
                if not self._matches_recipient(rule, rid):
                    continue

                if rule.type == "drop_message":
                    self.applied_faults.append({"fault": "drop_message", "recipient_id": rid})
                    current_rows = []
                    break

                new_rows: list[dict[str, Any]] = []
                for item in current_rows:
                    item = dict(item)
                    msg = item.get("received_message", "")

                    if rule.type == "duplicate_message":
                        dup = dict(item)
                        dup["message_id"] = f"{item.get('message_id', 'SIM')}-DUP"
                        new_rows.append(item)
                        new_rows.append(dup)
                        self.applied_faults.append({"fault": "duplicate_message", "recipient_id": rid})
                        continue

                    if rule.type == "delay_message":
                        delay_ms = int(rule.params.get("delay_ms", 1500))
                        ts_str = item.get("received_timestamp") or datetime.now().isoformat(timespec="seconds")
                        try:
                            dt = datetime.fromisoformat(ts_str) + timedelta(milliseconds=delay_ms)
                            item["received_timestamp"] = dt.isoformat(timespec="seconds")
                        except ValueError:
                            pass
                        item["delivery_latency_ms"] = delay_ms
                        self.applied_faults.append({"fault": "delay_message", "recipient_id": rid, "delay_ms": delay_ms})

                    elif rule.type == "truncate_message":
                        max_len = int(rule.params.get("max_length", 25))
                        item["received_message"] = msg[:max_len]
                        self.applied_faults.append({"fault": "truncate_message", "recipient_id": rid})

                    elif rule.type == "corrupt_encoding":
                        # Replace ASCII characters with mojibake / replacement chars
                        item["received_message"] = msg.replace("a", "\ufffd").replace("e", "\xc3\xa9")
                        self.applied_faults.append({"fault": "corrupt_encoding", "recipient_id": rid})

                    elif rule.type == "swap_name":
                        new_name = rule.params.get("new_name", "UnknownPatient")
                        item["received_message"] = re.sub(r"^Hi [^,]+,", f"Hi {new_name},", msg)
                        self.applied_faults.append({"fault": "swap_name", "recipient_id": rid})

                    elif rule.type == "swap_date":
                        new_date = rule.params.get("new_date", "December 31")
                        item["received_message"] = re.sub(
                            r"(scheduled for )(.+?)( at )",
                            rf"\g<1>{new_date}\g<3>",
                            msg,
                            flags=re.IGNORECASE,
                        )
                        self.applied_faults.append({"fault": "swap_date", "recipient_id": rid})

                    elif rule.type == "swap_time":
                        new_time = rule.params.get("new_time", "11:59 PM")
                        item["received_message"] = re.sub(
                            r"( at )([^.]+)(\.)",
                            rf"\g<1>{new_time}\g<3>",
                            msg,
                            flags=re.IGNORECASE,
                        )
                        self.applied_faults.append({"fault": "swap_time", "recipient_id": rid})

                    elif rule.type == "wrong_phone_number":
                        item["phone_number"] = rule.params.get("phone_number", "+15559990000")
                        self.applied_faults.append({"fault": "wrong_phone_number", "recipient_id": rid})

                    elif rule.type == "wrong_recipient_id":
                        item["recipient_id"] = rule.params.get("recipient_id", "REC-WRONG")
                        self.applied_faults.append({"fault": "wrong_recipient_id", "recipient_id": rid})

                    elif rule.type == "wrong_execution_id":
                        item["execution_id"] = rule.params.get("execution_id", "EXE-WRONG-999")
                        self.applied_faults.append({"fault": "wrong_execution_id", "recipient_id": rid})

                    new_rows.append(item)
                current_rows = new_rows

            output.extend(current_rows)

        if reorder_requested and len(output) > 1:
            original_order = [r.get("recipient_id") for r in output]
            self.rng.shuffle(output)
            if [r.get("recipient_id") for r in output] == original_order:
                output.reverse()
            self.applied_faults.append({"fault": "reorder_messages", "count": len(output)})

        return output
