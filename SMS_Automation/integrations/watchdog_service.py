"""Watchdog service monitoring SMS_Automation/input/ with SQLite idempotency, backoff, and dead-letter queue."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

load_dotenv(BASE_DIR / "config" / ".env")

from integrations.db import (
    DEFAULT_DB_PATH,
    init_db,
    is_execution_processed,
    mark_execution_processed,
    migrate_json_to_sqlite,
)
from integrations.retry import retry_with_backoff
from integrations.run_validation import run_validation_for_campaign
from integrations.storage import (
    EXPECTED_CSV_COLUMNS,
    RECEIVED_CSV_COLUMNS,
    validate_csv_structure,
    validate_metadata,
)

INPUT_DIR = BASE_DIR / "input"
FAILED_DIR = INPUT_DIR / "_failed"
LOGS_DIR = BASE_DIR / "logs"

LOGS_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOGS_DIR / "watchdog.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("sms_watchdog")


def move_to_dead_letter(folder: Path, reason: str, failed_dir: Path = FAILED_DIR) -> Path:
    """Move a repeatedly failing or invalid dataset to input/_failed/ with ERROR.txt."""
    failed_dir.mkdir(parents=True, exist_ok=True)
    dest = failed_dir / folder.name
    if dest.exists():
        dest = failed_dir / f"{folder.name}_{int(time.time())}"
    shutil.move(str(folder), str(dest))
    error_file = dest / "ERROR.txt"
    error_file.write_text(
        f"Timestamp: {datetime.now().isoformat(timespec='seconds')}\n"
        f"Folder: {folder.name}\n"
        f"Reason: {reason}\n",
        encoding="utf-8",
    )
    logger.error("Moved %s to dead-letter %s: %s", folder.name, dest, reason)
    return dest


def trigger_jenkins(
    campaign_dir: Path,
    jenkins_url: str | None = None,
    max_attempts: int = 3,
    base_delay_sec: float = 0.5,
) -> tuple[bool, str]:
    """Trigger Jenkins parameterized build using authenticated API + CSRF crumb + backoff."""
    url_base = (jenkins_url or os.getenv("JENKINS_URL", "http://127.0.0.1:8080")).rstrip("/")
    user = os.getenv("JENKINS_USER", "admin")
    token = os.getenv("JENKINS_API_TOKEN", "").strip()
    token_file = BASE_DIR / "config" / ".jenkins_token"
    if not token and token_file.exists():
        token = token_file.read_text(encoding="utf-8").strip()

    job_name = os.getenv("JENKINS_JOB_NAME", "sms-campaign-validation")
    if not token:
        return False, "JENKINS_API_TOKEN not configured"

    session = requests.Session()
    session.auth = (user, token)

    def _call() -> str:
        crumb_resp = session.get(f"{url_base}/crumbIssuer/api/json", timeout=5)
        headers = {}
        if crumb_resp.status_code == 200:
            crumb_data = crumb_resp.json()
            headers[crumb_data["crumbRequestField"]] = crumb_data["crumb"]

        build_url = f"{url_base}/job/{job_name}/buildWithParameters"
        resp = session.post(build_url, params={"CAMPAIGN_DIR": campaign_dir.name}, headers=headers, timeout=10)
        if resp.status_code not in (200, 201, 202):
            raise RuntimeError(f"Jenkins returned HTTP {resp.status_code}: {resp.text[:200]}")
        return f"Jenkins triggered (HTTP {resp.status_code})"

    try:
        msg = retry_with_backoff(_call, max_attempts=max_attempts, base_delay_sec=base_delay_sec)
        return True, msg
    except Exception as exc:
        return False, f"Jenkins unreachable after {max_attempts} attempts: {exc}"


def _read_and_validate_with_lock_retry(folder: Path) -> tuple[bool, str, dict[str, Any]]:
    """Validate CSVs and metadata, retrying briefly if Windows file locks are held."""
    expected_csv = folder / "expected_sms.csv"
    received_csv = folder / "received_sms.csv"
    metadata_json = folder / "metadata.json"

    def _check() -> tuple[bool, str, dict[str, Any]]:
        ok_exp, msg_exp, _ = validate_csv_structure(expected_csv, EXPECTED_CSV_COLUMNS)
        if not ok_exp:
            return False, msg_exp, {}
        ok_rec, msg_rec, _ = validate_csv_structure(received_csv, RECEIVED_CSV_COLUMNS)
        if not ok_rec:
            return False, msg_rec, {}
        ok_meta, msg_meta, meta = validate_metadata(metadata_json)
        if not ok_meta:
            return False, msg_meta, {}
        return True, "OK", meta

    try:
        return retry_with_backoff(
            _check,
            max_attempts=3,
            base_delay_sec=0.15,
            retry_exceptions=(PermissionError, OSError),
        )
    except (PermissionError, OSError) as exc:
        return False, f"File locked or inaccessible: {exc}", {}


def process_campaign_folder(
    folder: Path,
    allow_local_fallback: bool = True,
    db_path: Path = DEFAULT_DB_PATH,
    jenkins_url: str | None = None,
    failed_dir: Path | None = None,
    dead_letter_on_invalid: bool = True,
) -> bool:
    """Validate READY marker, CSVs, metadata, SQLite idempotency, and trigger Jenkins."""
    if not folder.is_dir() or folder.name == "_failed":
        return False
    ready_file = folder / "READY"
    if not ready_file.exists():
        return False

    init_db(db_path)
    if is_execution_processed(folder.name, db_path=db_path):
        return False

    ok, reason, meta = _read_and_validate_with_lock_retry(folder)
    if not ok:
        logger.error("Validation failed for %s: %s", folder.name, reason)
        if dead_letter_on_invalid:
            move_to_dead_letter(folder, reason, failed_dir=failed_dir or (folder.parent / "_failed"))
        return False

    exec_id = str(meta.get("execution_id", "")).strip()
    campaign_id = str(meta.get("campaign_id", "")).strip()

    if is_execution_processed(folder.name, execution_id=exec_id, db_path=db_path):
        logger.warning("Skipping %s: execution_id %s already processed", folder.name, exec_id)
        return False

    logger.info("Detected ready campaign folder: %s (execution_id=%s)", folder.name, exec_id)
    ok_jenkins, jenkins_msg = trigger_jenkins(folder, jenkins_url=jenkins_url)
    mode_used = "jenkins"

    if not ok_jenkins:
        logger.warning("Jenkins trigger failed (%s).", jenkins_msg)
        if not allow_local_fallback:
            move_to_dead_letter(folder, jenkins_msg, failed_dir=failed_dir or (folder.parent / "_failed"))
            return False
        logger.info("Running standalone Python validation fallback for %s...", folder.name)
        exit_code = run_validation_for_campaign(folder, mark_processed=True, db_path=db_path)
        mode_used = f"standalone_fallback (exit_code={exit_code})"
    else:
        logger.info("Successfully triggered Jenkins for %s: %s", folder.name, jenkins_msg)

    mark_execution_processed(
        folder_name=folder.name,
        execution_id=exec_id,
        campaign_id=campaign_id,
        trigger_mode=mode_used,
        db_path=db_path,
    )
    return True


class CampaignFolderHandler(FileSystemEventHandler):
    def __init__(self, input_dir: Path = INPUT_DIR, db_path: Path = DEFAULT_DB_PATH):
        self.input_dir = input_dir
        self.db_path = db_path

    def on_created(self, event):
        path = Path(event.src_path)
        folder = path if path.is_dir() else path.parent
        if folder.parent == self.input_dir and folder.name != "_failed":
            time.sleep(0.2)
            process_campaign_folder(folder, db_path=self.db_path)

    def on_modified(self, event):
        path = Path(event.src_path)
        if path.name == "READY" and path.parent.parent == self.input_dir and path.parent.name != "_failed":
            time.sleep(0.15)
            process_campaign_folder(path.parent, db_path=self.db_path)


def scan_existing(input_dir: Path = INPUT_DIR, db_path: Path = DEFAULT_DB_PATH, **kwargs: Any) -> int:
    """Restart recovery: scan input/ for any un-processed READY folders."""
    input_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for item in sorted(input_dir.iterdir()):
        if item.is_dir() and item.name != "_failed" and process_campaign_folder(item, db_path=db_path, **kwargs):
            count += 1
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description="SMS Automation input/ folder watchdog.")
    parser.add_argument("--once", action="store_true", help="Scan existing READY folders once and exit.")
    args = parser.parse_args()

    migrate_json_to_sqlite(
        BASE_DIR / "campaigns" / "campaigns.json",
        LOGS_DIR / "processed_executions.json",
    )

    logger.info("Starting watchdog scan on %s", INPUT_DIR)
    scan_existing()
    if args.once:
        return

    observer = Observer()
    observer.schedule(CampaignFolderHandler(), str(INPUT_DIR), recursive=True)
    observer.start()
    logger.info("Watchdog active. Monitoring %s for READY campaign folders...", INPUT_DIR)
    try:
        while True:
            time.sleep(2)
            scan_existing()
    except KeyboardInterrupt:
        observer.stop()
    observer.join()


if __name__ == "__main__":
    main()
