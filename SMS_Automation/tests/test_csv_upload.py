"""Tests for campaign CSV upload parsing and validation."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from integrations.campaign_app import _parse_recipients_csv, app

TEMPLATE = "Hi {name}, your appointment is scheduled for {appointment_date} at {appointment_time}."


def test_parse_csv_strips_bom_whitespace_and_blank_rows() -> None:
    raw = (
        "\ufeff recipient_id , name , phone_number , appointment_date , appointment_time \r\n"
        " REC-001 , Shaik , 9849436033 , Jan-22 , 4:00 PM \r\n"
        ",,,,\r\n"
        "   ,   ,   ,   ,   \r\n"
    ).encode("utf-8")

    rows = _parse_recipients_csv(raw, TEMPLATE)
    assert rows == [
        {
            "recipient_id": "REC-001",
            "name": "Shaik",
            "phone_number": "9849436033",
            "appointment_date": "Jan-22",
            "appointment_time": "4:00 PM",
        }
    ]


def test_parse_csv_rejects_missing_template_column() -> None:
    raw = (
        "recipient_id,name,phone_number,appointment_date\n"
        "REC-001,Shaik,9849436033,Jan-22\n"
    ).encode("utf-8")

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        _parse_recipients_csv(raw, TEMPLATE)
    assert exc.value.status_code == 400
    assert "appointment_time" in exc.value.detail


def test_parse_csv_rejects_partial_row_missing_recipient_id() -> None:
    raw = (
        "recipient_id,name,phone_number,appointment_date,appointment_time\n"
        ",Shaik,9849436033,Jan-22,4:00 PM\n"
    ).encode("utf-8")

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        _parse_recipients_csv(raw, TEMPLATE)
    assert exc.value.status_code == 400
    assert "recipient_id" in exc.value.detail


def test_parse_csv_rejects_empty_rows_only() -> None:
    raw = (
        "recipient_id,name,phone_number,appointment_date,appointment_time\n"
        ",,,,\n"
    ).encode("utf-8")

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        _parse_recipients_csv(raw, TEMPLATE)
    assert exc.value.status_code == 400


def test_api_campaign_upload_ignores_trailing_blank_rows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import integrations.campaign_app as ca

    monkeypatch.setattr(ca, "UPLOADS_DIR", tmp_path / "uploads")
    client = TestClient(app)
    csv_bytes = (
        "\ufeffrecipient_id,name,phone_number,appointment_date,appointment_time\r\n"
        "REC-001,Shaik,9849436033,Jan-22,4:00 PM\r\n"
        ",,,,\r\n"
        ",,,,\r\n"
    ).encode("utf-8")
    resp = client.post(
        "/api/campaigns",
        data={
            "campaign_id": "CMP-CSV-TEST",
            "campaign_name": "CSV Test",
            "template": TEMPLATE,
        },
        files={"csv_file": ("recipients.csv", csv_bytes, "text/csv")},
    )
    assert resp.status_code == 200
    assert resp.json()["recipient_count"] == 1
    saved = (tmp_path / "uploads" / "CMP-CSV-TEST_recipients.csv").read_text(encoding="utf-8")
    assert "XXXXXX6033" in saved
    assert "9849436033" not in saved


def test_parse_csv_cp1252_semicolon_case_insensitive_and_100_rows() -> None:
    lines = ["Recipient_ID;Name;Phone_Number;Appointment_Date;Appointment_Time"]
    for i in range(1, 101):
        lines.append(f"REC-{i:03d};User \u201c{i}\u201d;+91900000{i:04d};Jan-22;4:00 PM")
    raw = "\r\n".join(lines).encode("cp1252")
    rows = _parse_recipients_csv(raw, TEMPLATE)
    assert len(rows) == 100
    assert rows[0]["recipient_id"] == "REC-001"
    assert rows[99]["recipient_id"] == "REC-100"
