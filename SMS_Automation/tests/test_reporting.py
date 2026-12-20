"""Phase 6: Reporting, Phone Masking, Diff Highlighting, JUnit XML, Trend Dashboard, and Structured Logging Tests."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from integrations.db import record_validation_result
from integrations.logging_utils import get_structured_logger, log_with_context
from integrations.reporting import (
    generate_trend_dashboard,
    highlight_char_diff,
    mask_phone_number,
    send_failure_alert,
)
from integrations.run_validation import run_validation_for_campaign
from integrations.storage import create_campaign_input_dataset
from integrations.validator import validate_campaign_folder


def test_phone_number_masking():
    assert mask_phone_number("+919876541234") == "+91XXXXXX1234"
    assert mask_phone_number("+15550101001") == "+1XXXXXX1001"
    assert mask_phone_number("9876541234") == "XXXXXX1234"


def test_char_level_diff_highlighting():
    plain, html_diff = highlight_char_diff(
        "Hi Salman, your appointment is scheduled for January 20 at 10 AM.",
        "Hi Salman, your appointment is scheduled for January 21 at 10 AM.",
    )
    assert "[-0-][+1+]" in plain
    assert "<del" in html_diff and "<ins" in html_diff


def test_validator_masks_phone_numbers_and_includes_diff(tmp_path: Path):
    cdir = create_campaign_input_dataset(
        input_root=tmp_path / "input",
        campaign_id="CMP-RPT",
        campaign_name="Reporting Test",
        test_mode="simulation",
        expected_rows=[
            {
                "campaign_id": "CMP-RPT",
                "execution_id": "EXE-RPT-1",
                "recipient_id": "REC-001",
                "phone_number": "+919876541234",
                "expected_message": "Hi Salman, your appointment is scheduled for January 20 at 10 AM.",
            }
        ],
        received_rows=[
            {
                "campaign_id": "CMP-RPT",
                "execution_id": "EXE-RPT-1",
                "recipient_id": "REC-001",
                "phone_number": "+919876541234",
                "received_message": "Hi Salman, your appointment is scheduled for January 21 at 10 AM.",
                "received_timestamp": "2026-12-19T10:00:00",
                "message_id": "SIM-1",
            }
        ],
        execution_id="EXE-RPT-1",
        simulated=True,
    )
    summary = validate_campaign_folder(cdir)
    assert summary.failures[0]["phone_number"] == "+91XXXXXX1234"
    assert "+919876541234" not in json.dumps(summary.to_dict())
    assert "[-0-][+1+]" in summary.failures[0]["diff_text"]


def test_trend_dashboard_and_junit_xml_generation(tmp_path: Path):
    db_path = tmp_path / "trend.db"
    record_validation_result(
        {
            "campaign_id": "CMP-1001",
            "execution_id": "EXE-1",
            "overall_status": "PASS",
            "total_expected_messages": 6,
            "total_received_messages": 6,
            "matched_messages": 6,
            "missing_messages": 0,
            "duplicate_messages": 0,
            "incorrect_recipients": 0,
            "content_mismatches": 0,
        },
        dataset_folder="campaign_1",
        db_path=db_path,
    )
    dash = generate_trend_dashboard(tmp_path / "trend_dashboard.html", db_path=db_path)
    content = dash.read_text(encoding="utf-8")
    assert "SMS Campaign Validation Trend Dashboard" in content
    assert "100.0%" in content

    # Verify JUnit XML output from run_validation_for_campaign
    cdir = create_campaign_input_dataset(
        input_root=tmp_path / "input",
        campaign_id="CMP-JUNIT",
        campaign_name="JUnit Test",
        test_mode="simulation",
        expected_rows=[
            {
                "campaign_id": "CMP-JUNIT",
                "execution_id": "EXE-JUNIT-1",
                "recipient_id": "REC-001",
                "phone_number": "+919876541234",
                "expected_message": "Hi Salman, your appointment is scheduled for January 20 at 10 AM.",
            }
        ],
        received_rows=[
            {
                "campaign_id": "CMP-JUNIT",
                "execution_id": "EXE-JUNIT-1",
                "recipient_id": "REC-001",
                "phone_number": "+919876541234",
                "received_message": "Hi Salman, your appointment is scheduled for January 20 at 10 AM.",
                "received_timestamp": "2026-12-19T10:00:00",
                "message_id": "SIM-1",
            }
        ],
        execution_id="EXE-JUNIT-1",
        simulated=True,
    )
    rc = run_validation_for_campaign(cdir, mark_processed=False, db_path=db_path)
    assert rc == 0
    junit_file = Path(__file__).resolve().parent.parent / "reports" / cdir.name / "junit_report.xml"
    assert junit_file.exists()


def test_structured_json_logging_and_disabled_alert(tmp_path: Path, monkeypatch):
    log_file = tmp_path / "structured.jsonl"
    logger = get_structured_logger("test_struct_logger", log_file=log_file)
    log_with_context(logger, logging.INFO, "Campaign started", campaign_id="CMP-99", execution_id="EXE-99")
    line = json.loads(log_file.read_text(encoding="utf-8").strip())
    assert line["campaign_id"] == "CMP-99"
    assert line["execution_id"] == "EXE-99"
    assert line["message"] == "Campaign started"

    monkeypatch.delenv("ALERTS_ENABLED", raising=False)
    ok, msg = send_failure_alert({"campaign_id": "CMP-99", "execution_id": "EXE-99", "fail_count": 1})
    assert ok is False and "disabled" in msg.lower()


def test_api_key_never_logged_and_phone_masked_in_reports(tmp_path: Path, monkeypatch):
    from integrations.sms_gateway import MockSMSGateway

    fake_key = "F2S_SECRET_KEY_DO_NOT_LOG_98765"
    monkeypatch.setenv("FAST2SMS_API_KEY", fake_key)
    gw_log = tmp_path / "gw.jsonl"
    gw = MockSMSGateway(log_file=gw_log)
    gw.send_sms("CMP-SEC", "EXE-SEC", "REC-001", "+919876543210", "Hi Salman, your appointment is scheduled for January 20 at 10 AM.")

    log_txt = gw_log.read_text(encoding="utf-8")
    assert fake_key not in log_txt
    assert "+919876543210" not in log_txt
    assert "+91XXXXXX3210" in log_txt
