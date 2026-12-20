"""Phase 8: Multi-Step Campaigns, State Machine Enforcement, and Two-Way Reply Tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from integrations.appointments import (
    claim_campaign_step,
    get_appointment,
    handle_inbound_reply,
    transition_appointment_state,
    upsert_appointment,
)
from integrations.campaign_app import app
from integrations.db import is_suppressed, remove_from_suppression_list
from integrations.india_compliance import compute_twilio_signature
from integrations.storage import create_campaign_input_dataset
from integrations.validator import validate_campaign_folder


def test_multistep_state_transitions_and_cancelled_terminal(tmp_path: Path):
    db_path = tmp_path / "appt.db"
    upsert_appointment("CMP-MS", "REC-001", "+919876543210", "January 20", "10 AM", "SCHEDULED", db_path=db_path)
    upsert_appointment("CMP-MS", "REC-002", "+919876543211", "January 20", "11 AM", "SCHEDULED", db_path=db_path)

    # Valid transitions: SCHEDULED -> RESCHEDULED -> CONFIRMED -> CANCELLED
    r1 = transition_appointment_state("CMP-MS", "REC-001", "RESCHEDULED", new_date="January 22", new_time="03 PM", db_path=db_path)
    assert r1["appointment_date"] == "January 22" and r1["appointment_time"] == "03 PM"
    transition_appointment_state("CMP-MS", "REC-001", "CONFIRMED", db_path=db_path)
    transition_appointment_state("CMP-MS", "REC-001", "CANCELLED", db_path=db_path)

    # Invalid transition: CANCELLED cannot become CONFIRMED
    with pytest.raises(ValueError, match="CANCELLED cannot become CONFIRMED"):
        transition_appointment_state("CMP-MS", "REC-001", "CONFIRMED", db_path=db_path)


def test_multistep_idempotency_and_rescheduled_later_reminder_and_cancelled_not_missing(tmp_path: Path):
    db_path = tmp_path / "steps.db"
    # Step 1 (24h_before) claimed once; restart cannot re-claim same step
    assert claim_campaign_step("CMP-MS", "24h_before", "EXE-24H", db_path=db_path) is True
    assert claim_campaign_step("CMP-MS", "24h_before", "EXE-24H-DUP", db_path=db_path) is False

    upsert_appointment("CMP-MS", "REC-001", "+919876543210", "January 20", "10 AM", "SCHEDULED", db_path=db_path)
    upsert_appointment("CMP-MS", "REC-002", "+919876543211", "January 20", "11 AM", "SCHEDULED", db_path=db_path)

    # REC-001 reschedules, REC-002 cancels before 2h_before step
    transition_appointment_state("CMP-MS", "REC-001", "RESCHEDULED", new_date="January 25", new_time="04 PM", db_path=db_path)
    transition_appointment_state("CMP-MS", "REC-002", "CANCELLED", db_path=db_path)

    assert claim_campaign_step("CMP-MS", "2h_before", "EXE-2H", db_path=db_path) is True
    a1 = get_appointment("CMP-MS", "REC-001", db_path=db_path)
    a2 = get_appointment("CMP-MS", "REC-002", db_path=db_path)

    msg1 = f"Hi Salman, your appointment is scheduled for {a1['appointment_date']} at {a1['appointment_time']}."
    assert "January 25 at 04 PM" in msg1

    cdir = create_campaign_input_dataset(
        input_root=tmp_path / "input",
        campaign_id="CMP-MS",
        campaign_name="Multi-Step 2h Reminder",
        test_mode="simulation",
        expected_rows=[
            {"campaign_id": "CMP-MS", "execution_id": "EXE-2H", "recipient_id": "REC-001", "phone_number": a1["phone_number"], "expected_message": msg1},
            {"campaign_id": "CMP-MS", "execution_id": "EXE-2H", "recipient_id": "REC-002", "phone_number": a2["phone_number"], "expected_message": "CANCELLED", "cancelled": "true"},
        ],
        received_rows=[
            {"campaign_id": "CMP-MS", "execution_id": "EXE-2H", "recipient_id": "REC-001", "phone_number": a1["phone_number"], "received_message": msg1, "received_timestamp": "2026-12-19T12:00:00", "message_id": "SIM-1"},
        ],
        execution_id="EXE-2H",
        simulated=True,
    )
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "PASS"
    assert summary.missing_messages == 0
    assert summary.suppressed_count == 1


def test_two_way_replies_normalization_dedupe_stop_priority_and_webhook(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "replies.db"
    upsert_appointment("CMP-2W", "REC-001", "+919876543210", "January 20", "10 AM", "SCHEDULED", db_path=db_path)

    # Normalized input: "  c!  " -> CONFIRM, auto-reply logged only
    res_c = handle_inbound_reply("+919876543210", "  c!  ", "SM-101", campaign_id="CMP-2W", db_path=db_path)
    assert res_c["action"] == "CONFIRM"
    assert "LOG_ONLY:" in res_c["auto_reply_logged"]
    assert get_appointment("CMP-2W", "REC-001", db_path=db_path)["status"] == "CONFIRMED"

    # Duplicate MessageSid is ignored
    res_dup = handle_inbound_reply("+919876543210", "R", "SM-101", campaign_id="CMP-2W", db_path=db_path)
    assert res_dup["status"] == "duplicate_ignored"
    assert get_appointment("CMP-2W", "REC-001", db_path=db_path)["status"] == "CONFIRMED"

    # Unknown reply logged as UNRECOGNIZED
    res_unk = handle_inbound_reply("+919876543210", "what time??", "SM-102", campaign_id="CMP-2W", db_path=db_path)
    assert res_unk["action"] == "UNRECOGNIZED"

    # STOP takes priority via real webhook endpoint with X-Twilio-Signature
    monkeypatch.setattr("integrations.campaign_app.DEFAULT_DB_PATH", db_path)
    monkeypatch.setattr("integrations.campaign_app.WEBHOOK_LOG", tmp_path / "inbound_webhooks.jsonl")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "contract_secret")
    monkeypatch.setenv("TWILIO_VALIDATE_SIGNATURE", "true")
    client = TestClient(app)
    params = {"From": "+919876543299", "Body": "  stop please! ", "MessageSid": "SM-STOP-1"}
    sig = compute_twilio_signature("contract_secret", "http://testserver/api/webhooks/twilio/inbound", params)
    r = client.post("/api/webhooks/twilio/inbound", data=params, headers={"X-Twilio-Signature": sig})
    assert r.status_code == 200
    assert r.json()["reply_outcome"]["action"] == "STOP"
    assert is_suppressed("+919876543299", db_path=db_path)
