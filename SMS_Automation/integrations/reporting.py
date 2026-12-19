"""Phase 6: Phone Masking, Character Diff Highlighting, Trend Dashboard, and Optional Alert Hook."""

from __future__ import annotations

import html
import json
import os
import re
import smtplib
from difflib import SequenceMatcher
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import requests

from integrations.db import DEFAULT_DB_PATH, get_connection, init_db

PHONE_RE = re.compile(r"(\+?\d[\d\s-]{6,}\d)")


def mask_phone_number(phone: str) -> str:
    """Mask phone numbers for reports and logs, keeping country prefix and last 4 digits (e.g. +91XXXXXX1234)."""
    cleaned = phone.strip()
    if not cleaned:
        return ""
    if "X" in cleaned:
        return cleaned
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) <= 4:
        return "X" * len(digits)
    if cleaned.startswith("+") and len(digits) > 6:
        cc_len = 1 if (digits.startswith("1") and len(digits) == 11) else (2 if len(digits) >= 11 else 1)
        prefix = "+" + digits[:cc_len]
        masked_mid = "X" * (len(digits) - cc_len - 4)
        return f"{prefix}{masked_mid}{digits[-4:]}"
    return ("X" * (len(digits) - 4)) + digits[-4:]


def mask_phones_in_text(text: str) -> str:
    """Replace any phone-like numbers inside a text string with masked versions."""
    return PHONE_RE.sub(lambda m: mask_phone_number(m.group(1)), text)


def highlight_char_diff(expected: str, received: str) -> tuple[str, str]:
    """
    Return (plain_diff, html_diff) highlighting exact character-level changes
    between expected and received strings.
    """
    sm = SequenceMatcher(None, expected, received)
    plain_parts: list[str] = []
    html_parts: list[str] = []

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        exp_seg = expected[i1:i2]
        rec_seg = received[j1:j2]
        if tag == "equal":
            plain_parts.append(exp_seg)
            html_parts.append(html.escape(exp_seg))
        elif tag == "delete":
            plain_parts.append(f"[-{exp_seg}-]")
            html_parts.append(f"<del style='background:#fee2e2;color:#991b1b;'>{html.escape(exp_seg)}</del>")
        elif tag == "insert":
            plain_parts.append(f"[+{rec_seg}+]")
            html_parts.append(f"<ins style='background:#dcfce7;color:#166534;'>{html.escape(rec_seg)}</ins>")
        elif tag == "replace":
            plain_parts.append(f"[-{exp_seg}-][+{rec_seg}+]")
            html_parts.append(
                f"<del style='background:#fee2e2;color:#991b1b;'>{html.escape(exp_seg)}</del>"
                f"<ins style='background:#dcfce7;color:#166534;'>{html.escape(rec_seg)}</ins>"
            )

    return "".join(plain_parts), "".join(html_parts)


