"""Live Campaign Execution Validation Tests (invoked per campaign via --campaign-dir)."""

from __future__ import annotations

import csv
from pathlib import Path

from integrations.reporting import mask_phone_number
from integrations.validator import validate_campaign_folder


def _print_expected_vs_received(campaign_dir: Path) -> None:
    """Print masked Expected vs Received SMS rows so they appear in console output."""
    exp_path = campaign_dir / "expected_sms.csv"
    rec_path = campaign_dir / "received_sms.csv"
    if not exp_path.exists() or not rec_path.exists():
        return

    with exp_path.open("r", encoding="utf-8", newline="") as f:
        exp_rows = list(csv.DictReader(f))
    with rec_path.open("r", encoding="utf-8", newline="") as f:
        rec_rows = list(csv.DictReader(f))

    rec_by_id: dict[str, list[dict[str, str]]] = {}
    for row in rec_rows:
        rec_by_id.setdefault(row.get("recipient_id", ""), []).append(row)

    print("\n=== EXPECTED vs RECEIVED SMS ===")
    for exp in exp_rows:
        rid = exp.get("recipient_id", "")
        phone = mask_phone_number(exp.get("phone_number", ""))
        exp_msg = exp.get("expected_message", "")
        matches = rec_by_id.get(rid, [])
        if not matches:
            print(f"[{rid} | {phone}] EXPECTED: {exp_msg} | RECEIVED: <MISSING>")
        else:
            for rec in matches:
                rec_msg = rec.get("received_message", "")
                status = "MATCH" if exp_msg == rec_msg else "MISMATCH"
                print(f"[{rid} | {phone}] ({status}) EXPECTED: {exp_msg} | RECEIVED: {rec_msg}")
    print("================================\n")


def test_campaign_dataset_validation(campaign_dir: Path) -> None:
    """Validate expected_sms.csv vs received_sms.csv for an executed campaign."""
    summary = validate_campaign_folder(campaign_dir)
    _print_expected_vs_received(campaign_dir)

    if summary.overall_status != "PASS":
        details = []
        for f in summary.failures:
            details.append(
                f"\nRecipient: {f['recipient_id']} ({f['phone_number']})\n"
                f"Expected:\n{f['expected']}\n"
                f"Received:\n{f['received']}\n"
                f"Result: {f['result']}\n"
                f"Reason: {f['reason']}"
            )
        raise AssertionError(
            f"Campaign {summary.campaign_id} ({summary.execution_id}) FAILED "
            f"({summary.fail_count} failures, {summary.pass_count} passed):" + "\n".join(details)
        )

    assert summary.matched_messages == summary.total_expected_messages
    assert summary.fail_count == 0
