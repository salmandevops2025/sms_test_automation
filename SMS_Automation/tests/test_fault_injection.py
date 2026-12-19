"""Phase 1: Fault-Injection Layer Tests & Full Fault-Matrix Verification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from integrations.fault_injector import FaultConfig, FaultInjector
from integrations.sms_gateway import MockSMSGateway
from integrations.storage import create_campaign_input_dataset
from integrations.validator import validate_campaign_folder


FAULT_MATRIX_CASES = [
    ("drop_message", "missing_messages", {"recipient_id": "REC-001"}),
    ("duplicate_message", "duplicate_messages", {"recipient_id": "REC-001"}),
    ("delay_message", "latency_violations", {"recipient_id": "REC-001", "params": {"delay_ms": 1500}}),
    ("reorder_messages", "order_violations", {}),
    ("truncate_message", "content_mismatches", {"recipient_id": "REC-001", "params": {"max_length": 20}}),
    ("corrupt_encoding", "content_mismatches", {"recipient_id": "REC-001"}),
    ("swap_name", "content_mismatches", {"recipient_id": "REC-001", "params": {"new_name": "Rohan"}}),
    ("swap_date", "content_mismatches", {"recipient_id": "REC-001", "params": {"new_date": "January 25"}}),
    ("swap_time", "content_mismatches", {"recipient_id": "REC-001", "params": {"new_time": "04 PM"}}),
    ("wrong_phone_number", "incorrect_recipients", {"recipient_id": "REC-001", "params": {"phone_number": "+15559990000"}}),
    ("wrong_recipient_id", "missing_messages", {"recipient_id": "REC-001", "params": {"recipient_id": "REC-999"}}),
    ("wrong_execution_id", "missing_messages", {"recipient_id": "REC-001", "params": {"execution_id": "EXE-BAD-001"}}),
]


def _make_sample_batches(exec_id: str = "EXE-FAULT-001"):
    recipients = [
        ("REC-001", "Salman", "+15550101001", "January 20", "10 AM"),
        ("REC-002", "Aisha", "+15550101002", "January 20", "11 AM"),
        ("REC-003", "Rohan", "+15550101003", "January 21", "09 AM"),
    ]
    exp, rec = [], []
    for rid, name, phone, dt, tm in recipients:
        msg = f"Hi {name}, your appointment is scheduled for {dt} at {tm}."
        exp.append(
            {
                "campaign_id": "CMP-FAULT",
                "execution_id": exec_id,
                "recipient_id": rid,
                "phone_number": phone,
                "expected_message": msg,
            }
        )
        rec.append(
            {
                "campaign_id": "CMP-FAULT",
                "execution_id": exec_id,
                "recipient_id": rid,
                "phone_number": phone,
                "received_message": msg,
                "received_timestamp": "2026-12-19T10:00:00",
                "message_id": f"SIM-{rid}",
            }
        )
    return exp, rec


@pytest.mark.parametrize("fault_type,expected_metric,rule_extra", FAULT_MATRIX_CASES)
def test_individual_fault_detection(tmp_path: Path, fault_type: str, expected_metric: str, rule_extra: dict):
    cfg = FaultConfig.from_dict({"seed": 42, "faults": [{"type": fault_type, **rule_extra}]})
    gw = MockSMSGateway(log_file=tmp_path / "gw.jsonl", fault_config=cfg)
    exp, rec = _make_sample_batches()
    faulted_rec, applied = gw.simulate_received_batch(rec)

    cdir = create_campaign_input_dataset(
        input_root=tmp_path / "input",
        campaign_id="CMP-FAULT",
        campaign_name="Fault Matrix",
        test_mode="simulation",
        expected_rows=exp,
        received_rows=faulted_rec,
        execution_id="EXE-FAULT-001",
        simulated=True,
        extra_metadata={"strict_order": True, "max_delivery_delay_ms": 500, "applied_faults": applied},
    )
    meta = json.loads((cdir / "metadata.json").read_text(encoding="utf-8"))
    assert meta["simulated"] is True

    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "FAIL"
    assert getattr(summary, expected_metric) >= 1, f"{fault_type} did not increment {expected_metric}"


def test_fault_matrix_100_percent_detection(tmp_path: Path):
    """Run every supported fault against a fresh campaign and verify 100% detection rate."""
    results = []
    for idx, (fault_type, expected_metric, rule_extra) in enumerate(FAULT_MATRIX_CASES):
        exec_id = f"EXE-MTX-{idx:02d}"
        cfg = FaultConfig.from_dict({"seed": 123, "faults": [{"type": fault_type, **rule_extra}]})
        gw = MockSMSGateway(log_file=tmp_path / "gw.jsonl", fault_config=cfg)
        exp, rec = _make_sample_batches(exec_id=exec_id)
        faulted_rec, _ = gw.simulate_received_batch(rec)

        cdir = create_campaign_input_dataset(
            input_root=tmp_path / f"run_{idx}",
            campaign_id="CMP-FAULT",
            campaign_name="Fault Matrix",
            test_mode="simulation",
            expected_rows=exp,
            received_rows=faulted_rec,
            execution_id=exec_id,
            simulated=True,
            extra_metadata={"strict_order": True, "max_delivery_delay_ms": 500},
        )
        summary = validate_campaign_folder(cdir)
        detected = summary.overall_status == "FAIL" and getattr(summary, expected_metric) >= 1
        results.append((fault_type, expected_metric, summary.overall_status, detected))

    assert all(r[3] for r in results), f"Undetected faults: {[r for r in results if not r[3]]}"


def test_seeded_fault_determinism(tmp_path: Path):
    cfg1 = FaultConfig.from_dict({"seed": 99, "faults": [{"type": "reorder_messages"}, {"type": "swap_date", "probability": 0.5}]})
    cfg2 = FaultConfig.from_dict({"seed": 99, "faults": [{"type": "reorder_messages"}, {"type": "swap_date", "probability": 0.5}]})
    _, rec1 = _make_sample_batches()
    _, rec2 = _make_sample_batches()
    out1 = FaultInjector(cfg1).apply(rec1)
    out2 = FaultInjector(cfg2).apply(rec2)
    assert out1 == out2


def test_yaml_fault_profile_loading():
    yaml_path = Path(__file__).resolve().parent.parent / "config" / "fault_profiles.yaml"
    cfg = FaultConfig.from_file(yaml_path, profile="smoke_faults")
    assert cfg.seed == 42
    assert [f.type for f in cfg.faults] == ["swap_date", "drop_message"]
