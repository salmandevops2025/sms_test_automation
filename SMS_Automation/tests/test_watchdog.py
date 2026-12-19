"""Phase 2: Real Watchdog, SQLite WAL, Idempotency, Backoff & Dead-Letter Tests."""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from integrations.db import (
    get_connection,
    init_db,
    is_execution_processed,
    migrate_json_to_sqlite,
    record_outbound_message,
)
from integrations.storage import EXPECTED_CSV_COLUMNS, RECEIVED_CSV_COLUMNS, atomic_write_csv, atomic_write_json
from integrations.watchdog_service import process_campaign_folder, scan_existing


def _write_valid_folder(root: Path, folder_name: str, exec_id: str, create_ready: bool = True) -> Path:
    cdir = root / folder_name
    cdir.mkdir(parents=True, exist_ok=True)
    atomic_write_csv(
        cdir / "expected_sms.csv",
        EXPECTED_CSV_COLUMNS,
        [
            {
                "campaign_id": "CMP-WD",
                "execution_id": exec_id,
                "recipient_id": "REC-001",
                "phone_number": "+15550101001",
                "expected_message": "Hi Salman, your appointment is scheduled for January 20 at 10 AM.",
            }
        ],
    )
    atomic_write_csv(
        cdir / "received_sms.csv",
        RECEIVED_CSV_COLUMNS,
        [
            {
                "campaign_id": "CMP-WD",
                "execution_id": exec_id,
                "recipient_id": "REC-001",
                "phone_number": "+15550101001",
                "received_message": "Hi Salman, your appointment is scheduled for January 20 at 10 AM.",
                "received_timestamp": "2026-12-19T10:00:00",
                "message_id": "SIM-1",
            }
        ],
    )
    atomic_write_json(
        cdir / "metadata.json",
        {
            "campaign_id": "CMP-WD",
            "execution_id": exec_id,
            "campaign_name": "Watchdog Test",
            "execution_timestamp": "2026-12-19T10:00:00",
            "test_mode": "simulation",
            "simulated": True,
            "expected_recipient_count": 1,
        },
    )
    if create_ready:
        (cdir / "READY").write_text("READY\n", encoding="utf-8")
    return cdir


