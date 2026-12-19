"""Deterministic Unit & Negative Test Suite (TC001 - TC020) for SMS Campaign Validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from integrations.storage import EXPECTED_CSV_COLUMNS, RECEIVED_CSV_COLUMNS, atomic_write_csv, atomic_write_json
from integrations.validator import validate_campaign_folder


def _build_dataset(
    tmp_path: Path,
    expected_rows: list[dict[str, str]],
    received_rows: list[dict[str, str]],
    campaign_id: str = "CMP-1001",
    execution_id: str = "EXE-TEST-001",
    write_received: bool = True,
) -> Path:
    cdir = tmp_path / "campaign_test"
    cdir.mkdir(parents=True, exist_ok=True)
    atomic_write_csv(cdir / "expected_sms.csv", EXPECTED_CSV_COLUMNS, expected_rows)
    if write_received:
        atomic_write_csv(cdir / "received_sms.csv", RECEIVED_CSV_COLUMNS, received_rows)
    atomic_write_json(
        cdir / "metadata.json",
        {
            "campaign_id": campaign_id,
            "execution_id": execution_id,
            "campaign_name": "Appointment Reminder",
            "execution_timestamp": "2026-12-19T09:00:00",
            "test_mode": "simulation",
            "expected_recipient_count": len(expected_rows),
        },
    )
    return cdir


def _row_exp(rid="REC-001", phone="+15550101001", msg="Hi Salman, your appointment is scheduled for January 20 at 10 AM.", cid="CMP-1001", eid="EXE-TEST-001"):
    return {"campaign_id": cid, "execution_id": eid, "recipient_id": rid, "phone_number": phone, "expected_message": msg}


def _row_rec(rid="REC-001", phone="+15550101001", msg="Hi Salman, your appointment is scheduled for January 20 at 10 AM.", cid="CMP-1001", eid="EXE-TEST-001", mid="SIM-1"):
    return {
        "campaign_id": cid,
        "execution_id": eid,
        "recipient_id": rid,
        "phone_number": phone,
        "received_message": msg,
        "received_timestamp": "2026-12-19T09:00:01",
        "message_id": mid,
    }


def test_tc001_correct_sms_content(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp()], [_row_rec()])
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "PASS"
    assert summary.matched_messages == 1


def test_tc002_correct_recipient(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp(rid="REC-002")], [_row_rec(rid="REC-002")])
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "PASS"
    assert summary.incorrect_recipients == 0


def test_tc003_correct_phone_number(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp(phone="+15550101999")], [_row_rec(phone="+15550101999")])
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "PASS"


def test_tc004_correct_appointment_date(tmp_path: Path):
    msg = "Hi Salman, your appointment is scheduled for January 20 at 10 AM."
    cdir = _build_dataset(tmp_path, [_row_exp(msg=msg)], [_row_rec(msg=msg)])
    summary = validate_campaign_folder(cdir)
    assert "January 20" in msg
    assert summary.overall_status == "PASS"


def test_tc005_correct_appointment_time(tmp_path: Path):
    msg = "Hi Salman, your appointment is scheduled for January 20 at 10 AM."
    cdir = _build_dataset(tmp_path, [_row_exp(msg=msg)], [_row_rec(msg=msg)])
    summary = validate_campaign_folder(cdir)
    assert "10 AM" in msg
    assert summary.overall_status == "PASS"


def test_tc006_missing_sms(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp()], [])
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "FAIL"
    assert summary.missing_messages == 1


def test_tc007_duplicate_sms(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp()], [_row_rec(mid="SIM-1"), _row_rec(mid="SIM-2")])
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "FAIL"
    assert summary.duplicate_messages == 1


def test_tc008_incorrect_sms_content(tmp_path: Path):
    cdir = _build_dataset(
        tmp_path,
        [_row_exp(msg="Hi Salman, your appointment is scheduled for January 20 at 10 AM.")],
        [_row_rec(msg="Hi Salman, your appointment is scheduled for January 21 at 10 AM.")],
    )
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "FAIL"
    assert summary.content_mismatches == 1
    assert "Appointment date mismatch" in summary.failures[0]["reason"]


def test_tc009_unexpected_sms(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp()], [_row_rec(), _row_rec(rid="REC-999", phone="+15559999999")])
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "FAIL"
    assert summary.incorrect_recipients == 1


def test_tc010_invalid_recipient(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp(rid="")], [_row_rec(rid="")])
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "FAIL"
    assert summary.incorrect_recipients >= 1


def test_tc011_missing_campaign_id(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp(cid="")], [_row_rec(cid="")])
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "FAIL"
    assert any("Missing campaign_id" in f["reason"] for f in summary.failures)


def test_tc012_incorrect_campaign_id(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp(cid="CMP-9999")], [_row_rec(cid="CMP-9999")])
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "FAIL"
    assert any("Incorrect campaign_id" in f["reason"] for f in summary.failures)


def test_tc013_empty_message(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp()], [_row_rec(msg="")])
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "FAIL"
    assert "Empty received message" in summary.failures[0]["reason"]


def test_tc014_invalid_csv_structure(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp()], [_row_rec()])
    (cdir / "received_sms.csv").write_text("bad_col1,bad_col2\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Missing columns"):
        validate_campaign_folder(cdir)


def test_tc015_multiple_recipients(tmp_path: Path):
    exp = [_row_exp(rid=f"REC-00{i}", phone=f"+1555010100{i}") for i in range(1, 6)]
    rec = [_row_rec(rid=f"REC-00{i}", phone=f"+1555010100{i}", mid=f"SIM-{i}") for i in range(1, 6)]
    cdir = _build_dataset(tmp_path, exp, rec)
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "PASS"
    assert summary.matched_messages == 5


def test_tc016_missing_received_sms_file(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp()], [], write_received=False)
    with pytest.raises(ValueError, match="Missing file: received_sms.csv"):
        validate_campaign_folder(cdir)


def test_tc017_duplicate_recipient_ids(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp(rid="REC-001"), _row_exp(rid="REC-001")], [_row_rec(rid="REC-001")])
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "FAIL"
    assert any("Duplicate recipient_id" in f["reason"] for f in summary.failures)


def test_tc018_incorrect_personalization(tmp_path: Path):
    cdir = _build_dataset(
        tmp_path,
        [_row_exp(msg="Hi Salman, your appointment is scheduled for January 20 at 10 AM.")],
        [_row_rec(msg="Hi Rohan, your appointment is scheduled for January 20 at 10 AM.")],
    )
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "FAIL"
    assert "Personalization" in summary.failures[0]["reason"]


def test_tc019_execution_id_mismatch(tmp_path: Path):
    cdir = _build_dataset(tmp_path, [_row_exp(eid="EXE-WRONG")], [_row_rec(eid="EXE-WRONG")])
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "FAIL"
    assert any("Execution ID mismatch" in f["reason"] for f in summary.failures)


def test_tc020_successful_campaign_validation(tmp_path: Path):
    exp = [_row_exp(rid=f"REC-00{i}", phone=f"+1555010100{i}") for i in range(1, 7)]
    rec = [_row_rec(rid=f"REC-00{i}", phone=f"+1555010100{i}", mid=f"SIM-{i}") for i in range(1, 7)]
    cdir = _build_dataset(tmp_path, exp, rec)
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "PASS"
    assert summary.pass_count == 6
    assert summary.fail_count == 0
