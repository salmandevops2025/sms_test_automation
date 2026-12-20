"""Phase 3: Android Emulator & ADB SMS Receiver Tests."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from integrations.sms_receiver import AndroidADBSMSReceiver, find_adb_executable, parse_adb_sms_rows
from integrations.storage import create_campaign_input_dataset
from integrations.validator import validate_campaign_folder


def _get_running_emulator() -> str | None:
    adb = find_adb_executable()
    if not adb:
        return None
    proc = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=5, check=False)
    for line in proc.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device" and parts[0].startswith("emulator-"):
            return parts[0]
    return None


def test_android_receiver_requires_authorization(monkeypatch):
    monkeypatch.setenv("ANDROID_SMS_CAPTURE_AUTHORIZED", "false")
    rx = AndroidADBSMSReceiver(device_serial="emulator-5554")
    with pytest.raises(PermissionError, match="not authorized"):
        rx.fetch_received_sms("CMP-1", "EXE-1")


def test_android_receiver_device_type_labeling(monkeypatch):
    monkeypatch.setenv("ANDROID_SMS_CAPTURE_AUTHORIZED", "true")
    emu = AndroidADBSMSReceiver(device_serial="emulator-5554")
    phys = AndroidADBSMSReceiver(device_serial="R58N123ABC")
    assert emu.device_type == "emulator"
    assert phys.device_type == "physical_device"


def test_parse_adb_sms_rows_with_commas_in_body():
    sample_stdout = (
        "Row: 0 _id=12, address=+15550101001, "
        "body=Hi Salman, your appointment is scheduled for January 20 at 10 AM., date=1734600000000\n"
    )
    rows = parse_adb_sms_rows(sample_stdout, campaign_id="CMP-1001", execution_id="EXE-1", device_type="emulator")
    assert len(rows) == 1
    assert rows[0]["phone_number"] == "+15550101001"
    assert rows[0]["received_message"] == "Hi Salman, your appointment is scheduled for January 20 at 10 AM."
    assert rows[0]["message_id"] == "ADB-12"
    assert rows[0]["capture_source"] == "emulator"


@pytest.mark.xfail(
    reason="Documented known issue: Android API 36 medium_phone headless emulator returns OK to `adb emu sms send` but `content://sms/inbox` does not persist SMS / times out without interactive Messages app setup.",
    strict=False,
)
def test_emulator_send_and_capture_pipeline(tmp_path: Path, monkeypatch):
    emu_serial = _get_running_emulator()
    if not emu_serial:
        pytest.skip("No running Android emulator attached")

    monkeypatch.setenv("ANDROID_SMS_CAPTURE_AUTHORIZED", "true")
    rx = AndroidADBSMSReceiver(device_serial=emu_serial)
    msg = "Hi Salman, your appointment is scheduled for January 20 at 10 AM."
    rx.send_emulator_sms("+15550101001", msg)
    matching = []
    for _ in range(10):
        captured = rx.fetch_received_sms("CMP-EMU", "EXE-EMU-1")
        matching = [r for r in captured if r["received_message"] == msg]
        if matching:
            break
        __import__("time").sleep(1)
    assert matching
    matching[0]["recipient_id"] = "REC-001"

    cdir = create_campaign_input_dataset(
        input_root=tmp_path / "input",
        campaign_id="CMP-EMU",
        campaign_name="Emulator E2E",
        test_mode="emulator",
        expected_rows=[
            {
                "campaign_id": "CMP-EMU",
                "execution_id": "EXE-EMU-1",
                "recipient_id": "REC-001",
                "phone_number": "+15550101001",
                "expected_message": msg,
            }
        ],
        received_rows=[matching[0]],
        execution_id="EXE-EMU-1",
        simulated=False,
        extra_metadata={"capture_source": rx.device_type},
    )
    summary = validate_campaign_folder(cdir)
    assert summary.overall_status == "PASS"
