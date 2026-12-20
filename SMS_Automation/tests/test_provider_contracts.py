"""Phase 8: Shared Provider Contract Tests (MockSMSGateway, playSMS, Twilio) + Optional Live Test."""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from integrations.sms_gateway import BaseSMSGateway, Fast2SMSGateway, MockSMSGateway, PlaySMSGateway, SendResult, TwilioSMSGateway
from integrations.storage import create_campaign_input_dataset
from integrations.text_matching import NormalizationConfig
from integrations.validator import validate_campaign_folder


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
        body = self.rfile.read(length).decode("utf-8")
        if self.path.startswith("/dev/bulkV2"):
            auth_hdr = self.headers.get("Authorization", "")
            payload = json.loads(body or "{}")
            if auth_hdr and payload.get("route") == "q" and "message" in payload and "numbers" in payload:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"return":true,"request_id":"F2S_CONTRACT_1","message":["SMS sent successfully."]}')
            else:
                self.send_response(400)
                self.end_headers()
            return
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


@pytest.mark.parametrize(
    "gateway_kind",
    [
        "mock",
        "playsms_contract_against_assumptions",
        "twilio_contract_against_assumptions",
        "fast2sms_contract_against_assumptions",
    ],
)
def test_shared_provider_contract(tmp_path: Path, monkeypatch, contract_server: str, gateway_kind: str):
    """
    Shared contract suite verifying BaseSMSGateway & SendResult schema across providers.
    Note: playSMS, Twilio & Fast2SMS runs here are contract-against-assumptions using a local mock HTTP server.
    """
    target_phone = "+919876543210"
    if gateway_kind == "mock":
        gw: BaseSMSGateway = MockSMSGateway(log_file=tmp_path / "gw.jsonl")
        res = gw.send_sms("CMP-C", "EXE-C", "REC-1", target_phone, "Contract test message")
        assert res.simulated is True
    elif gateway_kind == "playsms_contract_against_assumptions":
        gw = PlaySMSGateway(base_url=f"{contract_server}/index.php", username="admin", token="tok123")
        res = gw.send_sms("CMP-C", "EXE-C", "REC-1", target_phone, "Contract test message")
        assert res.provider == "playsms"
        assert res.simulated is False
    elif gateway_kind == "fast2sms_contract_against_assumptions":
        monkeypatch.setenv("FAST2SMS_ENABLED", "true")
        monkeypatch.setenv("FAST2SMS_API_KEY", "F2S_TEST_KEY")
        monkeypatch.setenv("FAST2SMS_APPROVED_TEST_NUMBERS", target_phone)
        gw = Fast2SMSGateway(api_base_url=contract_server)
        res = gw.send_sms("CMP-C", "EXE-C", "REC-1", target_phone, "Contract test message", explicit_approval=True)
        assert res.provider == "fast2sms"
        assert res.simulated is False
    else:
        monkeypatch.setenv("TWILIO_LIVE_ENABLED", "true")
        monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC_TEST")
        monkeypatch.setenv("TWILIO_AUTH_TOKEN", "AUTH_TEST")
        monkeypatch.setenv("TWILIO_FROM_NUMBER", "+15550009999")
        monkeypatch.setenv("TWILIO_APPROVED_TEST_NUMBERS", target_phone)
        gw = TwilioSMSGateway(api_base_url=contract_server)
        res = gw.send_sms("CMP-C", "EXE-C", "REC-1", target_phone, "Contract test message", explicit_approval=True)
        assert res.provider == "twilio"
        assert res.simulated is False

    assert isinstance(gw, BaseSMSGateway)
    assert isinstance(res, SendResult)
    assert res.recipient_id == "REC-1"
    assert res.phone_number == target_phone
    assert res.message == "Contract test message"
    assert bool(res.message_id)
    assert bool(res.timestamp)


def test_fast2sms_disabled_by_default_and_allowlist_guards(monkeypatch, contract_server: str):
    monkeypatch.delenv("FAST2SMS_ENABLED", raising=False)
    gw_off = Fast2SMSGateway(api_base_url=contract_server)
    with pytest.raises(PermissionError, match="disabled by default"):
        gw_off.send_sms("CMP-1", "EXE-1", "REC-1", "+919876543210", "Test", explicit_approval=True)

    monkeypatch.setenv("FAST2SMS_ENABLED", "true")
    monkeypatch.setenv("FAST2SMS_API_KEY", "F2S_KEY")
    monkeypatch.setenv("FAST2SMS_APPROVED_TEST_NUMBERS", "+919876543210")
    gw_on = Fast2SMSGateway(api_base_url=contract_server)
    with pytest.raises(PermissionError, match="explicit user approval"):
        gw_on.send_sms("CMP-1", "EXE-1", "REC-1", "+919876543210", "Test", explicit_approval=False)
    with pytest.raises(PermissionError, match="FAST2SMS_APPROVED_TEST_NUMBERS"):
        gw_on.send_sms("CMP-1", "EXE-1", "REC-1", "+919999999999", "Test", explicit_approval=True)


