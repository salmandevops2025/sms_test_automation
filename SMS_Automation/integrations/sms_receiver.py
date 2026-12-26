"""Modular SMS Receiver Interface supporting Android ADB, Webhook, and Manual CSV import."""

from __future__ import annotations

import base64
import csv
import json
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from typing import Any

from integrations.reporting import mask_phone_number
from integrations.storage import RECEIVED_CSV_COLUMNS, atomic_write_csv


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


class VirtualNumberProvider(ABC):
    """Read-only interface for fetching inbound SMS from a virtual test number API (never sends SMS)."""

    @abstractmethod
    def fetch_messages(
        self,
        recipient_phone: str | None = None,
        received_after: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return normalized inbound messages: [{message_id, to_phone, from_phone, body, received_timestamp}]."""


class MailosaurVirtualNumberProvider(VirtualNumberProvider):
    """
    Read-only Mailosaur virtual SMS receiver.
    Uses POST /api/messages/search?server={server_id} with HTTP Basic Auth (api:<MAILOSAUR_API_KEY>).
    """

    def __init__(
        self,
        api_key: str | None = None,
        server_id: str | None = None,
        base_url: str | None = None,
        timeout: int = 15,
    ):
        self.api_key = (api_key if api_key is not None else os.getenv("MAILOSAUR_API_KEY", "")).strip()
        self.server_id = (server_id if server_id is not None else os.getenv("MAILOSAUR_SERVER_ID", "")).strip()
        self.base_url = (base_url or os.getenv("MAILOSAUR_BASE_URL", "https://mailosaur.com")).rstrip("/")
        self.timeout = timeout

    def fetch_messages(
        self,
        recipient_phone: str | None = None,
        received_after: str | None = None,
    ) -> list[dict[str, Any]]:
        if not self.api_key or not self.server_id:
            raise ValueError("MAILOSAUR_API_KEY and MAILOSAUR_SERVER_ID environment variables must be set.")

        params: dict[str, str] = {"server": self.server_id}
        if received_after:
            params["receivedAfter"] = received_after
        url = f"{self.base_url}/api/messages/search?{urllib.parse.urlencode(params)}"

        criteria: dict[str, Any] = {}
        if recipient_phone:
            criteria["sentTo"] = recipient_phone

        token = base64.b64encode(f"api:{self.api_key}".encode("utf-8")).decode("ascii")
        req = urllib.request.Request(
            url,
            data=json.dumps(criteria).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Basic {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        normalized: list[dict[str, Any]] = []
        for item in payload.get("items", []):
            to_list = item.get("to") or []
            from_list = item.get("from") or []
            to_phone = to_list[0].get("phone", "") if to_list and isinstance(to_list[0], dict) else ""
            from_phone = from_list[0].get("phone", "") if from_list and isinstance(from_list[0], dict) else ""
            text_obj = item.get("text") or {}
            body = text_obj.get("body", "") if isinstance(text_obj, dict) else (item.get("summary") or "")
            normalized.append(
                {
                    "message_id": str(item.get("id", "")),
                    "to_phone": to_phone or (recipient_phone or ""),
                    "from_phone": from_phone,
                    "body": body,
                    "received_timestamp": str(item.get("received") or datetime.now().isoformat(timespec="seconds")),
                }
            )
        return normalized


class TwilioInboundLogProvider(VirtualNumberProvider):
    """
    Read-only Twilio inbound-log receiver.
    Uses GET /2010-04-01/Accounts/{AccountSid}/Messages.json?To={virtual_number}.
    """

    def __init__(
        self,
        account_sid: str | None = None,
        auth_token: str | None = None,
        virtual_number: str | None = None,
        base_url: str | None = None,
        timeout: int = 15,
    ):
        self.account_sid = (account_sid if account_sid is not None else os.getenv("TWILIO_ACCOUNT_SID", "")).strip()
        self.auth_token = (auth_token if auth_token is not None else os.getenv("TWILIO_AUTH_TOKEN", "")).strip()
        self.virtual_number = (
            virtual_number
            if virtual_number is not None
            else (os.getenv("TWILIO_VIRTUAL_NUMBER") or os.getenv("TWILIO_FROM_NUMBER", ""))
        ).strip()
        self.base_url = (base_url or os.getenv("TWILIO_API_BASE_URL", "https://api.twilio.com")).rstrip("/")
        self.timeout = timeout

    def fetch_messages(
        self,
        recipient_phone: str | None = None,
        received_after: str | None = None,
    ) -> list[dict[str, Any]]:
        if not self.account_sid or not self.auth_token:
            raise ValueError("TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN environment variables must be set.")

        target_to = (recipient_phone or self.virtual_number).strip()
        params: dict[str, str] = {}
        if target_to:
            params["To"] = target_to
        if received_after:
            params["DateSent>"] = received_after[:10]
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        url = f"{self.base_url}/2010-04-01/Accounts/{self.account_sid}/Messages.json{query}"

        token = base64.b64encode(f"{self.account_sid}:{self.auth_token}".encode("utf-8")).decode("ascii")
        req = urllib.request.Request(
            url,
            method="GET",
            headers={"Authorization": f"Basic {token}", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        normalized: list[dict[str, Any]] = []
        for msg in payload.get("messages", []):
            direction = str(msg.get("direction", "inbound")).lower()
            if direction and not direction.startswith("inbound"):
                continue
            normalized.append(
                {
                    "message_id": str(msg.get("sid", "")),
                    "to_phone": str(msg.get("to", target_to)),
                    "from_phone": str(msg.get("from", "")),
                    "body": str(msg.get("body", "")),
                    "received_timestamp": str(msg.get("date_sent") or msg.get("date_created") or datetime.now().isoformat(timespec="seconds")),
                }
            )
        return normalized


def _digits_only(phone: str) -> str:
    return re.sub(r"\D", "", phone or "")


def _extract_expected_name(expected_row: dict[str, Any]) -> str:
    if expected_row.get("name"):
        return str(expected_row["name"]).strip()
    msg = str(expected_row.get("expected_message", ""))
    m = re.match(r"^\s*Hi\s+([^,]+),", msg, flags=re.IGNORECASE)
    return m.group(1).strip() if m else ""


class VirtualNumberReceiver(BaseSMSReceiver):
    """
    Pluggable read-only receiver that fetches inbound SMS from a virtual test number API
    (Mailosaur, Twilio inbound logs, etc.), matches them to expected rows using a configurable
    rule in metadata.json (`by_phone`, `by_unique_name`, or `by_test_token`), flags ambiguous
    matches instead of guessing, and writes received_sms.csv.
    """

    VALID_MATCHING_RULES = ("by_phone", "by_unique_name", "by_test_token")

    def __init__(
        self,
        provider: VirtualNumberProvider,
        matching_rule: str = "by_phone",
        expected_rows: list[dict[str, Any]] | None = None,
        received_after: str | None = None,
    ):
        if matching_rule not in self.VALID_MATCHING_RULES:
            raise ValueError(f"Unsupported matching_rule '{matching_rule}'. Expected one of {self.VALID_MATCHING_RULES}.")
        self.provider = provider
        self.matching_rule = matching_rule
        self.expected_rows = expected_rows or []
        self.received_after = received_after
        self.last_ambiguous_matches: list[dict[str, Any]] = []

    def _matches_rule(self, exp: dict[str, Any], msg: dict[str, Any], rule: str) -> bool:
        body = str(msg.get("body", ""))
        if rule == "by_phone":
            exp_digits = _digits_only(str(exp.get("phone_number", "")))
            msg_digits = _digits_only(str(msg.get("to_phone", "")))
            return bool(exp_digits and msg_digits and exp_digits == msg_digits)
        if rule == "by_unique_name":
            name = _extract_expected_name(exp)
            return bool(name and re.search(rf"\b{re.escape(name)}\b", body, flags=re.IGNORECASE))
        if rule == "by_test_token":
            token = str(exp.get("test_token") or exp.get("execution_id") or "").strip()
            return bool(token and token in body)
        return False

    def fetch_received_sms(
        self,
        campaign_id: str,
        execution_id: str,
        expected_rows: list[dict[str, Any]] | None = None,
        matching_rule: str | None = None,
    ) -> list[dict[str, Any]]:
        rule = matching_rule or self.matching_rule
        if rule not in self.VALID_MATCHING_RULES:
            raise ValueError(f"Unsupported matching_rule '{rule}'. Expected one of {self.VALID_MATCHING_RULES}.")

        rows_to_match = expected_rows if expected_rows is not None else self.expected_rows
        inbound_messages = self.provider.fetch_messages(received_after=self.received_after)
        self.last_ambiguous_matches = []

        if not rows_to_match:
            return [
                {
                    "campaign_id": campaign_id,
                    "execution_id": execution_id,
                    "recipient_id": "",
                    "phone_number": m.get("to_phone", ""),
                    "received_message": m.get("body", ""),
                    "received_timestamp": m.get("received_timestamp") or datetime.now().isoformat(timespec="seconds"),
                    "message_id": m.get("message_id", ""),
                }
                for m in inbound_messages
            ]

        records: list[dict[str, Any]] = []
        for exp in rows_to_match:
            rid = str(exp.get("recipient_id", ""))
            candidates = [m for m in inbound_messages if self._matches_rule(exp, m, rule)]
            if len(candidates) == 1:
                m = candidates[0]
                records.append(
                    {
                        "campaign_id": campaign_id,
                        "execution_id": execution_id,
                        "recipient_id": rid,
                        "phone_number": str(exp.get("phone_number") or m.get("to_phone", "")),
                        "received_message": m.get("body", ""),
                        "received_timestamp": m.get("received_timestamp") or datetime.now().isoformat(timespec="seconds"),
                        "message_id": m.get("message_id", ""),
                    }
                )
            elif len(candidates) > 1:
                self.last_ambiguous_matches.append(
                    {
                        "recipient_id": rid,
                        "phone_number": mask_phone_number(str(exp.get("phone_number", ""))),
                        "matching_rule": rule,
                        "candidate_count": len(candidates),
                        "candidate_message_ids": [c.get("message_id", "") for c in candidates],
                    }
                )
        return records

    def write_received_csv(self, campaign_dir: Path) -> Path:
        """Read metadata.json + expected_sms.csv from campaign_dir, fetch inbound SMS, and write received_sms.csv."""
        meta = json.loads((campaign_dir / "metadata.json").read_text(encoding="utf-8"))
        campaign_id = str(meta["campaign_id"])
        execution_id = str(meta["execution_id"])
        rule = str(meta.get("matching_rule") or self.matching_rule)

        with (campaign_dir / "expected_sms.csv").open("r", encoding="utf-8", newline="") as f:
            expected_rows = list(csv.DictReader(f))

        received_rows = self.fetch_received_sms(
            campaign_id=campaign_id,
            execution_id=execution_id,
            expected_rows=expected_rows,
            matching_rule=rule,
        )
        out_path = campaign_dir / "received_sms.csv"
        atomic_write_csv(out_path, RECEIVED_CSV_COLUMNS, received_rows)
        return out_path
