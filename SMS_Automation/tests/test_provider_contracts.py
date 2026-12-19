"""Phase 8: Shared Provider Contract Tests (MockSMSGateway, playSMS, Twilio) + Optional Live Test."""

from __future__ import annotations

import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from integrations.sms_gateway import MockSMSGateway, PlaySMSGateway, SendResult, TwilioSMSGateway


class _ContractHTTPHandler(BaseHTTPRequestHandler):
    """Mock HTTP server for contract-against-assumptions tests of playSMS and Twilio."""

    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        # Verify official playSMS Webservices parameters: app=ws, u, h, op=pv, to, msg
        if qs.get("app") == ["ws"] and qs.get("op") == ["pv"] and "u" in qs and "h" in qs and "to" in qs and "msg" in qs:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"data":[{"status":"OK","smslog_id":"123"}]}')
        else:
            self.send_response(400)
            self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"sid":"SM_CONTRACT_1","status":"queued"}')

    def log_message(self, format, *args):
        return


@pytest.fixture(scope="module")
def contract_server():
    srv = HTTPServer(("127.0.0.1", 0), _ContractHTTPHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize("gateway_kind", ["mock", "playsms_contract_against_assumptions", "twilio_contract_against_assumptions"])
def test_shared_provider_contract(tmp_path: Path, monkeypatch, contract_server: str, gateway_kind: str):
    """
    Shared contract suite verifying SendResult schema and behavior across providers.
    Note: playSMS & Twilio runs here are contract-against-assumptions using a local mock HTTP server.
    """
    if gateway_kind == "mock":
        gw = MockSMSGateway(log_file=tmp_path / "gw.jsonl")
        res = gw.send_sms("CMP-C", "EXE-C", "REC-1", "+15550101001", "Contract test message")
        assert res.simulated is True
    elif gateway_kind == "playsms_contract_against_assumptions":
        gw = PlaySMSGateway(base_url=f"{contract_server}/index.php", username="admin", token="tok123")
        res = gw.send_sms("CMP-C", "EXE-C", "REC-1", "+15550101001", "Contract test message")
        assert res.provider == "playsms"
        assert res.simulated is False
    else:
        monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC_TEST")
        monkeypatch.setenv("TWILIO_AUTH_TOKEN", "AUTH_TEST")
        monkeypatch.setenv("TWILIO_FROM_NUMBER", "+15550009999")
        monkeypatch.setenv("TWILIO_APPROVED_TEST_NUMBERS", "+15550101001")
        gw = TwilioSMSGateway(api_base_url=contract_server)
        res = gw.send_sms("CMP-C", "EXE-C", "REC-1", "+15550101001", "Contract test message", explicit_approval=True)
        assert res.provider == "twilio"
        assert res.simulated is False

    assert isinstance(res, SendResult)
    assert res.recipient_id == "REC-1"
    assert res.phone_number == "+15550101001"
    assert res.message == "Contract test message"
    assert bool(res.message_id)
    assert bool(res.timestamp)


def test_live_provider_contract():
    """Live provider contract test; skipped unless LIVE_SMS_CONTRACT_TEST=true and Twilio env vars are set."""
    if os.getenv("LIVE_SMS_CONTRACT_TEST", "false").lower() != "true":
        pytest.skip("LIVE_SMS_CONTRACT_TEST not enabled")
    approved = os.getenv("TWILIO_APPROVED_TEST_NUMBERS", "").split(",")[0].strip()
    if not approved:
        pytest.skip("TWILIO_APPROVED_TEST_NUMBERS not set")
    gw = TwilioSMSGateway()
    res = gw.send_sms("CMP-LIVE", "EXE-LIVE", "REC-1", approved, "Live contract test", explicit_approval=True)
    assert res.provider == "twilio"
    assert res.simulated is False
