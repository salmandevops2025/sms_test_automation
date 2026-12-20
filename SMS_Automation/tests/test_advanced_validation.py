"""Phase 5: Stronger Validation Logic Tests (TC021 - TC028 + Hypothesis Property Tests)."""

from __future__ import annotations

from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from integrations.storage import EXPECTED_CSV_COLUMNS, RECEIVED_CSV_COLUMNS, atomic_write_csv, atomic_write_json
from integrations.text_matching import (
    NormalizationConfig,
    NoOpSemanticChecker,
    check_schedule_timing,
    classify_mismatch,
)
from integrations.validator import validate_campaign_folder


def _build_ds(tmp_path: Path, exp_msg: str, rec_msg: str, extra_meta: dict | None = None) -> Path:
    cdir = tmp_path / "adv_campaign"
    cdir.mkdir(parents=True, exist_ok=True)
    atomic_write_csv(
        cdir / "expected_sms.csv",
        EXPECTED_CSV_COLUMNS,
        [{"campaign_id": "CMP-ADV", "execution_id": "EXE-ADV-1", "recipient_id": "REC-001", "phone_number": "+919876543210", "expected_message": exp_msg}],
    )
    atomic_write_csv(
        cdir / "received_sms.csv",
        RECEIVED_CSV_COLUMNS,
        [{"campaign_id": "CMP-ADV", "execution_id": "EXE-ADV-1", "recipient_id": "REC-001", "phone_number": "+919876543210", "received_message": rec_msg, "received_timestamp": "2026-12-19T10:00:00", "message_id": "SIM-1"}],
    )
    meta = {
        "campaign_id": "CMP-ADV",
        "execution_id": "EXE-ADV-1",
        "campaign_name": "Advanced Validation",
        "execution_timestamp": "2026-12-19T10:00:00",
        "test_mode": "simulation",
        "simulated": True,
        "expected_recipient_count": 1,
    }
    if extra_meta:
        meta.update(extra_meta)
    atomic_write_json(cdir / "metadata.json", meta)
    return cdir


def test_tc021_configurable_normalization_whitespace_quotes_case_unicode(tmp_path: Path):
    exp = "Hi Salman, 'your' appointment is scheduled for January 20 at 10 AM."
    rec = "hi   Salman,  \u2018your\u2019 appointment is scheduled for January 20 at 10 am. "
    cdir = _build_ds(tmp_path, exp, rec)

    # Strict fails
    assert validate_campaign_folder(cdir).overall_status == "FAIL"

    # Normalized passes
    cfg = NormalizationConfig(collapse_whitespace=True, normalize_smart_quotes=True, case_insensitive=True, unicode_form="NFKC")
    summary = validate_campaign_folder(cdir, normalization_config=cfg)
    assert summary.overall_status == "PASS"
    assert summary.normalization_rules["normalize_smart_quotes"] is True


def test_tc022_fuzzy_near_miss_vs_total_mismatch():
    exp = "Hi Salman, your appointment is scheduled for January 20 at 10 AM."
    near = "Hi Salman, your appointment is scheduled for January 21 at 10 AM."
    total = "Completely unrelated promotional offer click here now!"

    near_res = classify_mismatch(exp, near, near_miss_threshold=0.80)
    total_res = classify_mismatch(exp, total, near_miss_threshold=0.80)
    assert near_res["classification"] == "near_miss"
    assert near_res["edit_distance"] == 1
    assert total_res["classification"] == "total_mismatch"


def test_tc023_optional_llm_semantic_checker_disabled_by_default(monkeypatch):
    monkeypatch.delenv("LLM_SEMANTIC_ENABLED", raising=False)
    checker = NoOpSemanticChecker()
    assert checker.enabled is False
    ok, msg = checker.is_semantically_equivalent("Hi", "Hello")
    assert ok is False and "disabled" in msg.lower()


def test_tc024_schedule_timing_tolerance_pass_and_fail(tmp_path: Path):
    msg = "Hi Salman, your appointment is scheduled for January 20 at 10 AM."
    cdir_ok = _build_ds(tmp_path / "ok", msg, msg, {"scheduled_time": "2026-12-19T10:00:00", "execution_timestamp": "2026-12-19T10:00:30"})
    assert validate_campaign_folder(cdir_ok, schedule_tolerance_seconds=60).overall_status == "PASS"

    cdir_late = _build_ds(tmp_path / "late", msg, msg, {"scheduled_time": "2026-12-19T10:00:00", "execution_timestamp": "2026-12-19T10:05:00"})
    res_late = validate_campaign_folder(cdir_late, schedule_tolerance_seconds=60)
    assert res_late.overall_status == "FAIL"
    assert res_late.timing_violations == 1


def test_tc025_timezone_ist_and_utc_comparison():
    # 10:00:00+05:30 (IST) == 04:30:00+00:00 (UTC)
    within, delta, _ = check_schedule_timing("2026-12-19T10:00:00+05:30", "2026-12-19T04:30:10+00:00", tolerance_seconds=30)
    assert within is True
    assert abs(delta - 10.0) < 0.01


def test_tc026_timezone_us_dst_spring_forward_transition():
    # America/New_York spring-forward on 2026-03-08: 01:59 EST (-05:00) -> 03:00 EDT (-04:00) is 1 minute apart!
    within, delta, _ = check_schedule_timing("2026-03-08T01:59:00-05:00", "2026-03-08T03:00:00-04:00", tolerance_seconds=60)
    assert within is True
    assert abs(delta - 60.0) < 0.01


def test_tc027_timezone_us_dst_fall_back_transition():
    # America/New_York fall-back on 2026-11-01: 01:30 EDT (-04:00) -> 01:30 EST (-05:00) is 3600s apart!
    within, delta, _ = check_schedule_timing("2026-11-01T01:30:00-04:00", "2026-11-01T01:30:00-05:00", tolerance_seconds=60)
    assert within is False
    assert abs(delta - 3600.0) < 0.01


@given(
    name=st.text(alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\r\n\x00"), min_size=1, max_size=40),
    date_str=st.text(alphabet=st.characters(whitelist_categories=("L", "N", "Zs")), min_size=1, max_size=25),
    time_str=st.text(alphabet=st.characters(whitelist_categories=("L", "N", "Zs"), whitelist_characters=":"), min_size=1, max_size=15),
)
@settings(max_examples=25, deadline=None)
def test_tc028_hypothesis_random_personalization_and_validation(tmp_path_factory, name: str, date_str: str, time_str: str):
    tmp_dir = tmp_path_factory.mktemp("hyp")
    msg = f"Hi {name}, your appointment is scheduled for {date_str} at {time_str}."
    cdir = _build_ds(tmp_dir, msg, msg)
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "PASS"
    assert summary.matched_messages == 1