def test_twilio_disabled_by_default_requires_live_enabled_and_approval(monkeypatch, contract_server: str):
    monkeypatch.delenv("TWILIO_LIVE_ENABLED", raising=False)
    gw_tw_off = TwilioSMSGateway(api_base_url=contract_server)
    with pytest.raises(PermissionError, match="disabled by default"):
        gw_tw_off.send_sms("CMP-1", "EXE-1", "REC-1", "+919876543210", "Test", explicit_approval=True)

    monkeypatch.setenv("TWILIO_LIVE_ENABLED", "true")
    gw_tw_on = TwilioSMSGateway(api_base_url=contract_server)
    with pytest.raises(PermissionError, match="explicit user approval"):
        gw_tw_on.send_sms("CMP-1", "EXE-1", "REC-1", "+919876543210", "Test", explicit_approval=False)


def test_live_fast2sms_contract():
    """Live Fast2SMS contract test; skipped unless LIVE_FAST2SMS_CONTRACT_TEST=true and env vars are set."""
    if os.getenv("LIVE_FAST2SMS_CONTRACT_TEST", "false").lower() != "true":
        pytest.skip("LIVE_FAST2SMS_CONTRACT_TEST not enabled")
    if os.getenv("FAST2SMS_ENABLED", "false").lower() != "true" or not os.getenv("FAST2SMS_API_KEY", "").strip():
        pytest.skip("FAST2SMS_ENABLED or FAST2SMS_API_KEY not set")
    approved = os.getenv("FAST2SMS_APPROVED_TEST_NUMBERS", "").split(",")[0].strip()
    if not approved:
        pytest.skip("FAST2SMS_APPROVED_TEST_NUMBERS not set")
    gw = Fast2SMSGateway()
    res = gw.send_sms("CMP-LIVE-F2S", "EXE-LIVE-F2S", "REC-1", approved, "Live Fast2SMS contract test", explicit_approval=True)
    assert res.provider == "fast2sms"
    assert res.simulated is False


def test_fast2sms_prefix_detection_and_normalization_rule(tmp_path: Path):
    """Detect any prefix added on Quick SMS route by default, and allow stripping via NormalizationConfig."""
    expected_msg = "Hi Salman, your appointment is scheduled for January 20 at 10 AM."
    prefixed_msg = "[FSTSMS] " + expected_msg
    cdir = create_campaign_input_dataset(
        input_root=tmp_path / "input",
        campaign_id="CMP-F2S-PFX",
        campaign_name="Fast2SMS Prefix Check",
        test_mode="simulation",
        expected_rows=[
            {
                "campaign_id": "CMP-F2S-PFX",
                "execution_id": "EXE-F2S-1",
                "recipient_id": "REC-001",
                "phone_number": "+919876543210",
                "expected_message": expected_msg,
            }
        ],
        received_rows=[
            {
                "campaign_id": "CMP-F2S-PFX",
                "execution_id": "EXE-F2S-1",
                "recipient_id": "REC-001",
                "phone_number": "+919876543210",
                "received_message": prefixed_msg,
                "received_timestamp": "2026-12-20T16:00:00",
                "message_id": "F2S-1",
            }
        ],
        execution_id="EXE-F2S-1",
        simulated=True,
    )
    strict = validate_campaign_folder(cdir)
    assert strict.overall_status == "FAIL"
    assert strict.content_mismatches == 1

    norm = NormalizationConfig(strip_prefixes=("[FSTSMS] ",))
    normalized = validate_campaign_folder(cdir, normalization_config=norm)
    assert normalized.overall_status == "PASS"


def test_live_provider_contract():
    """Live provider contract test; skipped unless LIVE_SMS_CONTRACT_TEST=true and Twilio env vars are set."""
    if os.getenv("LIVE_SMS_CONTRACT_TEST", "false").lower() != "true":
        pytest.skip("LIVE_SMS_CONTRACT_TEST not enabled")
    if os.getenv("TWILIO_LIVE_ENABLED", "false").lower() != "true":
        pytest.skip("TWILIO_LIVE_ENABLED not enabled")
    approved = os.getenv("TWILIO_APPROVED_TEST_NUMBERS", "").split(",")[0].strip()
    if not approved:
        pytest.skip("TWILIO_APPROVED_TEST_NUMBERS not set")
    gw = TwilioSMSGateway()
    res = gw.send_sms("CMP-LIVE", "EXE-LIVE", "REC-1", approved, "Live contract test", explicit_approval=True)
    assert res.provider == "twilio"
    assert res.simulated is False
