"""Interactive Time-Saving Calculator for SMS_Automation.

Takes your manual testing estimate (minutes per recipient check, or total manual
minutes) and compares it against the measured automated validation times.
"""

from __future__ import annotations

import argparse

# Measured median validator times from test_load.py (Python 3.14.6, 8-CPU Windows 11)
MEASURED_AUTOMATED_SECONDS = {
    1000: 0.0356,
    10000: 0.3313,
}
# Measured end-to-end Jenkins pipeline time for 6 recipients (Build #60)
MEASURED_PIPELINE_SECONDS = 39.226


def calculate_savings(
    recipients: int,
    minutes_per_manual_check: float,
    automated_seconds: float | None = None,
) -> dict[str, float]:
    """Compute manual vs automated time and net savings in minutes."""
    if recipients <= 0:
        raise ValueError("recipients must be positive")
    if minutes_per_manual_check < 0:
        raise ValueError("minutes_per_manual_check cannot be negative")

    if automated_seconds is None:
        if recipients in MEASURED_AUTOMATED_SECONDS:
            automated_seconds = MEASURED_AUTOMATED_SECONDS[recipients]
        else:
            # Linear scaling from measured 10,000-row validator rate + pipeline overhead
            automated_seconds = MEASURED_PIPELINE_SECONDS + (recipients / 10000.0) * 0.3313

    manual_minutes = recipients * minutes_per_manual_check
    automated_minutes = automated_seconds / 60.0
    saved_minutes = manual_minutes - automated_minutes
    pct_saved = (saved_minutes / manual_minutes * 100.0) if manual_minutes > 0 else 0.0
    return {
        "recipients": float(recipients),
        "manual_minutes": manual_minutes,
        "automated_minutes": automated_minutes,
        "saved_minutes": saved_minutes,
        "pct_saved": pct_saved,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Calculate SMS QA time savings from your manual estimate.")
    parser.add_argument("--recipients", type=int, help="Number of recipients in the campaign (e.g., 100, 1000).")
    parser.add_argument(
        "--minutes-per-check",
        type=float,
        help="Your manual estimate: minutes spent checking one SMS by eye (e.g., 0.5).",
    )
    args = parser.parse_args()

    recipients = args.recipients
    if recipients is None:
        recipients = int(input("Enter number of recipients in the campaign (e.g. 100): ").strip())

    minutes_per_check = args.minutes_per_check
    if minutes_per_check is None:
        minutes_per_check = float(input("Enter your manual estimate (minutes per SMS check, e.g. 0.5): ").strip())

    res = calculate_savings(recipients, minutes_per_check)
    print("\n=== SMS Campaign Testing Time-Saving Summary ===")
    print(f"Recipients checked     : {int(res['recipients'])}")
    print(f"Your manual estimate   : {res['manual_minutes']:.2f} minutes")
    print(f"Automated run time     : {res['automated_minutes']:.4f} minutes ({res['automated_minutes'] * 60:.2f}s)")
    print(f"Estimated time saved   : {res['saved_minutes']:.2f} minutes ({res['pct_saved']:.1f}%)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
