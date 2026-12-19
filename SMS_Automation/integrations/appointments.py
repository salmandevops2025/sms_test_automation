"""Phase 8: Multi-Step Appointment State Machine, Idempotent Step Runner, and Two-Way Reply Handler."""

from __future__ import annotations

import re
import string
from datetime import datetime
from pathlib import Path
from typing import Any

from integrations.db import DEFAULT_DB_PATH, add_to_suppression_list, get_connection, init_db

VALID_STATES = {"SCHEDULED", "CONFIRMED", "RESCHEDULED", "CANCELLED"}
ALLOWED_TRANSITIONS = {
    "SCHEDULED": {"CONFIRMED", "RESCHEDULED", "CANCELLED"},
    "RESCHEDULED": {"CONFIRMED", "RESCHEDULED", "CANCELLED"},
    "CONFIRMED": {"RESCHEDULED", "CANCELLED"},
    "CANCELLED": set(),  # Terminal state: CANCELLED cannot become CONFIRMED or anything else
}

STOP_KEYWORDS = {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT"}


def upsert_appointment(
    campaign_id: str,
    recipient_id: str,
    phone_number: str,
    appointment_date: str,
    appointment_time: str,
    status: str = "SCHEDULED",
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    init_db(db_path)
    if status not in VALID_STATES:
        raise ValueError(f"Invalid appointment state: {status}")
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO appointments (
                campaign_id, recipient_id, phone_number, appointment_date, appointment_time, status, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(campaign_id, recipient_id) DO UPDATE SET
                phone_number=excluded.phone_number,
                appointment_date=excluded.appointment_date,
                appointment_time=excluded.appointment_time,
                status=excluded.status,
                updated_at=excluded.updated_at
            """,
            (campaign_id, recipient_id, phone_number, appointment_date, appointment_time, status, now),
        )


def get_appointment(campaign_id: str, recipient_id: str, db_path: Path = DEFAULT_DB_PATH) -> dict[str, Any] | None:
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM appointments WHERE campaign_id = ? AND recipient_id = ?",
            (campaign_id, recipient_id),
        ).fetchone()
        return dict(row) if row else None


def transition_appointment_state(
    campaign_id: str,
    recipient_id: str,
    new_status: str,
    new_date: str | None = None,
    new_time: str | None = None,
    db_path: Path = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Enforce valid state transitions (e.g. CANCELLED cannot become CONFIRMED)."""
    init_db(db_path)
    current = get_appointment(campaign_id, recipient_id, db_path=db_path)
    if not current:
        raise KeyError(f"Appointment not found for {campaign_id}/{recipient_id}")
    old_status = current["status"]
    if new_status not in ALLOWED_TRANSITIONS.get(old_status, set()):
        raise ValueError(f"Invalid state transition: {old_status} cannot become {new_status}")

    upd_date = new_date if new_date is not None else current["appointment_date"]
    upd_time = new_time if new_time is not None else current["appointment_time"]
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE appointments
            SET status = ?, appointment_date = ?, appointment_time = ?, updated_at = ?
            WHERE campaign_id = ? AND recipient_id = ?
            """,
            (new_status, upd_date, upd_time, now, campaign_id, recipient_id),
        )
    return get_appointment(campaign_id, recipient_id, db_path=db_path) or {}


def claim_campaign_step(
    campaign_id: str,
    step_name: str,
    execution_id: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> bool:
    """Idempotently claim a multi-step campaign execution. Returns False if already executed."""
    init_db(db_path)
    key = f"step:{campaign_id}:{step_name}"
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO campaign_step_runs (idempotency_key, campaign_id, step_name, execution_id, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (key, campaign_id, step_name, execution_id, now),
        )
        return cur.rowcount > 0


def normalize_reply_token(body: str) -> str:
    """Normalize reply text: strip whitespace/punctuation and uppercase."""
    cleaned = body.strip().strip(string.punctuation + " \t\r\n")
    cleaned = re.sub(r"\s+", " ", cleaned).upper()
    return cleaned


def handle_inbound_reply(
    phone_number: str,
    body: str,
    message_sid: str,
    campaign_id: str = "",
    db_path: Path = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """
    Process a two-way inbound reply:
    - Dedupe on MessageSid
    - STOP takes highest priority
    - C / CONFIRM -> CONFIRMED (enforcing state machine)
    - R / RESCHEDULE -> RESCHEDULED (enforcing state machine)
    - Unknown -> logged as UNRECOGNIZED
    - Auto-replies are logged only, never sent.
    """
    init_db(db_path)
    sid = message_sid.strip()
    if sid:
        with get_connection(db_path) as conn:
            existing = conn.execute("SELECT * FROM inbound_replies WHERE message_sid = ?", (sid,)).fetchone()
            if existing:
                return {"status": "duplicate_ignored", "message_sid": sid, "action": existing["normalized_action"]}

    token = normalize_reply_token(body)
    first_word = token.split(" ")[0] if token else ""
    now = datetime.now().isoformat(timespec="seconds")

    if token in STOP_KEYWORDS or first_word in STOP_KEYWORDS:
        action = "STOP"
        auto_reply = "LOG_ONLY: You have been opted out and will no longer receive SMS."
        add_to_suppression_list(phone_number, reason=first_word or "STOP", source="two_way_reply", db_path=db_path)
    elif token in {"C", "CONFIRM", "YES"}:
        action = "CONFIRM"
        auto_reply = "LOG_ONLY: Thank you, your appointment is confirmed."
        _apply_reply_transition(phone_number, campaign_id, "CONFIRMED", db_path=db_path)
    elif token in {"R", "RESCHEDULE"}:
        action = "RESCHEDULE"
        auto_reply = "LOG_ONLY: Reschedule request noted. Our clinic will contact you."
        _apply_reply_transition(phone_number, campaign_id, "RESCHEDULED", db_path=db_path)
    else:
        action = "UNRECOGNIZED"
        auto_reply = "LOG_ONLY: Unrecognized reply. Reply C to confirm, R to reschedule, or STOP to opt out."

    if sid:
        with get_connection(db_path) as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO inbound_replies (
                    message_sid, phone_number, raw_body, normalized_action, auto_reply_logged, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (sid, phone_number.strip(), body, action, auto_reply, now),
            )

    return {"status": "processed", "message_sid": sid, "action": action, "auto_reply_logged": auto_reply}


def _apply_reply_transition(phone_number: str, campaign_id: str, target_state: str, db_path: Path) -> None:
    with get_connection(db_path) as conn:
        if campaign_id:
            rows = conn.execute(
                "SELECT campaign_id, recipient_id FROM appointments WHERE phone_number = ? AND campaign_id = ?",
                (phone_number.strip(), campaign_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT campaign_id, recipient_id FROM appointments WHERE phone_number = ?",
                (phone_number.strip(),),
            ).fetchall()
    for r in rows:
        transition_appointment_state(r["campaign_id"], r["recipient_id"], target_state, db_path=db_path)
