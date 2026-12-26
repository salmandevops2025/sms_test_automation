"""Contract-against-assumptions and matching tests for VirtualNumberReceiver."""

from __future__ import annotations

import base64
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from integrations.sms_receiver import (
    MailosaurVirtualNumberProvider,
    TwilioInboundLogProvider,
    VirtualNumberReceiver,
)
from integrations.storage import EXPECTED_CSV_COLUMNS, atomic_write_csv, atomic_write_json


class _MockVirtualAPIHandler(BaseHTTPRequestHandler):
    mailosaur_items: list[dict[str, Any]] = []
    twilio_messages: list[dict[str, Any]] = []
    last_auth_header: str = ""
    last_path: str = ""

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        _MockVirtualAPIHandler.last_auth_header = self.headers.get("Authorization", "")
        _MockVirtualAPIHandler.last_path = self.path
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        if self.path.startswith("/api/messages/search"):
            body = json.dumps({"items": self.mailosaur_items}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_GET(self) -> None:
        _MockVirtualAPIHandler.last_auth_header = self.headers.get("Authorization", "")
        _MockVirtualAPIHandler.last_path = self.path
        if self.path.startswith("/2010-04-01/Accounts/"):
            body = json.dumps({"messages": self.twilio_messages}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture
def mock_virtual_server():
    _MockVirtualAPIHandler.mailosaur_items = []
    _MockVirtualAPIHandler.twilio_messages = []
    _MockVirtualAPIHandler.last_auth_header = ""
    _MockVirtualAPIHandler.last_path = ""
    server = HTTPServer(("127.0.0.1", 0), _MockVirtualAPIHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def _write_expected_campaign(campaign_dir: Path, matching_rule: str, rows: list[dict[str, Any]]) -> None:
    atomic_write_json(
        campaign_dir / "metadata.json",
        {
            "campaign_id": "CMP-VNR-1",
            "execution_id": "EXE-VNR-001",
            "campaign_name": "Virtual Receiver Test",
            "execution_timestamp": "2026-12-20T18:50:00",
            "test_mode": "virtual_number",
            "expected_recipient_count": len(rows),
            "matching_rule": matching_rule,
        },
    )
    atomic_write_csv(campaign_dir / "expected_sms.csv", EXPECTED_CSV_COLUMNS, rows)


def test_mailosaur_mock_contract_against_assumptions_by_phone(mock_virtual_server: str, tmp_path: Path) -> None:
    """Contract against assumptions: Mailosaur POST /api/messages/search + by_phone matching."""
    _MockVirtualAPIHandler.mailosaur_items = [
        {
            "id": "MSG-MS-001",
            "from": [{"phone": "+15550009999"}],
            "to": [{"phone": "+15550101001"}],
            "received": "2026-12-20T18:50:05Z",
            "text": {"body": "Hi Salman, your appointment is scheduled for January 20 at 10 AM."},
        }
    ]
    cdir = tmp_path / "campaign_vnr_phone"
    _write_expected_campaign(
        cdir,
        "by_phone",
        [
            {
                "campaign_id": "CMP-VNR-1",
                "execution_id": "EXE-VNR-001",
                "recipient_id": "REC-001",
                "phone_number": "+15550101001",
                "expected_message": "Hi Salman, your appointment is scheduled for January 20 at 10 AM.",
            }
        ],
    )

    provider = MailosaurVirtualNumberProvider(
        api_key="fake-mailosaur-key",
        server_id="srv123",
        base_url=mock_virtual_server,
    )
    receiver = VirtualNumberReceiver(provider=provider)
    out_csv = receiver.write_received_csv(cdir)

    expected_auth = "Basic " + base64.b64encode(b"api:fake-mailosaur-key").decode("ascii")
    assert _MockVirtualAPIHandler.last_auth_header == expected_auth
    assert "/api/messages/search?server=srv123" in _MockVirtualAPIHandler.last_path
    assert out_csv.exists()
    content = out_csv.read_text(encoding="utf-8")
    assert "MSG-MS-001" in content
    assert "REC-001" in content
    assert receiver.last_ambiguous_matches == []


def test_twilio_inbound_log_contract_against_assumptions_by_unique_name_and_token(
    mock_virtual_server: str, tmp_path: Path
) -> None:
    """Contract against assumptions: Twilio GET Messages.json + by_unique_name and by_test_token."""
    _MockVirtualAPIHandler.twilio_messages = [
        {
            "sid": "SM-OUT-IGNORE",
            "direction": "outbound-api",
            "to": "+15550101001",
            "from": "+17372508034",
            "body": "Outbound should be ignored",
        },
        {
            "sid": "SM-IN-001",
            "direction": "inbound",
            "to": "+17372508034",
            "from": "+15550101001",
            "body": "Hi Asha, your appointment is scheduled for January 20 at 10 AM. [TOK-99]",
            "date_sent": "2026-12-20T18:50:10Z",
        },
    ]

    for rule in ("by_unique_name", "by_test_token"):
        cdir = tmp_path / f"campaign_{rule}"
        _write_expected_campaign(
            cdir,
            rule,
            [
                {
                    "campaign_id": "CMP-VNR-1",
                    "execution_id": "EXE-VNR-001",
                    "recipient_id": "REC-001",
                    "phone_number": "+17372508034",
                    "expected_message": "Hi Asha, your appointment is scheduled for January 20 at 10 AM. [TOK-99]",
                    "test_token": "TOK-99",
                }
            ],
        )
        provider = TwilioInboundLogProvider(
            account_sid="AC_FAKE",
            auth_token="AUTH_FAKE",
            virtual_number="+17372508034",
            base_url=mock_virtual_server,
        )
        receiver = VirtualNumberReceiver(provider=provider)
        out_csv = receiver.write_received_csv(cdir)
        text = out_csv.read_text(encoding="utf-8")
        assert "SM-IN-001" in text
        assert "SM-OUT-IGNORE" not in text


def test_virtual_receiver_flags_ambiguous_matches_instead_of_guessing(
    mock_virtual_server: str, tmp_path: Path
) -> None:
    _MockVirtualAPIHandler.mailosaur_items = [
        {
            "id": "MSG-1",
            "to": [{"phone": "+15550101001"}],
            "received": "2026-12-20T18:50:01Z",
            "text": {"body": "Hi Salman, first"},
        },
        {
            "id": "MSG-2",
            "to": [{"phone": "+15550101001"}],
            "received": "2026-12-20T18:50:02Z",
            "text": {"body": "Hi Salman, second"},
        },
    ]
    cdir = tmp_path / "campaign_ambiguous"
    _write_expected_campaign(
        cdir,
        "by_phone",
        [
            {
                "campaign_id": "CMP-VNR-1",
                "execution_id": "EXE-VNR-001",
                "recipient_id": "REC-001",
                "phone_number": "+15550101001",
                "expected_message": "Hi Salman, first",
            }
        ],
    )
    provider = MailosaurVirtualNumberProvider(
        api_key="fake-mailosaur-key",
        server_id="srv123",
        base_url=mock_virtual_server,
    )
    receiver = VirtualNumberReceiver(provider=provider)
    out_csv = receiver.write_received_csv(cdir)

    assert len(receiver.last_ambiguous_matches) == 1
    amb = receiver.last_ambiguous_matches[0]
    assert amb["recipient_id"] == "REC-001"
    assert amb["candidate_count"] == 2
    assert amb["phone_number"] == "+1XXXXXX1001"
    # Did not guess a single message into received_sms.csv
    lines = [ln for ln in out_csv.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1  # header only


@pytest.mark.skipif(
    os.getenv("LIVE_MAILOSAUR_TEST", "false").lower() != "true"
    or not os.getenv("MAILOSAUR_API_KEY")
    or not os.getenv("MAILOSAUR_SERVER_ID"),
    reason="LIVE_MAILOSAUR_TEST not enabled or Mailosaur credentials not set",
)
def test_live_mailosaur_virtual_number_receiver() -> None:
    """Live Mailosaur read-only fetch (skipped unless LIVE_MAILOSAUR_TEST=true)."""
    provider = MailosaurVirtualNumberProvider()
    messages = provider.fetch_messages()
    assert isinstance(messages, list)
