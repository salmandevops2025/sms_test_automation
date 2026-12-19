"""Pytest configuration and pytest-html report customization."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--campaign-dir",
        action="store",
        default="",
        help="Path to the campaign input directory to validate.",
    )


@pytest.fixture
def campaign_dir(request: pytest.FixtureRequest) -> Path:
    val = request.config.getoption("--campaign-dir")
    if not val:
        pytest.skip("--campaign-dir not provided")
    return Path(val).resolve()


def pytest_html_results_summary(prefix, summary, postfix, session) -> None:
    cdir_val = session.config.getoption("--campaign-dir")
    if not cdir_val:
        return
    cdir = Path(cdir_val).resolve()
    summary_json = BASE_DIR / "reports" / cdir.name / "validation_summary.json"
    if not summary_json.exists():
        return
    data = json.loads(summary_json.read_text(encoding="utf-8"))
    if data.get("simulated", True):
        prefix.append(
            "<div style='background:#fef3c7;border:2px solid #d97706;color:#92400e;"
            "padding:10px 14px;margin-bottom:10px;border-radius:6px;font-weight:bold;'>"
            "SIMULATED DATA, no real delivery occurred</div>"
        )
    enc = data.get("encoding_summary", {})
    dlr = data.get("delivery_status_summary", {})
    norm = data.get("normalization_rules", {})
    prefix.extend(
        [
            f"<p><b>Campaign ID:</b> {data.get('campaign_id')} | <b>Execution ID:</b> {data.get('execution_id')} | "
            f"<b>Content Match Status:</b> {data.get('overall_status')}</p>",
            f"<p><b>Expected:</b> {data.get('total_expected_messages')} | "
            f"<b>Received:</b> {data.get('total_received_messages')} | "
            f"<b>Matched:</b> {data.get('matched_messages')} | "
            f"<b>Missing:</b> {data.get('missing_messages')} | "
            f"<b>Duplicates:</b> {data.get('duplicate_messages')} | "
            f"<b>Incorrect Recipients:</b> {data.get('incorrect_recipients')} | "
            f"<b>Content Mismatches:</b> {data.get('content_mismatches')} | "
            f"<b>Suppressed (Opt-Out):</b> {data.get('suppressed_count', 0)} | "
            f"<b>PASS:</b> {data.get('pass_count')} | <b>FAIL:</b> {data.get('fail_count')}</p>",
            f"<p><b>Encoding &amp; Segmentation:</b> GSM-7={enc.get('gsm7_messages', 0)}, "
            f"UCS-2={enc.get('ucs2_messages', 0)}, Max Segments={enc.get('max_segments', 0)}, "
            f"Multipart={enc.get('multipart_messages', 0)}</p>",
            f"<p><b>Delivery Status (DLR, independent of content):</b> {json.dumps(dlr) if dlr else 'N/A'}</p>",
            f"<p><b>Normalization Rules:</b> {json.dumps(norm) if norm else 'Default (strict)'}</p>",
            f"<p><b>Execution Timestamp:</b> {data.get('execution_timestamp')}</p>",
        ]
    )
    diffs = [f"<div style='margin:6px 0;padding:6px;border:1px solid #fecaca;background:#fff1f2;'><b>{f.get('recipient_id')} ({f.get('phone_number')}):</b> {f.get('diff_html')}</div>" for f in data.get("failures", []) if f.get("diff_html")]
    if diffs:
        prefix.append("<div><b>Character-Level Diffs:</b>" + "".join(diffs) + "</div>")
