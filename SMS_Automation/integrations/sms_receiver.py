"""Modular SMS Receiver Interface supporting Android ADB, Webhook, and Manual CSV import."""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from typing import Any


class BaseSMSReceiver(ABC):
    """Abstract interface for capturing actually received SMS messages."""

    @abstractmethod
    def fetch_received_sms(self, campaign_id: str, execution_id: str) -> list[dict[str, Any]]:
        """Return received SMS records matching RECEIVED_CSV_COLUMNS."""


class ManualCSVSMSReceiver(BaseSMSReceiver):
    """Option 3: Import received SMS records from a CSV file (works offline without real SMS)."""

    def __init__(self, csv_path: Path):
        self.csv_path = csv_path

    def fetch_received_sms(self, campaign_id: str, execution_id: str) -> list[dict[str, Any]]:
        if not self.csv_path.exists():
            raise FileNotFoundError(f"Manual received SMS CSV not found: {self.csv_path}")
        rows: list[dict[str, Any]] = []
        with self.csv_path.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                rows.append(
                    {
                        "campaign_id": row.get("campaign_id") or campaign_id,
                        "execution_id": row.get("execution_id") or execution_id,
                        "recipient_id": row.get("recipient_id", ""),
                        "phone_number": row.get("phone_number", ""),
                        "received_message": row.get("received_message", ""),
                        "received_timestamp": row.get("received_timestamp") or datetime.now().isoformat(timespec="seconds"),
                        "message_id": row.get("message_id", ""),
                    }
                )
        return rows


class WebhookSMSReceiver(BaseSMSReceiver):
    """Option 2: Read inbound SMS messages captured by the local webhook endpoint."""

    def __init__(self, webhook_store_path: Path):
        self.webhook_store_path = webhook_store_path

    def fetch_received_sms(self, campaign_id: str, execution_id: str) -> list[dict[str, Any]]:
        if not self.webhook_store_path.exists():
            return []
        records: list[dict[str, Any]] = []
        for line in self.webhook_store_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if item.get("campaign_id") == campaign_id and item.get("execution_id") == execution_id:
                records.append(item)
        return records


def find_adb_executable() -> str | None:
    """Locate adb on PATH or in the standard Windows Android SDK platform-tools folder."""
    on_path = shutil.which("adb")
    if on_path:
        return on_path
    local_app_data = os.getenv("LOCALAPPDATA", "")
    if local_app_data:
        candidate = Path(local_app_data) / "Android" / "Sdk" / "platform-tools" / "adb.exe"
        if candidate.exists():
            return str(candidate)
    return None


def parse_adb_sms_rows(
    stdout: str,
    campaign_id: str,
    execution_id: str,
    device_type: str = "emulator",
) -> list[dict[str, Any]]:
    """Parse `adb shell content query --uri content://sms/inbox` output safely even with commas in body."""
    row_re = re.compile(r"_id=(?P<_id>\S+?),\s*address=(?P<address>[^,]+),\s*body=(?P<body>.*?),\s*date=(?P<date>\S+)")
    records: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        m = row_re.search(line)
        if not m:
            continue
        records.append(
            {
                "campaign_id": campaign_id,
                "execution_id": execution_id,
                "recipient_id": "",
                "phone_number": m.group("address").strip(),
                "received_message": m.group("body").strip(),
                "received_timestamp": datetime.now().isoformat(timespec="seconds"),
                "message_id": f"ADB-{m.group('_id').strip()}",
                "capture_source": device_type,
            }
        )
    return records


class AndroidADBSMSReceiver(BaseSMSReceiver):
    """
    Option 1: Permission-based Android SMS capture via ADB for an Android Emulator
    or an owned & authorized physical test device.
    Requires ANDROID_SMS_CAPTURE_AUTHORIZED=true.
    """

    def __init__(self, device_serial: str | None = None):
        self.device_serial = (device_serial or os.getenv("ANDROID_DEVICE_SERIAL", "")).strip()
        self.authorized = os.getenv("ANDROID_SMS_CAPTURE_AUTHORIZED", "false").lower() == "true"

    @property
    def device_type(self) -> str:
        if self.device_serial.startswith("emulator-"):
            return "emulator"
        return "physical_device"

    def _adb_cmd(self) -> list[str]:
        adb = find_adb_executable()
        if not adb:
            raise FileNotFoundError("adb executable not found on PATH or %LOCALAPPDATA%\\Android\\Sdk\\platform-tools\\adb.exe")
        cmd = [adb]
        if self.device_serial:
            cmd.extend(["-s", self.device_serial])
        return cmd

    def send_emulator_sms(self, sender_phone: str, message: str) -> None:
        """Deliver a test SMS to a running Android Emulator using `adb emu sms send`."""
        if not self.authorized:
            raise PermissionError("Android SMS capture is not authorized.")
        cmd = self._adb_cmd() + ["emu", "sms", "send", sender_phone, message]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"adb emu sms send failed: {proc.stderr.strip() or proc.stdout.strip()}")

    def fetch_received_sms(self, campaign_id: str, execution_id: str) -> list[dict[str, Any]]:
        if not self.authorized:
            raise PermissionError(
                "Android SMS capture is not authorized. Set ANDROID_SMS_CAPTURE_AUTHORIZED=true for your owned test device or emulator."
            )
        cmd = self._adb_cmd() + [
            "shell",
            "content",
            "query",
            "--uri",
            "content://sms/inbox",
            "--projection",
            "_id:address:body:date",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"ADB query failed: {proc.stderr.strip()}")
        return parse_adb_sms_rows(proc.stdout, campaign_id=campaign_id, execution_id=execution_id, device_type=self.device_type)