def generate_trend_dashboard(
    output_path: Path,
    db_path: Path = DEFAULT_DB_PATH,
) -> Path:
    """Generate a static HTML trend dashboard from SQLite validation_results."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT execution_id, campaign_id, dataset_folder, overall_status,
                   total_expected, total_received, matched, missing, duplicates,
                   incorrect_recipients, content_mismatches, created_at
            FROM validation_results
            ORDER BY id DESC
            LIMIT 100
            """
        ).fetchall()

    total_runs = len(rows)
    pass_runs = sum(1 for r in rows if r["overall_status"] == "PASS")
    pass_rate = round((pass_runs / total_runs) * 100, 1) if total_runs else 0.0

    table_rows = []
    for r in rows:
        badge_color = "#166534" if r["overall_status"] == "PASS" else "#991b1b"
        table_rows.append(
            f"<tr>"
            f"<td>{html.escape(str(r['created_at']))}</td>"
            f"<td>{html.escape(str(r['campaign_id']))}</td>"
            f"<td><code>{html.escape(str(r['execution_id']))}</code></td>"
            f"<td style='color:{badge_color};font-weight:bold;'>{html.escape(str(r['overall_status']))}</td>"
            f"<td>{r['matched']}/{r['total_expected']}</td>"
            f"<td>{r['missing']}</td>"
            f"<td>{r['duplicates']}</td>"
            f"<td>{r['incorrect_recipients']}</td>"
            f"<td>{r['content_mismatches']}</td>"
            f"<td><a href='{html.escape(str(r['dataset_folder']))}/test_report.html'>Report</a></td>"
            f"</tr>"
        )

    html_doc = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8" />
  <title>SMS Campaign Validation Trend Dashboard</title>
  <style>
    body {{ font-family: Segoe UI, Arial, sans-serif; max-width: 1100px; margin: 24px auto; padding: 0 16px; color: #1f2937; }}
    .kpi {{ display: flex; gap: 16px; margin-bottom: 20px; }}
    .card {{ flex: 1; border: 1px solid #d1d5db; border-radius: 8px; padding: 14px; background: #f9fafb; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
    th, td {{ border: 1px solid #e5e7eb; padding: 8px; text-align: left; }}
    th {{ background: #f3f4f6; }}
  </style>
</head>
<body>
  <h1>SMS Campaign Validation Trend Dashboard</h1>
  <div class="kpi">
    <div class="card"><b>Total Executions</b><br><span style="font-size:24px;">{total_runs}</span></div>
    <div class="card"><b>Passed Runs</b><br><span style="font-size:24px;">{pass_runs}</span></div>
    <div class="card"><b>Pass Rate</b><br><span style="font-size:24px;">{pass_rate}%</span></div>
  </div>
  <table>
    <thead>
      <tr>
        <th>Timestamp</th><th>Campaign</th><th>Execution ID</th><th>Status</th>
        <th>Matched</th><th>Missing</th><th>Duplicates</th><th>Incorrect Recip</th><th>Content Mismatch</th><th>HTML Report</th>
      </tr>
    </thead>
    <tbody>
      {"".join(table_rows) or "<tr><td colspan='10'>No executions recorded yet.</td></tr>"}
    </tbody>
  </table>
</body>
</html>"""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_doc, encoding="utf-8")
    return output_path


def send_failure_alert(summary: dict[str, Any]) -> tuple[bool, str]:
    """
    Optional failure notification hook (Slack webhook or SMTP email).
    Disabled by default; requires ALERTS_ENABLED=true and ALERTS_APPROVED=true.
    """
    if os.getenv("ALERTS_ENABLED", "false").lower() != "true" or os.getenv("ALERTS_APPROVED", "false").lower() != "true":
        return False, "Alerts disabled (ALERTS_ENABLED / ALERTS_APPROVED not true)."

    slack_url = os.getenv("ALERT_SLACK_WEBHOOK_URL", "").strip()
    if slack_url:
        text = (
            f"SMS Campaign FAILED: {summary.get('campaign_id')} "
            f"(Execution {summary.get('execution_id')}): "
            f"{summary.get('fail_count')} failures."
        )
        resp = requests.post(slack_url, json={"text": text}, timeout=10)
        resp.raise_for_status()
        return True, "Slack alert sent"

    smtp_host = os.getenv("ALERT_SMTP_HOST", "").strip()
    smtp_to = os.getenv("ALERT_SMTP_TO", "").strip()
    if smtp_host and smtp_to:
        msg = EmailMessage()
        msg["Subject"] = f"SMS Campaign FAILED: {summary.get('campaign_id')}"
        msg["From"] = os.getenv("ALERT_SMTP_FROM", "sms-automation@localhost")
        msg["To"] = smtp_to
        msg.set_content(json.dumps(summary, indent=2))
        with smtplib.SMTP(smtp_host, int(os.getenv("ALERT_SMTP_PORT", "587")), timeout=10) as s:
            s.send_message(msg)
        return True, "SMTP alert sent"

    return False, "No Slack webhook or SMTP host configured."
