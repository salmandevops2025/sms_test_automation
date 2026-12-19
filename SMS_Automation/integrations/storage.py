"""Atomic file storage and dataset validation for SMS campaign executions."""

from __future__ import annotations

import csv
import json
import os
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

EXPECTED_CSV_COLUMNS = [
    "campaign_id",
    "execution_id",
    "recipient_id",
    "phone_number",
    "expected_message",
]

RECEIVED_CSV_COLUMNS = [
    "campaign_id",
    "execution_id",
    "recipient_id",
    "phone_number",
    "received_message",
    "received_timestamp",
    "message_id",
]

METADATA_REQUIRED_KEYS = [
    "campaign_id",
    "execution_id",
    "campaign_name",
    "execution_timestamp",
    "test_mode",
    "expected_recipient_count",
]


def atomic_write_text(target_path: Path, content: str, encoding: str = "utf-8") -> None:
    """Write text atomically using a temporary file in the same directory and os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(target_path.parent), prefix=".tmp_", suffix=target_path.suffix)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def atomic_write_csv(target_path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    """Write CSV atomically using a temporary file and os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    # Preserve any extra optional columns (such as delivery_latency_ms) in deterministic order
    all_fields = list(fieldnames)
    for row in rows:
        for k in row.keys():
            if k not in all_fields:
                all_fields.append(k)
    fd, tmp_path = tempfile.mkstemp(dir=str(target_path.parent), prefix=".tmp_", suffix=".csv")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=all_fields)
            writer.writeheader()
            for row in rows:
                writer.writerow({k: row.get(k, "") for k in all_fields})
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def atomic_write_json(target_path: Path, data: dict[str, Any]) -> None:
    """Write JSON atomically."""
    atomic_write_text(target_path, json.dumps(data, indent=2, ensure_ascii=False))


def validate_csv_structure(csv_path: Path, required_columns: list[str]) -> tuple[bool, str, list[dict[str, str]]]:
    """Validate that a CSV exists, is readable, and contains all required columns."""
    if not csv_path.exists():
        return False, f"Missing file: {csv_path.name}", []
    try:
        with csv_path.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames is None:
                return False, f"Empty or headerless CSV: {csv_path.name}", []
            missing = [col for col in required_columns if col not in reader.fieldnames]
            if missing:
                return False, f"Missing columns in {csv_path.name}: {missing}", []
            rows = list(reader)
            return True, "OK", rows
    except Exception as exc:
        return False, f"Invalid CSV {csv_path.name}: {exc}", []


def validate_metadata(metadata_path: Path) -> tuple[bool, str, dict[str, Any]]:
    """Validate metadata.json structure and required keys."""
    if not metadata_path.exists():
        return False, "Missing metadata.json", {}
    try:
        data = json.loads(metadata_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return False, "metadata.json must be a JSON object", {}
        missing = [k for k in METADATA_REQUIRED_KEYS if k not in data]
        if missing:
            return False, f"Missing keys in metadata.json: {missing}", data
        return True, "OK", data
    except Exception as exc:
        return False, f"Invalid metadata.json: {exc}", {}


def generate_execution_folder_name(now: datetime | None = None) -> tuple[str, str]:
    """Return (folder_name, execution_id) using campaign_YYYYMMDD_HHMMSS and unique ID."""
    ts = now or datetime.now()
    stamp = ts.strftime("%Y%m%d_%H%M%S")
    short_uid = uuid.uuid4().hex[:6].upper()
    folder_name = f"campaign_{stamp}"
    execution_id = f"EXE-{stamp}-{short_uid}"
    return folder_name, execution_id


def create_campaign_input_dataset(
    input_root: Path,
    campaign_id: str,
    campaign_name: str,
    test_mode: str,
    expected_rows: list[dict[str, Any]],
    received_rows: list[dict[str, Any]],
    execution_id: str | None = None,
    simulated: bool = True,
    extra_metadata: dict[str, Any] | None = None,
) -> Path:
    """
    Create a timestamped campaign folder in input/, write expected_sms.csv,
    received_sms.csv, metadata.json atomically, validate all files, and
    create the READY marker only if validation succeeds.
    """
    now = datetime.now()
    folder_name, gen_exec_id = generate_execution_folder_name(now)
    exec_id = execution_id or gen_exec_id

    target_dir = input_root / folder_name
    if target_dir.exists():
        # Prevent collision if two runs happen within the same second
        target_dir = input_root / f"{folder_name}_{exec_id.split('-')[-1]}"
    target_dir.mkdir(parents=True, exist_ok=True)

    expected_path = target_dir / "expected_sms.csv"
    received_path = target_dir / "received_sms.csv"
    metadata_path = target_dir / "metadata.json"
    ready_path = target_dir / "READY"

    atomic_write_csv(expected_path, EXPECTED_CSV_COLUMNS, expected_rows)
    atomic_write_csv(received_path, RECEIVED_CSV_COLUMNS, received_rows)

    metadata = {
        "campaign_id": campaign_id,
        "execution_id": exec_id,
        "campaign_name": campaign_name,
        "execution_timestamp": now.isoformat(timespec="seconds"),
        "test_mode": test_mode,
        "simulated": simulated,
        "expected_recipient_count": len(expected_rows),
    }
    if extra_metadata:
        metadata.update(extra_metadata)
    atomic_write_json(metadata_path, metadata)

    ok_exp, msg_exp, _ = validate_csv_structure(expected_path, EXPECTED_CSV_COLUMNS)
    ok_rec, msg_rec, _ = validate_csv_structure(received_path, RECEIVED_CSV_COLUMNS)
    ok_meta, msg_meta, _ = validate_metadata(metadata_path)

    if not (ok_exp and ok_rec and ok_meta):
        raise ValueError(f"Dataset validation failed before READY: exp={msg_exp}, rec={msg_rec}, meta={msg_meta}")

    atomic_write_text(ready_path, f"READY {exec_id} {now.isoformat(timespec='seconds')}\n")
    return target_dir