def test_sqlite_wal_and_json_migration(tmp_path: Path):
    db_path = tmp_path / "test.db"
    camp_json = tmp_path / "campaigns.json"
    proc_json = tmp_path / "processed_executions.json"

    camp_json.write_text(
        json.dumps(
            {
                "CMP-1001": {
                    "campaign_name": "Appointment Reminder",
                    "template": "Hi {name}",
                    "status": "EXPORTED",
                    "recipients": [{"recipient_id": "REC-001"}],
                    "executions": [
                        {
                            "execution_id": "EXE-MIG-1",
                            "dataset_folder": "campaign_20261219_000001",
                            "mode": "simulation",
                            "simulated": True,
                            "outbound_records": [
                                {
                                    "recipient_id": "REC-001",
                                    "phone_number": "+15550101001",
                                    "message": "Hi Salman",
                                    "status": "SIMULATED_SENT",
                                    "provider": "local_mock_gateway",
                                    "message_id": "SIM-1",
                                    "simulated": True,
                                }
                            ],
                        }
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    proc_json.write_text(
        json.dumps({"processed": {"campaign_20261219_000001": {"execution_id": "EXE-MIG-1", "campaign_id": "CMP-1001"}}}),
        encoding="utf-8",
    )

    res = migrate_json_to_sqlite(camp_json, proc_json, db_path=db_path)
    assert res["campaigns"] == 1
    assert res["executions"] == 1
    assert res["outbound_messages"] == 1
    assert camp_json.with_suffix(".json.bak").exists()
    assert proc_json.with_suffix(".json.bak").exists()
    assert is_execution_processed("campaign_20261219_000001", "EXE-MIG-1", db_path=db_path)

    with get_connection(db_path) as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert mode.lower() == "wal"

    # Gateway send idempotency
    assert not record_outbound_message(
        "EXE-MIG-1", "CMP-1001", "REC-001", "+15550101001", "Hi", "SIMULATED_SENT", "mock", "SIM-1", True, "out:EXE-MIG-1:REC-001", db_path=db_path
    )


def test_watchdog_partial_write_and_restart_recovery(tmp_path: Path):
    db_path = tmp_path / "wd.db"
    input_dir = tmp_path / "input"
    input_dir.mkdir()

    # Partial write (no READY marker yet)
    cdir = _write_valid_folder(input_dir, "campaign_20261219_120000", "EXE-WD-1", create_ready=False)
    assert scan_existing(input_dir=input_dir, db_path=db_path) == 0

    # Complete write -> restart recovery picks it up once, duplicate scan ignores it
    (cdir / "READY").write_text("READY\n", encoding="utf-8")
    assert scan_existing(input_dir=input_dir, db_path=db_path) == 1
    assert scan_existing(input_dir=input_dir, db_path=db_path) == 0


def test_watchdog_ready_too_early_moves_to_dead_letter(tmp_path: Path):
    db_path = tmp_path / "wd.db"
    input_dir = tmp_path / "input"
    cdir = input_dir / "campaign_20261219_120001"
    cdir.mkdir(parents=True)
    # READY created before CSVs exist
    (cdir / "READY").write_text("READY\n", encoding="utf-8")

    assert process_campaign_folder(cdir, db_path=db_path) is False
    failed_folder = input_dir / "_failed" / "campaign_20261219_120001"
    assert failed_folder.exists()
    assert (failed_folder / "ERROR.txt").exists()


def test_watchdog_windows_file_lock_handling(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "wd.db"
    input_dir = tmp_path / "input"
    cdir = _write_valid_folder(input_dir, "campaign_20261219_120002", "EXE-WD-LOCK", create_ready=True)

    attempts = {"n": 0}
    orig_validate = __import__("integrations.watchdog_service", fromlist=["validate_csv_structure"]).validate_csv_structure

    def flaky_validate(path, cols):
        if path.name == "expected_sms.csv" and attempts["n"] == 0:
            attempts["n"] += 1
            raise PermissionError("Simulated Windows file lock")
        return orig_validate(path, cols)

    monkeypatch.setattr("integrations.watchdog_service.validate_csv_structure", flaky_validate)
    assert process_campaign_folder(cdir, db_path=db_path) is True


def test_watchdog_jenkins_down_and_recovery_with_real_http_server(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "wd.db"
    input_dir = tmp_path / "input"
    monkeypatch.setenv("JENKINS_API_TOKEN", "test-token")
    monkeypatch.setenv("JENKINS_USER", "admin")

    # 1. Jenkins down (unreachable port) + allow_local_fallback=False -> dead-letter
    cdir1 = _write_valid_folder(input_dir, "campaign_20261219_120003", "EXE-WD-J1", create_ready=True)
    ok1 = process_campaign_folder(
        cdir1,
        allow_local_fallback=False,
        db_path=db_path,
        jenkins_url="http://127.0.0.1:59999",
    )
    assert ok1 is False
    assert (input_dir / "_failed" / "campaign_20261219_120003" / "ERROR.txt").exists()

    # 2. Jenkins temporarily 503 then comes back 201 on retry
    state = {"posts": 0}

    class MockJenkinsHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"crumbRequestField":"Jenkins-Crumb","crumb":"abc"}')

        def do_POST(self):
            state["posts"] += 1
            if state["posts"] == 1:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b"Service Unavailable")
            else:
                self.send_response(201)
                self.end_headers()
                self.wfile.write(b"Queued")

        def log_message(self, format, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), MockJenkinsHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        cdir2 = _write_valid_folder(input_dir, "campaign_20261219_120004", "EXE-WD-J2", create_ready=True)
        ok2 = process_campaign_folder(
            cdir2,
            allow_local_fallback=False,
            db_path=db_path,
            jenkins_url=f"http://127.0.0.1:{port}",
        )
        assert ok2 is True
        assert state["posts"] == 2
        assert is_execution_processed("campaign_20261219_120004", "EXE-WD-J2", db_path=db_path)
    finally:
        server.shutdown()
        server.server_close()
