"""Live Campaign Execution Validation Tests (invoked per campaign via --campaign-dir)."""

from __future__ import annotations

from pathlib import Path

from integrations.validator import validate_campaign_folder


def test_campaign_dataset_validation(campaign_dir: Path) -> None:
    """Validate expected_sms.csv vs received_sms.csv for an executed campaign."""
    summary = validate_campaign_folder(campaign_dir)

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
