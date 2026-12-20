"""Repeatable verification script: drops 2 campaign folders <2s apart and verifies Jenkins queues them without overlap."""

from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from integrations.storage import create_campaign_input_dataset


def main() -> int:
    token = (BASE_DIR / "config" / ".jenkins_token").read_text(encoding="utf-8").strip()
    s = requests.Session()
    s.auth = ("admin", token)

    folders: list[str] = []
    for idx in (1, 2):
        eid = f"EXE-SEQ-{int(time.time())}-{idx}"
        msg = "Hi Salman, your appointment is scheduled for January 20 at 10 AM."
        cdir = create_campaign_input_dataset(
            input_root=BASE_DIR / "input",
            campaign_id=f"CMP-SEQ-{idx}",
            campaign_name=f"Sequential Queue Test {idx}",
            test_mode="simulation",
            expected_rows=[{"campaign_id": f"CMP-SEQ-{idx}", "execution_id": eid, "recipient_id": "REC-001", "phone_number": "+919876543210", "expected_message": msg}],
            received_rows=[{"campaign_id": f"CMP-SEQ-{idx}", "execution_id": eid, "recipient_id": "REC-001", "phone_number": "+919876543210", "received_message": msg, "received_timestamp": "2026-12-20T17:36:00", "message_id": f"SIM-{idx}"}],
            execution_id=eid,
            simulated=True,
        )
        folders.append(cdir.name)
        time.sleep(1.05)

    print("Dropped folders:", folders)
    targets = set(folders)
    found: dict[str, dict] = {}
    for _ in range(120):
        j = s.get(
            "http://127.0.0.1:8080/job/sms-campaign-validation/api/json?tree=builds[number,result,building,duration,timestamp,actions[parameters[name,value],waitingDurationMillis]]",
            timeout=5,
        ).json()
        for b in j.get("builds", []):
            params = {p["name"]: p["value"] for a in b.get("actions", []) for p in (a.get("parameters") or [])}
            cdir = params.get("CAMPAIGN_DIR")
            if cdir in targets and not b.get("building"):
                q_wait = next((a["waitingDurationMillis"] for a in b.get("actions", []) if "waitingDurationMillis" in a), None)
                found[cdir] = {
                    "number": b["number"],
                    "result": b["result"],
                    "start": b["timestamp"],
                    "end": b["timestamp"] + b["duration"],
                    "dur_ms": b["duration"],
                    "queue_wait_ms": q_wait,
                }
        if len(found) == len(targets):
            break
        time.sleep(1)

    b1 = found[folders[0]]
    b2 = found[folders[1]]
    for cdir, info in [(folders[0], b1), (folders[1], b2)]:
        s_iso = datetime.fromtimestamp(info["start"] / 1000).isoformat(timespec="seconds")
        e_iso = datetime.fromtimestamp(info["end"] / 1000).isoformat(timespec="seconds")
        print(f"{cdir}: Build #{info['number']} result={info['result']} start={info['start']} ({s_iso}) end={info['end']} ({e_iso}) dur_ms={info['dur_ms']} queue_wait_ms={info['queue_wait_ms']}")

    ordered = sorted([b1, b2], key=lambda x: x["start"])
    overlapped = ordered[1]["start"] < ordered[0]["end"]
    print("OVERLAPPED:", overlapped)
    return 1 if overlapped else 0


if __name__ == "__main__":
    raise SystemExit(main())
