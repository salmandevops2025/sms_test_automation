"""SMS Delivery Gateways: Simulation Mode (Mock + optional playSMS) and Real Mode (Twilio)."""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

from integrations.reporting import mask_phone_number


@dataclass
class SendResult:
    """Result of an outbound SMS dispatch attempt."""

    recipient_id: str
    phone_number: str
    message: str
    status: str
    provider: str
    message_id: str
    simulated: bool
    timestamp: str
    raw_response: dict[str, Any]


class MockSMSGateway:
    """Local Mock SMS Gateway for free offline simulation (Mode A)."""

    def __init__(
        self,
        log_file: Path,
        playsms_enabled: bool = False,
        playsms_url: str = "",
        playsms_user: str = "",
        playsms_token: str = "",
        fault_config: Any = None,
    ):
        self.log_file = log_file
        self.playsms_enabled = playsms_enabled
        self.playsms_url = playsms_url
        self.playsms_user = playsms_user
        self.playsms_token = playsms_token
        self.fault_config = fault_config
        self.log_file.parent.mkdir(parents=True, exist_ok=True)

    def simulate_received_batch(self, received_rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Apply configured fault-injection rules to simulated received SMS records."""
        if not self.fault_config:
            return received_rows, []
        from integrations.fault_injector import FaultInjector

        injector = FaultInjector(self.fault_config)
        faulted = injector.apply(received_rows)
        return faulted, injector.applied_faults

    def send_sms(self, campaign_id: str, execution_id: str, recipient_id: str, phone_number: str, message: str) -> SendResult:
        now = datetime.now().isoformat(timespec="seconds")
        msg_id = f"SIM-{uuid.uuid4().hex[:10].upper()}"
        playsms_info: dict[str, Any] | None = None

        if self.playsms_enabled and self.playsms_url and self.playsms_token:
            try:
                resp = requests.get(
                    self.playsms_url,
                    params={
                        "app": "ws",
                        "u": self.playsms_user,
                        "h": self.playsms_token,
                        "op": "pv",
                        "to": phone_number,
                        "msg": message,
                    },
                    timeout=5,
                )
                playsms_info = {"status_code": resp.status_code, "body": resp.text[:200]}
            except Exception as exc:
                playsms_info = {"error": str(exc)}

        record = {
            "campaign_id": campaign_id,
            "execution_id": execution_id,
            "recipient_id": recipient_id,
            "phone_number": mask_phone_number(phone_number),
            "message": message,
            "status": "SIMULATED_SENT",
            "provider": "local_mock_gateway",
            "message_id": msg_id,
            "simulated": True,
            "mode": "simulation",
            "timestamp": now,
            "playsms_forward": playsms_info,
        }
        with self.log_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

        return SendResult(
            recipient_id=recipient_id,
            phone_number=phone_number,
            message=message,
            status="SIMULATED_SENT",
            provider="local_mock_gateway",
            message_id=msg_id,
            simulated=True,
            timestamp=now,
            raw_response=record,
        )


class PlaySMSGateway:
    """playSMS HTTP Webservices API Gateway (official parameters: app=ws, u, h, op=pv, to, msg)."""

    def __init__(self, base_url: str = "", username: str = "", token: str = "") -> None:
        self.base_url = (base_url or os.getenv("PLAYSMS_URL", "http://127.0.0.1:8088/index.php")).strip()
        self.username = (username or os.getenv("PLAYSMS_USERNAME", "admin")).strip()
        self.token = (token or os.getenv("PLAYSMS_TOKEN", "")).strip()

    def send_sms(
        self,
        campaign_id: str,
        execution_id: str,
        recipient_id: str,
        phone_number: str,
        message: str,
    ) -> SendResult:
        if not self.token:
            raise RuntimeError("PLAYSMS_TOKEN is not configured.")
        resp = requests.get(
            self.base_url,
            params={
                "app": "ws",
                "u": self.username,
                "h": self.token,
                "op": "pv",
                "to": phone_number,
                "msg": message,
            },
            timeout=10,
        )
        resp.raise_for_status()
        payload = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {"raw": resp.text}
        now = datetime.now().isoformat(timespec="seconds")
        return SendResult(
            recipient_id=recipient_id,
            phone_number=phone_number,
            message=message,
            status="queued",
            provider="playsms",
            message_id=f"PSMS-{uuid.uuid4().hex[:8].upper()}",
            simulated=False,
            timestamp=now,
            raw_response=payload,
        )


class TwilioSMSGateway:
    """
    Real SMS Gateway using Twilio REST API (Mode B).
    Requires environment variables TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER,
    explicit user approval, and recipient numbers listed in TWILIO_APPROVED_TEST_NUMBERS.
    """

    def __init__(self, api_base_url: str = "https://api.twilio.com") -> None:
        self.api_base_url = api_base_url.rstrip("/")
        self.account_sid = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
        self.auth_token = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
        self.api_key_sid = os.getenv("TWILIO_API_KEY_SID", "").strip()
        self.api_key_secret = os.getenv("TWILIO_API_KEY_SECRET", "").strip()
        self.from_number = os.getenv("TWILIO_FROM_NUMBER", "").strip()
        approved_raw = os.getenv("TWILIO_APPROVED_TEST_NUMBERS", "")
        self.approved_numbers = {n.strip() for n in approved_raw.split(",") if n.strip()}

    def is_configured(self) -> bool:
        has_auth = bool(self.auth_token) or bool(self.api_key_sid and self.api_key_secret)
        return bool(self.account_sid and has_auth and self.from_number)

    def send_sms(
        self,
        campaign_id: str,
        execution_id: str,
        recipient_id: str,
        phone_number: str,
        message: str,
        explicit_approval: bool = False,
    ) -> SendResult:
        if not explicit_approval:
            raise PermissionError("Real SMS blocked: explicit user approval is required before sending real SMS.")
        if not self.is_configured():
            raise RuntimeError("Twilio credentials are not configured in environment variables.")
        if self.approved_numbers and phone_number not in self.approved_numbers:
            raise PermissionError(
                f"Phone number {phone_number} is not in TWILIO_APPROVED_TEST_NUMBERS. Refusing to send."
            )

        url = f"{self.api_base_url}/2010-04-01/Accounts/{self.account_sid}/Messages.json"
        auth_pair = (self.api_key_sid, self.api_key_secret) if (self.api_key_sid and self.api_key_secret) else (self.account_sid, self.auth_token)
        resp = requests.post(
            url,
            data={"From": self.from_number, "To": phone_number, "Body": message},
            auth=auth_pair,
            timeout=15,
        )
        resp.raise_for_status()
        payload = resp.json()
        now = datetime.now().isoformat(timespec="seconds")
        return SendResult(
            recipient_id=recipient_id,
            phone_number=phone_number,
            message=message,
            status=payload.get("status", "queued"),
            provider="twilio",
            message_id=payload.get("sid", f"TW-{uuid.uuid4().hex[:8]}"),
            simulated=False,
            timestamp=now,
            raw_response=payload,
        )
