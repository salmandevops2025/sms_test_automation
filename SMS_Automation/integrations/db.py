"""SQLite (WAL mode) State Store & One-Time JSON Migration (Phase 2)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "logs" / "sms_automation.db"


def get_connection(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def init_db(db_path: Path = DEFAULT_DB_PATH) -> None:
    """Create all required tables if they do not exist."""
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS campaigns (
                campaign_id TEXT PRIMARY KEY,
                campaign_name TEXT NOT NULL,
                template TEXT NOT NULL,
                scheduled_time TEXT,
                status TEXT NOT NULL,
                mode TEXT NOT NULL,
                recipients_json TEXT NOT NULL,
                dlt_template_id TEXT,
                sender_id TEXT,
                entity_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS executions (
                execution_id TEXT PRIMARY KEY,
                campaign_id TEXT NOT NULL,
                dataset_folder TEXT UNIQUE,
                mode TEXT NOT NULL,
                simulated INTEGER NOT NULL,
                status TEXT NOT NULL,
                trigger_mode TEXT,
                idempotency_key TEXT UNIQUE,
                created_at TEXT NOT NULL,
                processed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS outbound_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                execution_id TEXT NOT NULL,
                campaign_id TEXT NOT NULL,
                recipient_id TEXT NOT NULL,
                phone_number TEXT NOT NULL,
                message TEXT NOT NULL,
                status TEXT NOT NULL,
                provider TEXT NOT NULL,
                message_id TEXT,
                simulated INTEGER NOT NULL,
                idempotency_key TEXT UNIQUE,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS received_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                execution_id TEXT NOT NULL,
                campaign_id TEXT NOT NULL,
                recipient_id TEXT,
                phone_number TEXT NOT NULL,
                received_message TEXT NOT NULL,
                received_timestamp TEXT NOT NULL,
                message_id TEXT,
                source TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS delivery_status (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                execution_id TEXT NOT NULL,
                campaign_id TEXT NOT NULL,
                recipient_id TEXT,
                message_id TEXT,
                status TEXT NOT NULL,
                provider TEXT,
                error_code TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS validation_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                execution_id TEXT NOT NULL,
                campaign_id TEXT NOT NULL,
                dataset_folder TEXT NOT NULL,
                overall_status TEXT NOT NULL,
                total_expected INTEGER NOT NULL,
                total_received INTEGER NOT NULL,
                matched INTEGER NOT NULL,
                missing INTEGER NOT NULL,
                duplicates INTEGER NOT NULL,
                incorrect_recipients INTEGER NOT NULL,
                content_mismatches INTEGER NOT NULL,
                summary_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS suppression_list (
                phone_number TEXT PRIMARY KEY,
                reason TEXT NOT NULL,
                source TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS appointments (
                campaign_id TEXT NOT NULL,
                recipient_id TEXT NOT NULL,
                phone_number TEXT NOT NULL,
                appointment_date TEXT NOT NULL,
                appointment_time TEXT NOT NULL,
                status TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (campaign_id, recipient_id)
            );

            CREATE TABLE IF NOT EXISTS campaign_step_runs (
                idempotency_key TEXT PRIMARY KEY,
                campaign_id TEXT NOT NULL,
                step_name TEXT NOT NULL,
                execution_id TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS inbound_replies (
                message_sid TEXT PRIMARY KEY,
                phone_number TEXT NOT NULL,
                raw_body TEXT NOT NULL,
                normalized_action TEXT NOT NULL,
                auto_reply_logged TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )


def upsert_campaign(camp: dict[str, Any], db_path: Path = DEFAULT_DB_PATH) -> None:
    init_db(db_path)
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO campaigns (
                campaign_id, campaign_name, template, scheduled_time, status, mode,
                recipients_json, dlt_template_id, sender_id, entity_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(campaign_id) DO UPDATE SET
                campaign_name=excluded.campaign_name,
                template=excluded.template,
                scheduled_time=excluded.scheduled_time,
                status=excluded.status,
                mode=excluded.mode,
                recipients_json=excluded.recipients_json,
                dlt_template_id=excluded.dlt_template_id,
                sender_id=excluded.sender_id,
                entity_id=excluded.entity_id,
                updated_at=excluded.updated_at
            """,
            (
                camp["campaign_id"],
                camp["campaign_name"],
                camp["template"],
                camp.get("scheduled_time"),
                camp.get("status", "CREATED"),
                camp.get("mode", "simulation"),
                json.dumps(camp.get("recipients", []), ensure_ascii=False),
                camp.get("dlt_template_id"),
                camp.get("sender_id"),
                camp.get("entity_id"),
                camp.get("created_at", now),
                now,
            ),
        )


