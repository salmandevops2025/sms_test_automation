"""Standalone Python Validation Runner (used by Jenkins and as standalone fallback)."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from integrations.db import DEFAULT_DB_PATH, get_delivery_statuses_for_execution, record_validation_result
from integrations.reporting import generate_trend_dashboard, send_failure_alert
from integrations.storage import validate_metadata
from integrations.validator import validate_campaign_folder


def run_validation_for_campaign(
    campaign_dir: Path,
    mark_processed: bool = True,
    db_path: Path = DEFAULT_DB_PATH,
) -> int:
    """Validate campaign_dir, run pytest with pytest-html, write summary JSON, and mark processed."""
    campaign_dir = campaign_dir.resolve()
    if not campaign_dir.exists():
        print(f"ERROR: Campaign directory not found: {campaign_dir}", file=sys.stderr)
        return 2

    report_dir = BASE_DIR / "reports" / campaign_dir.name
    report_dir.mkdir(parents=True, exist_ok=True)
    html_report = report_dir / "test_report.html"
    junit_report = report_dir / "junit_report.xml"
    summary_file = report_dir / "validation_summary.json"

    # Write validation_summary.json first (or capture error if dataset is invalid)
    try:
        _, _, meta = validate_metadata(campaign_dir / "metadata.json")
        dlr_summary: dict[str, int] = {}
        try:
            dlr_summary = get_delivery_statuses_for_execution(str(meta.get("execution_id", "")), db_path=db_path)
        except Exception as db_exc:
            print(f"Warning: could not read DLR from SQLite ({db_exc}); continuing without DLR.", file=sys.stderr)

        summary = validate_campaign_folder(campaign_dir, delivery_status_summary=dlr_summary)
        summary_dict = summary.to_dict()
        summary_file.write_text(json.dumps(summary_dict, indent=2, ensure_ascii=False), encoding="utf-8")

        try:
            record_validation_result(summary_dict, dataset_folder=campaign_dir.name, db_path=db_path)
            generate_trend_dashboard(BASE_DIR / "reports" / "trend_dashboard.html", db_path=db_path)
        except Exception as db_exc:
            print(f"Warning: could not update SQLite/trend dashboard ({db_exc}).", file=sys.stderr)

        if summary.overall_status == "FAIL":
            send_failure_alert(summary_dict)
    except Exception as exc:
        summary_file.write_text(
            json.dumps({"overall_status": "FAIL", "error": str(exc)}, indent=2),
            encoding="utf-8",
        )

    pytest_cmd = [
        sys.executable,
        "-m",
        "pytest",
        str(BASE_DIR / "tests" / "test_campaign_execution.py"),
        f"--campaign-dir={campaign_dir}",
        f"--html={html_report}",
        f"--junitxml={junit_report}",
        "--self-contained-html",
        "-v",
        "-s",
    ]
    proc = subprocess.run(pytest_cmd, cwd=str(BASE_DIR), check=False)

    if mark_processed:
        processed_dir = BASE_DIR / "processed" / campaign_dir.name
        if not processed_dir.exists():
            shutil.copytree(campaign_dir, processed_dir)
        (processed_dir / "PROCESSED").write_text(f"exit_code={proc.returncode}\n", encoding="utf-8")

    return proc.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="Run SMS campaign validation and generate HTML report.")
    parser.add_argument("--campaign-dir", required=True, help="Path to campaign folder inside input/")
    parser.add_argument("--no-mark-processed", action="store_true", help="Do not copy to processed/")
    args = parser.parse_args()

    target = Path(args.campaign_dir)
    if not target.is_absolute():
        candidate = BASE_DIR / "input" / args.campaign_dir
        target = candidate if candidate.exists() else (BASE_DIR / args.campaign_dir)

    return run_validation_for_campaign(target, mark_processed=not args.no_mark_processed)


if __name__ == "__main__":
    raise SystemExit(main())
