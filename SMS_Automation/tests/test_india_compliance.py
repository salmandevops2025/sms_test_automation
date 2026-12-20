"""Phase 4: India Readiness Tests (DLT, GSM-7/UCS-2 Encoding, DLR, Twilio Signature, Suppression)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from integrations.campaign_app import app
from integrations.db import (
    add_to_suppression_list,
    get_delivery_statuses_for_execution,
    is_suppressed,
    record_delivery_status,
    remove_from_suppression_list,
)
from integrations.india_compliance import (
    analyze_sms_encoding,
    compute_twilio_signature,
    validate_dlt_message_against_template,
    validate_dlt_metadata,
)
from integrations.storage import create_campaign_input_dataset
from integrations.validator import validate_campaign_folder


def test_dlt_metadata_and_template_validation():
    ok, errs = validate_dlt_metadata("1101234567890123456", "LUMAHL", "1107161234567890123")
    assert ok and not errs

    bad_ok, bad_errs = validate_dlt_metadata("123", "BAD", "abc")
    assert not bad_ok and len(bad_errs) == 3

    dlt_pattern = "Hi {#var#}, your appointment is scheduled for {#var#} at {#var#}."
    valid_msg = "Hi Salman, your appointment is scheduled for January 20 at 10 AM."
    assert validate_dlt_message_against_template(valid_msg, dlt_pattern)[0] is True

    # >30 char variable violates TRAI DLT variable limit
    long_var_msg = "Hi " + ("A" * 35) + ", your appointment is scheduled for January 20 at 10 AM."
    assert validate_dlt_message_against_template(long_var_msg, dlt_pattern)[0] is False


def test_encoding_and_segmentation_gsm7_and_ucs2():
    # Standard ASCII -> GSM-7, 1 segment
    ascii_res = analyze_sms_encoding("Hi Salman, your appointment is scheduled for January 20 at 10 AM.")
    assert ascii_res.encoding == "GSM-7"
    assert ascii_res.segments == 1
    assert ascii_res.is_multipart is False

    # Long GSM-7 -> multipart
    long_gsm7 = "A" * 165
    long_res = analyze_sms_encoding(long_gsm7)
    assert long_res.encoding == "GSM-7"
    assert long_res.segments == 2
    assert long_res.is_multipart is True

    # Emoji -> UCS-2
    emoji_res = analyze_sms_encoding("Hi Salman, appointment confirmed ✅")
    assert emoji_res.encoding == "UCS-2"

    # Telugu, Hindi, Urdu names -> UCS-2
    telugu_res = analyze_sms_encoding("Hi రమేష్, your appointment is scheduled for January 20 at 10 AM.")
    hindi_res = analyze_sms_encoding("Hi रमेश, your appointment is scheduled for January 20 at 10 AM.")
    urdu_res = analyze_sms_encoding("Hi سلمان, your appointment is scheduled for January 20 at 10 AM.")
    assert telugu_res.encoding == "UCS-2"
    assert hindi_res.encoding == "UCS-2"
    assert urdu_res.encoding == "UCS-2"

    # Long Unicode (>70 chars) -> multipart UCS-2
    long_hindi = "नमस्ते " * 15
    assert analyze_sms_encoding(long_hindi).segments >= 2


def test_delivery_status_independent_of_content_match(tmp_path: Path):
    db_path = tmp_path / "dlr.db"
    record_delivery_status("EXE-DLR-1", "CMP-1", "REC-001", "MSG-1", "queued", "twilio", db_path=db_path)
    record_delivery_status("EXE-DLR-1", "CMP-1", "REC-001", "MSG-1", "sent", "twilio", db_path=db_path)
    record_delivery_status("EXE-DLR-1", "CMP-1", "REC-001", "MSG-1", "delivered", "twilio", db_path=db_path)
    dlr_counts = get_delivery_statuses_for_execution("EXE-DLR-1", db_path=db_path)
    assert dlr_counts == {"delivered": 1}

    # Even if DLR says delivered, content mismatch still fails content validation!
    cdir = create_campaign_input_dataset(
        input_root=tmp_path / "input",
        campaign_id="CMP-1",
        campaign_name="DLR Test",
        test_mode="real",
        expected_rows=[
            {
                "campaign_id": "CMP-1",
                "execution_id": "EXE-DLR-1",
                "recipient_id": "REC-001",
                "phone_number": "+919876543210",
                "expected_message": "Hi Salman, your appointment is scheduled for January 20 at 10 AM.",
            }
        ],
        received_rows=[
            {
                "campaign_id": "CMP-1",
                "execution_id": "EXE-DLR-1",
                "recipient_id": "REC-001",
                "phone_number": "+919876543210",
                "received_message": "Hi Salman, your appointment is scheduled for January 21 at 10 AM.",
                "received_timestamp": "2026-12-19T10:00:00",
                "message_id": "MSG-1",
            }
        ],
        execution_id="EXE-DLR-1",
        simulated=False,
    )
    summary = validate_campaign_folder(cdir, delivery_status_summary=dlr_counts)
    assert summary.delivery_status_summary == {"delivered": 1}
    assert summary.overall_status == "FAIL"


def test_twilio_signature_validation_and_stop_suppression(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "webhook.db"
    monkeypatch.setattr("integrations.campaign_app.DEFAULT_DB_PATH", db_path)
    monkeypatch.setattr("integrations.campaign_app.WEBHOOK_LOG", tmp_path / "inbound_webhooks.jsonl")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "secret_test_token_123")
    monkeypatch.setenv("TWILIO_VALIDATE_SIGNATURE", "true")
    client = TestClient(app)

    params = {"From": "+919999888877", "Body": "STOP", "MessageSid": "SM123"}
    url = "http://testserver/api/webhooks/twilio/inbound"

    # Forged / missing signature -> 403
    r_forged = client.post("/api/webhooks/twilio/inbound", data=params)
    assert r_forged.status_code == 403

    r_bad = client.post("/api/webhooks/twilio/inbound", data=params, headers={"X-Twilio-Signature": "bad_sig"})
    assert r_bad.status_code == 403

    # Valid signature -> 200 and phone added to suppression list
    valid_sig = compute_twilio_signature("secret_test_token_123", url, params)
    r_ok = client.post("/api/webhooks/twilio/inbound", data=params, headers={"X-Twilio-Signature": valid_sig})
    assert r_ok.status_code == 200
    assert is_suppressed("+919999888877", db_path=db_path)


def test_suppressed_recipient_not_counted_as_missing_sms(tmp_path: Path):
    cdir = create_campaign_input_dataset(
        input_root=tmp_path / "input",
        campaign_id="CMP-SUP",
        campaign_name="Suppression Test",
        test_mode="simulation",
        expected_rows=[
            {
                "campaign_id": "CMP-SUP",
                "execution_id": "EXE-SUP-1",
                "recipient_id": "REC-001",
                "phone_number": "+919876543210",
                "expected_message": "Hi Salman, your appointment is scheduled for January 20 at 10 AM.",
                "suppressed": "true",
            },
            {
                "campaign_id": "CMP-SUP",
                "execution_id": "EXE-SUP-1",
                "recipient_id": "REC-002",
                "phone_number": "+919876543211",
                "expected_message": "Hi Aisha, your appointment is scheduled for January 20 at 11 AM.",
            },
        ],
        received_rows=[
            {
                "campaign_id": "CMP-SUP",
                "execution_id": "EXE-SUP-1",
                "recipient_id": "REC-002",
                "phone_number": "+919876543211",
                "received_message": "Hi Aisha, your appointment is scheduled for January 20 at 11 AM.",
                "received_timestamp": "2026-12-19T10:00:00",
                "message_id": "SIM-2",
            }
        ],
        execution_id="EXE-SUP-1",
        simulated=True,
        extra_metadata={"suppressed_recipients": ["REC-001"]},
    )
    summary = validate_campaign_folder(cdir)
    assert summary.suppressed_count == 1
    assert summary.missing_messages == 0
    assert summary.overall_status == "PASS"