def list_campaigns(db_path: Path = DEFAULT_DB_PATH) -> dict[str, dict[str, Any]]:
    init_db(db_path)
    with get_connection(db_path) as conn:
        rows = conn.execute("SELECT * FROM campaigns ORDER BY updated_at DESC").fetchall()
        result: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            d["recipients"] = json.loads(d.pop("recipients_json"))
            result[d["campaign_id"]] = d
        return result


def get_campaign(campaign_id: str, db_path: Path = DEFAULT_DB_PATH) -> dict[str, Any] | None:
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["recipients"] = json.loads(d.pop("recipients_json"))
        return d


def record_execution(
    execution_id: str,
    campaign_id: str,
    dataset_folder: str,
    mode: str,
    simulated: bool,
    status: str,
    idempotency_key: str,
    trigger_mode: str | None = None,
    processed_at: str | None = None,
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    init_db(db_path)
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO executions (
                execution_id, campaign_id, dataset_folder, mode, simulated,
                status, trigger_mode, idempotency_key, created_at, processed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(execution_id) DO UPDATE SET
                status=excluded.status,
                trigger_mode=COALESCE(excluded.trigger_mode, executions.trigger_mode),
                processed_at=COALESCE(excluded.processed_at, executions.processed_at)
            """,
            (
                execution_id,
                campaign_id,
                dataset_folder,
                mode,
                1 if simulated else 0,
                status,
                trigger_mode,
                idempotency_key,
                now,
                processed_at,
            ),
        )


def is_execution_processed(folder_name: str, execution_id: str = "", db_path: Path = DEFAULT_DB_PATH) -> bool:
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT execution_id FROM executions
            WHERE (dataset_folder = ? OR (execution_id = ? AND execution_id != ''))
              AND processed_at IS NOT NULL
            """,
            (folder_name, execution_id),
        ).fetchone()
        return row is not None


def mark_execution_processed(
    folder_name: str,
    execution_id: str,
    campaign_id: str,
    trigger_mode: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    init_db(db_path)
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO executions (
                execution_id, campaign_id, dataset_folder, mode, simulated,
                status, trigger_mode, idempotency_key, created_at, processed_at
            ) VALUES (?, ?, ?, 'simulation', 1, 'PROCESSED', ?, ?, ?, ?)
            ON CONFLICT(execution_id) DO UPDATE SET
                status='PROCESSED',
                trigger_mode=excluded.trigger_mode,
                processed_at=excluded.processed_at
            """,
            (execution_id or f"EXE-{folder_name}", campaign_id, folder_name, trigger_mode, f"trigger:{folder_name}", now, now),
        )


def record_outbound_message(
    execution_id: str,
    campaign_id: str,
    recipient_id: str,
    phone_number: str,
    message: str,
    status: str,
    provider: str,
    message_id: str,
    simulated: bool,
    idempotency_key: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> bool:
    """Insert outbound message idempotently; returns False if already sent for this key."""
    init_db(db_path)
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO outbound_messages (
                execution_id, campaign_id, recipient_id, phone_number, message,
                status, provider, message_id, simulated, idempotency_key, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                execution_id,
                campaign_id,
                recipient_id,
                phone_number,
                message,
                status,
                provider,
                message_id,
                1 if simulated else 0,
                idempotency_key,
                now,
            ),
        )
        return cur.rowcount > 0


def record_delivery_status(
    execution_id: str,
    campaign_id: str,
    recipient_id: str,
    message_id: str,
    status: str,
    provider: str = "",
    error_code: str = "",
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    init_db(db_path)
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO delivery_status (
                execution_id, campaign_id, recipient_id, message_id, status, provider, error_code, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (execution_id, campaign_id, recipient_id, message_id, status, provider, error_code, now),
        )


def get_delivery_statuses_for_execution(execution_id: str, db_path: Path = DEFAULT_DB_PATH) -> dict[str, int]:
    """Return counts of latest delivery_status per message_id/recipient_id for an execution."""
    init_db(db_path)
    counts: dict[str, int] = {}
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT status, COUNT(*) AS cnt FROM (
                SELECT COALESCE(NULLIF(message_id, ''), recipient_id) AS msg_key, status
                FROM delivery_status
                WHERE execution_id = ?
                GROUP BY msg_key
                HAVING id = MAX(id)
            ) GROUP BY status
            """,
            (execution_id,),
        ).fetchall()
        for r in rows:
            counts[str(r["status"])] = int(r["cnt"])
    return counts


def add_to_suppression_list(
    phone_number: str,
    reason: str = "STOP",
    source: str = "webhook",
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    init_db(db_path)
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO suppression_list (phone_number, reason, source, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(phone_number) DO UPDATE SET
                reason=excluded.reason,
                source=excluded.source,
                created_at=excluded.created_at
            """,
            (phone_number.strip(), reason, source, now),
        )


def is_suppressed(phone_number: str, db_path: Path = DEFAULT_DB_PATH) -> bool:
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT phone_number FROM suppression_list WHERE phone_number = ?",
            (phone_number.strip(),),
        ).fetchone()
        return row is not None


def list_suppressed(db_path: Path = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    init_db(db_path)
    with get_connection(db_path) as conn:
        rows = conn.execute("SELECT * FROM suppression_list ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]


def remove_from_suppression_list(phone_number: str, db_path: Path = DEFAULT_DB_PATH) -> None:
    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM suppression_list WHERE phone_number = ?", (phone_number.strip(),))


def record_outbound_messages_batch(
    rows: list[tuple[str, str, str, str, str, str, str, str, int, str]],
    db_path: Path = DEFAULT_DB_PATH,
) -> int:
    """Batch-insert outbound messages in a single SQLite transaction."""
    init_db(db_path)
    now = datetime.now().isoformat(timespec="seconds")
    payload = [(*r, now) for r in rows]
    with get_connection(db_path) as conn:
        cur = conn.executemany(
            """
            INSERT OR IGNORE INTO outbound_messages (
                execution_id, campaign_id, recipient_id, phone_number, message,
                status, provider, message_id, simulated, idempotency_key, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            payload,
        )
        return cur.rowcount


def record_validation_result(summary: dict[str, Any], dataset_folder: str, db_path: Path = DEFAULT_DB_PATH) -> None:
    init_db(db_path)
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO validation_results (
                execution_id, campaign_id, dataset_folder, overall_status,
                total_expected, total_received, matched, missing, duplicates,
                incorrect_recipients, content_mismatches, summary_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                summary.get("execution_id", ""),
                summary.get("campaign_id", ""),
                dataset_folder,
                summary.get("overall_status", "FAIL"),
                int(summary.get("total_expected_messages", 0)),
                int(summary.get("total_received_messages", 0)),
                int(summary.get("matched_messages", 0)),
                int(summary.get("missing_messages", 0)),
                int(summary.get("duplicate_messages", 0)),
                int(summary.get("incorrect_recipients", 0)),
                int(summary.get("content_mismatches", 0)),
                json.dumps(summary, ensure_ascii=False),
                now,
            ),
        )


def migrate_json_to_sqlite(
    campaigns_json_path: Path,
    processed_json_path: Path,
    db_path: Path = DEFAULT_DB_PATH,
) -> dict[str, int]:
    """One-time safe migration from legacy JSON files to SQLite with .bak backups."""
    init_db(db_path)
    migrated = {"campaigns": 0, "executions": 0, "outbound_messages": 0}

    if campaigns_json_path.exists():
        backup = campaigns_json_path.with_suffix(".json.bak")
        if not backup.exists():
            shutil.copy2(campaigns_json_path, backup)
        data = json.loads(campaigns_json_path.read_text(encoding="utf-8"))
        for cid, camp in data.items():
            camp_copy = dict(camp)
            camp_copy.setdefault("campaign_id", cid)
            upsert_campaign(camp_copy, db_path=db_path)
            migrated["campaigns"] += 1
            for exe in camp.get("executions", []):
                eid = exe.get("execution_id", "")
                folder = exe.get("dataset_folder", "")
                record_execution(
                    execution_id=eid,
                    campaign_id=cid,
                    dataset_folder=folder,
                    mode=exe.get("mode", "simulation"),
                    simulated=bool(exe.get("simulated", True)),
                    status="EXPORTED",
                    idempotency_key=f"exec:{eid}",
                    db_path=db_path,
                )
                migrated["executions"] += 1
                for msg in exe.get("outbound_records", []):
                    inserted = record_outbound_message(
                        execution_id=eid,
                        campaign_id=cid,
                        recipient_id=msg.get("recipient_id", ""),
                        phone_number=msg.get("phone_number", ""),
                        message=msg.get("message", ""),
                        status=msg.get("status", "SIMULATED_SENT"),
                        provider=msg.get("provider", "local_mock_gateway"),
                        message_id=msg.get("message_id", ""),
                        simulated=bool(msg.get("simulated", True)),
                        idempotency_key=f"out:{eid}:{msg.get('recipient_id', '')}",
                        db_path=db_path,
                    )
                    if inserted:
                        migrated["outbound_messages"] += 1

    if processed_json_path.exists():
        backup = processed_json_path.with_suffix(".json.bak")
        if not backup.exists():
            shutil.copy2(processed_json_path, backup)
        proc_data = json.loads(processed_json_path.read_text(encoding="utf-8"))
        for folder_name, info in proc_data.get("processed", {}).items():
            mark_execution_processed(
                folder_name=folder_name,
                execution_id=info.get("execution_id", f"EXE-{folder_name}"),
                campaign_id=info.get("campaign_id", ""),
                trigger_mode=info.get("trigger_mode", "migrated"),
                db_path=db_path,
            )

    return migrated
