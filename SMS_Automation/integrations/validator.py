"""Core SMS Campaign Comparison & Validation Engine."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from integrations.india_compliance import analyze_sms_encoding
from integrations.reporting import highlight_char_diff, mask_phone_number, mask_phones_in_text
from integrations.storage import (
    EXPECTED_CSV_COLUMNS,
    RECEIVED_CSV_COLUMNS,
    validate_csv_structure,
    validate_metadata,
)
from integrations.text_matching import (
    NormalizationConfig,
    check_schedule_timing,
    classify_mismatch,
    normalize_text,
)

DATE_RE = re.compile(r"scheduled for (.+?) at ", re.IGNORECASE)
TIME_RE = re.compile(r" at ([^.]+)\.", re.IGNORECASE)


@dataclass
class FailureDetail:
    recipient_id: str
    phone_number: str
    expected: str
    received: str
    result: str
    reason: str
    diff_text: str = ""
    diff_html: str = ""


@dataclass
class ValidationSummary:
    campaign_id: str
    execution_id: str
    campaign_name: str
    total_expected_messages: int
    total_received_messages: int
    matched_messages: int
    missing_messages: int
    duplicate_messages: int
    incorrect_recipients: int
    content_mismatches: int
    pass_count: int
    fail_count: int
    execution_timestamp: str
    overall_status: str
    simulated: bool = True
    latency_violations: int = 0
    order_violations: int = 0
    suppressed_count: int = 0
    encoding_summary: dict[str, Any] = field(default_factory=dict)
    delivery_status_summary: dict[str, int] = field(default_factory=dict)
    normalization_rules: dict[str, Any] = field(default_factory=dict)
    timing_violations: int = 0
    failures: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _explain_content_mismatch(expected_msg: str, received_msg: str) -> str:
    if not received_msg.strip():
        return "Empty received message."
    if "\ufffd" in received_msg or "\xc3\xa9" in received_msg:
        return "Encoding corruption detected in received message."
    if len(received_msg) < len(expected_msg) and expected_msg.startswith(received_msg):
        return f"Message truncated (expected {len(expected_msg)} chars, got {len(received_msg)} chars)."
    exp_date = DATE_RE.search(expected_msg)
    rec_date = DATE_RE.search(received_msg)
    if exp_date and rec_date and exp_date.group(1) != rec_date.group(1):
        return f"Appointment date mismatch (expected '{exp_date.group(1)}', got '{rec_date.group(1)}')."
    exp_time = TIME_RE.search(expected_msg)
    rec_time = TIME_RE.search(received_msg)
    if exp_time and rec_time and exp_time.group(1) != rec_time.group(1):
        return f"Appointment time mismatch (expected '{exp_time.group(1)}', got '{rec_time.group(1)}')."
    exp_name = expected_msg.split(",")[0] if "," in expected_msg else ""
    rec_name = received_msg.split(",")[0] if "," in received_msg else ""
    if exp_name != rec_name:
        return "Personalization / recipient name mismatch."
    return "SMS content mismatch."


def validate_campaign_folder(
    campaign_dir: Path,
    strict_order: bool | None = None,
    max_delivery_delay_ms: int | None = None,
    delivery_status_summary: dict[str, int] | None = None,
    normalization_config: NormalizationConfig | None = None,
    near_miss_threshold: float = 0.80,
    schedule_tolerance_seconds: int | None = None,
) -> ValidationSummary:
    """Validate a campaign dataset directory and produce a structured ValidationSummary."""
    expected_path = campaign_dir / "expected_sms.csv"
    received_path = campaign_dir / "received_sms.csv"
    metadata_path = campaign_dir / "metadata.json"

    ok_meta, msg_meta, meta = validate_metadata(metadata_path)
    if not ok_meta:
        raise ValueError(f"Invalid metadata: {msg_meta}")

    ok_exp, msg_exp, exp_rows = validate_csv_structure(expected_path, EXPECTED_CSV_COLUMNS)
    if not ok_exp:
        raise ValueError(f"Invalid expected_sms.csv: {msg_exp}")

    ok_rec, msg_rec, rec_rows = validate_csv_structure(received_path, RECEIVED_CSV_COLUMNS)
    if not ok_rec:
        raise ValueError(f"Invalid received_sms.csv: {msg_rec}")

    campaign_id = str(meta.get("campaign_id", "")).strip()
    execution_id = str(meta.get("execution_id", "")).strip()
    campaign_name = str(meta.get("campaign_name", "")).strip()
    is_simulated = bool(meta.get("simulated", meta.get("test_mode") == "simulation"))
    if strict_order is None:
        strict_order = bool(meta.get("strict_order", False))
    if max_delivery_delay_ms is None and meta.get("max_delivery_delay_ms") is not None:
        max_delivery_delay_ms = int(meta["max_delivery_delay_ms"])
    if normalization_config is None and isinstance(meta.get("normalization_rules"), dict):
        normalization_config = NormalizationConfig(**meta["normalization_rules"])
    norm_cfg = normalization_config or NormalizationConfig()
    if schedule_tolerance_seconds is None and meta.get("schedule_tolerance_seconds") is not None:
        schedule_tolerance_seconds = int(meta["schedule_tolerance_seconds"])
    now_str = datetime.now().isoformat(timespec="seconds")

    failures: list[FailureDetail] = []
    matched = 0
    missing = 0
    duplicates = 0
    incorrect_recipients = 0
    content_mismatches = 0
    latency_violations = 0
    order_violations = 0
    timing_violations = 0
    suppressed_rids = {str(r).strip() for r in meta.get("suppressed_recipients", [])}
    suppressed_count = 0
    gsm7_count = 0
    ucs2_count = 0
    max_segments = 0
    multipart_count = 0

    # Check duplicate recipient_ids in expected
    exp_rec_counts = Counter(r.get("recipient_id", "").strip() for r in exp_rows)
    for rid, cnt in exp_rec_counts.items():
        if cnt > 1:
            duplicates += cnt - 1
            failures.append(
                FailureDetail(
                    recipient_id=rid,
                    phone_number="",
                    expected="Unique recipient_id",
                    received=f"{cnt} rows with recipient_id={rid}",
                    result="FAIL",
                    reason=f"Duplicate recipient_id '{rid}' in expected_sms.csv.",
                )
            )

    # Index received rows by (campaign_id, execution_id, recipient_id)
    rec_by_key: dict[tuple[str, str, str], list[dict[str, str]]] = {}
    for r in rec_rows:
        key = (
            r.get("campaign_id", "").strip(),
            r.get("execution_id", "").strip(),
            r.get("recipient_id", "").strip(),
        )
        rec_by_key.setdefault(key, []).append(r)

    expected_keys: set[tuple[str, str, str]] = set()

    for exp in exp_rows:
        e_cid = exp.get("campaign_id", "").strip()
        e_eid = exp.get("execution_id", "").strip()
        e_rid = exp.get("recipient_id", "").strip()
        e_phone = exp.get("phone_number", "").strip()
        e_msg = exp.get("expected_message", "")

        enc = analyze_sms_encoding(e_msg)
        if enc.encoding == "GSM-7":
            gsm7_count += 1
        else:
            ucs2_count += 1
        max_segments = max(max_segments, enc.segments)
        if enc.is_multipart:
            multipart_count += 1

        if (
            e_rid in suppressed_rids
            or exp.get("suppressed", "").strip().lower() == "true"
            or exp.get("cancelled", "").strip().lower() == "true"
        ):
            suppressed_count += 1
            continue

        if not e_cid:
            failures.append(FailureDetail(e_rid, e_phone, e_msg, "", "FAIL", "Missing campaign_id in expected_sms.csv."))
            continue
        if e_cid != campaign_id:
            failures.append(
                FailureDetail(e_rid, e_phone, e_msg, "", "FAIL", f"Incorrect campaign_id '{e_cid}' (expected '{campaign_id}').")
            )
            continue
        if e_eid != execution_id:
            failures.append(
                FailureDetail(e_rid, e_phone, e_msg, "", "FAIL", f"Execution ID mismatch '{e_eid}' (expected '{execution_id}').")
            )
            continue
        if not e_rid:
            incorrect_recipients += 1
            failures.append(FailureDetail(e_rid, e_phone, e_msg, "", "FAIL", "Invalid or empty recipient_id."))
            continue

        key = (e_cid, e_eid, e_rid)
        expected_keys.add(key)
        matches = rec_by_key.get(key, [])

        if not matches:
            missing += 1
            failures.append(
                FailureDetail(e_rid, e_phone, e_msg, "<MISSING>", "FAIL", "Missing received SMS for recipient.")
            )
            continue

        if len(matches) > 1:
            duplicates += len(matches) - 1
            failures.append(
                FailureDetail(
                    e_rid,
                    e_phone,
                    e_msg,
                    matches[0].get("received_message", ""),
                    "FAIL",
                    f"Duplicate SMS received ({len(matches)} messages for recipient {e_rid}).",
                )
            )
            continue

        rec = matches[0]
        r_phone = rec.get("phone_number", "").strip()
        r_msg = rec.get("received_message", "")

        if r_phone != e_phone:
            incorrect_recipients += 1
            failures.append(
                FailureDetail(
                    e_rid,
                    r_phone,
                    f"{e_phone} | {e_msg}",
                    f"{r_phone} | {r_msg}",
                    "FAIL",
                    f"Phone number mismatch (expected '{e_phone}', got '{r_phone}').",
                )
            )
            continue

        norm_expected = normalize_text(e_msg, norm_cfg)
        norm_received = normalize_text(r_msg, norm_cfg)
        if norm_received != norm_expected:
            content_mismatches += 1
            fuzzy = classify_mismatch(norm_expected, norm_received, near_miss_threshold=near_miss_threshold)
            base_reason = _explain_content_mismatch(e_msg, r_msg)
            d_text, d_html = highlight_char_diff(e_msg, r_msg)
            failures.append(
                FailureDetail(
                    e_rid,
                    mask_phone_number(r_phone),
                    e_msg,
                    r_msg,
                    "FAIL",
                    f"{base_reason} [fuzzy={fuzzy['classification']}, similarity={fuzzy['similarity']}, edit_distance={fuzzy['edit_distance']}]",
                    diff_text=d_text,
                    diff_html=d_html,
                )
            )
            continue

        if max_delivery_delay_ms is not None and rec.get("delivery_latency_ms", "") != "":
            try:
                lat_ms = int(float(rec["delivery_latency_ms"]))
                if lat_ms > max_delivery_delay_ms:
                    latency_violations += 1
                    failures.append(
                        FailureDetail(
                            e_rid,
                            r_phone,
                            f"latency <= {max_delivery_delay_ms}ms",
                            f"latency = {lat_ms}ms",
                            "FAIL",
                            f"Delivery latency exceeded ({lat_ms}ms > {max_delivery_delay_ms}ms).",
                        )
                    )
                    continue
            except ValueError:
                pass

        matched += 1

    # Detect unexpected SMS records in received_sms.csv
    for key, rows in rec_by_key.items():
        if key not in expected_keys:
            for rec in rows:
                r_cid, r_eid, r_rid = key
                if not r_cid:
                    reason = "Missing campaign_id in received_sms.csv."
                elif r_cid != campaign_id:
                    reason = f"Incorrect campaign_id '{r_cid}' in received_sms.csv."
                elif r_eid != execution_id:
                    reason = f"Execution ID mismatch '{r_eid}' in received_sms.csv."
                else:
                    reason = f"Unexpected SMS for unknown recipient_id '{r_rid}'."
                incorrect_recipients += 1
                failures.append(
                    FailureDetail(
                        recipient_id=r_rid,
                        phone_number=rec.get("phone_number", ""),
                        expected="<NONE>",
                        received=rec.get("received_message", ""),
                        result="FAIL",
                        reason=reason,
                    )
                )

    if strict_order and len(exp_rows) > 1 and len(rec_rows) == len(exp_rows):
        exp_order = [r.get("recipient_id", "").strip() for r in exp_rows]
        rec_order = [r.get("recipient_id", "").strip() for r in rec_rows]
        if exp_order != rec_order:
            order_violations += 1
            failures.append(
                FailureDetail(
                    recipient_id="ORDER_CHECK",
                    phone_number="",
                    expected=",".join(exp_order),
                    received=",".join(rec_order),
                    result="FAIL",
                    reason="Out-of-order message delivery detected.",
                )
            )

    if schedule_tolerance_seconds is not None and meta.get("scheduled_time") and meta.get("execution_timestamp"):
        within, _, timing_msg = check_schedule_timing(
            str(meta["scheduled_time"]),
            str(meta["execution_timestamp"]),
            tolerance_seconds=schedule_tolerance_seconds,
            target_tz=str(meta.get("timezone", "UTC")),
        )
        if not within:
            timing_violations += 1
            failures.append(
                FailureDetail(
                    recipient_id="SCHEDULE_CHECK",
                    phone_number="",
                    expected=str(meta["scheduled_time"]),
                    received=str(meta["execution_timestamp"]),
                    result="FAIL",
                    reason=timing_msg,
                )
            )

    fail_count = len(failures)
    pass_count = matched
    active_expected = len(exp_rows) - suppressed_count
    overall_status = "PASS" if fail_count == 0 and matched == active_expected else "FAIL"

    masked_failures = []
    for f in failures:
        fd = asdict(f)
        fd["phone_number"] = mask_phone_number(fd.get("phone_number", ""))
        fd["expected"] = mask_phones_in_text(fd.get("expected", ""))
        fd["received"] = mask_phones_in_text(fd.get("received", ""))
        masked_failures.append(fd)

    return ValidationSummary(
        campaign_id=campaign_id,
        execution_id=execution_id,
        campaign_name=campaign_name,
        total_expected_messages=len(exp_rows),
        total_received_messages=len(rec_rows),
        matched_messages=matched,
        missing_messages=missing,
        duplicate_messages=duplicates,
        incorrect_recipients=incorrect_recipients,
        content_mismatches=content_mismatches,
        pass_count=pass_count,
        fail_count=fail_count,
        execution_timestamp=now_str,
        overall_status=overall_status,
        simulated=is_simulated,
        latency_violations=latency_violations,
        order_violations=order_violations,
        suppressed_count=suppressed_count,
        encoding_summary={
            "gsm7_messages": gsm7_count,
            "ucs2_messages": ucs2_count,
            "max_segments": max_segments,
            "multipart_messages": multipart_count,
        },
        delivery_status_summary=delivery_status_summary or {},
        normalization_rules=norm_cfg.to_dict(),
        timing_violations=timing_violations,
        failures=masked_failures,
    )
