"""Phase 8: Load & Throughput Benchmark (excluded from default pytest; run with `pytest -m load -s`)."""

from __future__ import annotations

import os
import platform
import time
from pathlib import Path

import pytest

from integrations.db import record_outbound_messages_batch
from integrations.storage import create_campaign_input_dataset
from integrations.validator import validate_campaign_folder
from integrations.watchdog_service import process_campaign_folder


@pytest.mark.load
@pytest.mark.parametrize("recipient_count", [1000, 10000])
def test_load_benchmark_throughput(tmp_path: Path, recipient_count: int):
    db_path = tmp_path / f"load_{recipient_count}.db"
    exec_id = f"EXE-LOAD-{recipient_count}"
    exp_rows = []
    rec_rows = []
    db_batch = []

    for i in range(recipient_count):
        rid = f"REC-{i:05d}"
        phone = f"+1555{i:07d}"
        msg = f"Hi Patient{i}, your appointment is scheduled for January 20 at 10 AM."
        exp_rows.append(
            {
                "campaign_id": "CMP-LOAD",
                "execution_id": exec_id,
                "recipient_id": rid,
                "phone_number": phone,
                "expected_message": msg,
            }
        )
        rec_rows.append(
            {
                "campaign_id": "CMP-LOAD",
                "execution_id": exec_id,
                "recipient_id": rid,
                "phone_number": phone,
                "received_message": msg,
                "received_timestamp": "2026-12-19T15:00:00",
                "message_id": f"SIM-{i:05d}",
            }
        )
        db_batch.append((exec_id, "CMP-LOAD", rid, phone, msg, "SIMULATED_SENT", "local_mock_gateway", f"SIM-{i:05d}", 1, f"out:{exec_id}:{rid}"))

    t0 = time.perf_counter()
    inserted = record_outbound_messages_batch(db_batch, db_path=db_path)
    t_db = time.perf_counter() - t0

    t1 = time.perf_counter()
    cdir = create_campaign_input_dataset(
        input_root=tmp_path / "input",
        campaign_id="CMP-LOAD",
        campaign_name=f"Load {recipient_count}",
        test_mode="simulation",
        expected_rows=exp_rows,
        received_rows=rec_rows,
        execution_id=exec_id,
        simulated=True,
    )
    t_write = time.perf_counter() - t1

    t2 = time.perf_counter()
    summary = validate_campaign_folder(cdir)
    t_val = time.perf_counter() - t2

    print(
        f"\n[LOAD {recipient_count}] Python={platform.python_version()} CPU_count={os.cpu_count()} OS={platform.platform()}\n"
        f"  SQLite batch insert: {inserted} rows in {t_db:.4f}s ({inserted / t_db:,.0f} rows/s)\n"
        f"  Atomic CSV+READY write: {t_write:.4f}s ({recipient_count / t_write:,.0f} rows/s)\n"
        f"  Validator (dict-indexed): {t_val:.4f}s ({recipient_count / t_val:,.0f} rows/s)"
    )

    assert inserted == recipient_count
    assert summary.overall_status == "PASS"
    assert summary.matched_messages == recipient_count
