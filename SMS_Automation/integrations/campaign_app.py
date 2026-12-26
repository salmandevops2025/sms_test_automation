"""Local SMS Campaign Management Web App & Integration Service (FastAPI)."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
import string
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
import uvicorn

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

load_dotenv(BASE_DIR / "config" / ".env")

from integrations.appointments import handle_inbound_reply, transition_appointment_state, upsert_appointment
from integrations.db import (
    DEFAULT_DB_PATH,
    add_to_suppression_list,
    is_suppressed,
    list_campaigns as db_list_campaigns,
    list_suppressed,
    migrate_json_to_sqlite,
    record_delivery_status,
    record_execution,
    record_outbound_message,
    upsert_campaign,
)
from integrations.fault_injector import FaultConfig
from integrations.india_compliance import validate_twilio_signature
from integrations.reporting import mask_phone_number
from integrations.sms_gateway import MockSMSGateway, TwilioSMSGateway
from integrations.sms_receiver import ManualCSVSMSReceiver
from integrations.storage import atomic_write_csv, create_campaign_input_dataset, generate_execution_folder_name

FAULT_PROFILES_FILE = BASE_DIR / "config" / "fault_profiles.yaml"

CAMPAIGNS_FILE = BASE_DIR / "campaigns" / "campaigns.json"
UPLOADS_DIR = BASE_DIR / "campaigns" / "uploads"
PROCESSED_JSON = BASE_DIR / "logs" / "processed_executions.json"
GATEWAY_LOG = BASE_DIR / "logs" / "simulated_gateway_log.jsonl"
WEBHOOK_LOG = BASE_DIR / "logs" / "inbound_webhooks.jsonl"
INPUT_DIR = BASE_DIR / "input"
REPORTS_DIR = BASE_DIR / "reports"


def _ensure_migrated() -> None:
    migrate_json_to_sqlite(CAMPAIGNS_FILE, PROCESSED_JSON, db_path=DEFAULT_DB_PATH)


def _load_campaigns() -> dict[str, Any]:
    _ensure_migrated()
    return db_list_campaigns(db_path=DEFAULT_DB_PATH)


def _save_campaigns(data: dict[str, Any]) -> None:
    _ensure_migrated()
    for cid, camp in data.items():
        c_copy = dict(camp)
        c_copy.setdefault("campaign_id", cid)
        upsert_campaign(c_copy, db_path=DEFAULT_DB_PATH)


def _render_template(template: str, row: dict[str, str]) -> str:
    try:
        return template.format(**row)
    except KeyError as exc:
        raise ValueError(f"Missing template placeholder field in CSV: {exc}") from exc


def execute_campaign_by_id(
    campaign_id: str,
    mode: str = "simulation",
    explicit_real_approval: bool = False,
    received_csv_rows: list[dict[str, Any]] | None = None,
    inject_mismatch_index: int | None = None,
    mismatch_replacement: tuple[str, str] | None = None,
    fault_profile: str | None = None,
    fault_config: dict[str, Any] | None = None,
    strict_order: bool = False,
    max_delivery_delay_ms: int | None = None,
) -> dict[str, Any]:
    """Execute a campaign, dispatch SMS (Mode A or B), and export atomic dataset to input/."""
    campaigns = _load_campaigns()
    if campaign_id not in campaigns:
        raise KeyError(f"Campaign {campaign_id} not found")

    camp = campaigns[campaign_id]
    recipients = camp.get("recipients", [])
    if not recipients:
        raise ValueError("Campaign has no uploaded recipients.")

    camp["status"] = "RUNNING"
    _save_campaigns(campaigns)

    parsed_fault_cfg: FaultConfig | None = None
    if fault_config:
        parsed_fault_cfg = FaultConfig.from_dict(fault_config)
    elif fault_profile and FAULT_PROFILES_FILE.exists():
        parsed_fault_cfg = FaultConfig.from_file(FAULT_PROFILES_FILE, profile=fault_profile)

    _, execution_id = generate_execution_folder_name()
    playsms_enabled = os.getenv("PLAYSMS_ENABLED", "false").lower() == "true"
    mock_gw = MockSMSGateway(
        log_file=GATEWAY_LOG,
        playsms_enabled=playsms_enabled,
        playsms_url=os.getenv("PLAYSMS_URL", ""),
        playsms_user=os.getenv("PLAYSMS_USERNAME", "admin"),
        playsms_token=os.getenv("PLAYSMS_TOKEN", ""),
        fault_config=parsed_fault_cfg,
    )
    twilio_gw = TwilioSMSGateway()

    expected_rows: list[dict[str, Any]] = []
    simulated_received_rows: list[dict[str, Any]] = []
    outbound_records: list[dict[str, Any]] = []
    suppressed_recipients: list[str] = []

    for idx, rec in enumerate(recipients):
        rendered_msg = _render_template(camp["template"], rec)
        if is_suppressed(rec["phone_number"], db_path=DEFAULT_DB_PATH):
            suppressed_recipients.append(rec["recipient_id"])
            expected_rows.append(
                {
                    "campaign_id": campaign_id,
                    "execution_id": execution_id,
                    "recipient_id": rec["recipient_id"],
                    "phone_number": rec["phone_number"],
                    "expected_message": rendered_msg,
                    "suppressed": "true",
                }
            )
            continue

        expected_rows.append(
            {
                "campaign_id": campaign_id,
                "execution_id": execution_id,
                "recipient_id": rec["recipient_id"],
                "phone_number": rec["phone_number"],
                "expected_message": rendered_msg,
            }
        )

        if mode == "real":
            res = twilio_gw.send_sms(
                campaign_id=campaign_id,
                execution_id=execution_id,
                recipient_id=rec["recipient_id"],
                phone_number=rec["phone_number"],
                message=rendered_msg,
                explicit_approval=explicit_real_approval,
            )
        else:
            res = mock_gw.send_sms(
                campaign_id=campaign_id,
                execution_id=execution_id,
                recipient_id=rec["recipient_id"],
                phone_number=rec["phone_number"],
                message=rendered_msg,
            )
            rx_msg = rendered_msg
            if inject_mismatch_index is not None and idx == inject_mismatch_index:
                if mismatch_replacement:
                    old_s, new_s = mismatch_replacement
                    rx_msg = rx_msg.replace(old_s, new_s)
                else:
                    rx_msg = rx_msg + " [CORRUPTED]"

            simulated_received_rows.append(
                {
                    "campaign_id": campaign_id,
                    "execution_id": execution_id,
                    "recipient_id": rec["recipient_id"],
                    "phone_number": rec["phone_number"],
                    "received_message": rx_msg,
                    "received_timestamp": res.timestamp,
                    "message_id": res.message_id,
                }
            )

        outbound_records.append(
            {
                "execution_id": execution_id,
                "recipient_id": rec["recipient_id"],
                "phone_number": rec["phone_number"],
                "message": rendered_msg,
                "status": res.status,
                "provider": res.provider,
                "message_id": res.message_id,
                "simulated": res.simulated,
                "timestamp": res.timestamp,
            }
        )

    applied_faults: list[dict[str, Any]] = []
    if received_csv_rows is not None:
        final_received = received_csv_rows
    elif mode != "real" and parsed_fault_cfg is not None:
        final_received, applied_faults = mock_gw.simulate_received_batch(simulated_received_rows)
    else:
        final_received = simulated_received_rows

    extra_meta: dict[str, Any] = {
        "strict_order": strict_order,
        "fault_profile": fault_profile,
        "applied_faults": applied_faults,
        "suppressed_recipients": suppressed_recipients,
    }
    if max_delivery_delay_ms is not None:
        extra_meta["max_delivery_delay_ms"] = max_delivery_delay_ms

    dataset_dir = create_campaign_input_dataset(
        input_root=INPUT_DIR,
        campaign_id=campaign_id,
        campaign_name=camp["campaign_name"],
        test_mode=mode,
        expected_rows=expected_rows,
        received_rows=final_received,
        execution_id=execution_id,
        simulated=(mode != "real"),
        extra_metadata=extra_meta,
    )

    camp["status"] = "EXPORTED"
    upsert_campaign(camp, db_path=DEFAULT_DB_PATH)
    record_execution(
        execution_id=execution_id,
        campaign_id=campaign_id,
        dataset_folder=dataset_dir.name,
        mode=mode,
        simulated=(mode != "real"),
        status="EXPORTED",
        idempotency_key=f"exec:{execution_id}",
        db_path=DEFAULT_DB_PATH,
    )
    for out_rec in outbound_records:
        record_outbound_message(
            execution_id=execution_id,
            campaign_id=campaign_id,
            recipient_id=out_rec["recipient_id"],
            phone_number=out_rec["phone_number"],
            message=out_rec["message"],
            status=out_rec["status"],
            provider=out_rec["provider"],
            message_id=out_rec["message_id"],
            simulated=bool(out_rec["simulated"]),
            idempotency_key=f"out:{execution_id}:{out_rec['recipient_id']}",
            db_path=DEFAULT_DB_PATH,
        )
        record_delivery_status(
            execution_id=execution_id,
            campaign_id=campaign_id,
            recipient_id=out_rec["recipient_id"],
            message_id=out_rec["message_id"],
            status="queued" if mode == "real" else "simulated_sent",
            provider=out_rec["provider"],
            db_path=DEFAULT_DB_PATH,
        )

    return {
        "campaign_id": campaign_id,
        "execution_id": execution_id,
        "mode": mode,
        "simulated": (mode != "real"),
        "dataset_folder": str(dataset_dir),
        "outbound_count": len(outbound_records),
    }


async def _scheduler_loop() -> None:
    """Background loop that triggers scheduled campaigns when their scheduled_time arrives."""
    while True:
        try:
            campaigns = _load_campaigns()
            now = datetime.now()
            for cid, camp in list(campaigns.items()):
                if camp.get("status") == "SCHEDULED" and camp.get("scheduled_time"):
                    sched_dt = datetime.fromisoformat(camp["scheduled_time"])
                    if now >= sched_dt:
                        execute_campaign_by_id(cid, mode=camp.get("mode", "simulation"))
        except Exception:
            pass
        await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(_scheduler_loop())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="SMS Campaign Automation & Testing Portal", lifespan=lifespan)


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    campaigns = _load_campaigns()
    reports = sorted([p.name for p in REPORTS_DIR.iterdir() if p.is_dir()], reverse=True) if REPORTS_DIR.exists() else []
    campaigns_html = "".join(
        f"<li><strong>{cid}</strong> - {c['campaign_name']} | Status: <b>{c['status']}</b> | Recipients: {len(c.get('recipients', []))} "
        f"<form style='display:inline' method='post' action='/ui/execute/{cid}'><button type='submit'>Run Simulation Now</button></form></li>"
        for cid, c in campaigns.items()
    ) or "<li>No campaigns yet.</li>"
    reports_html = "".join(
        f"<li><a href='/reports/{r}/test_report.html' target='_blank'>{r} - HTML Report</a> | "
        f"<a href='/reports/{r}/validation_summary.json' target='_blank'>Summary JSON</a></li>"
        for r in reports
    ) or "<li>No reports generated yet.</li>"

    return f"""<!DOCTYPE html>
<html>
<head>
  <title>SMS Campaign Automation</title>
  <style>
    body {{ font-family: Segoe UI, Arial, sans-serif; max-width: 960px; margin: 24px auto; padding: 0 16px; color: #1f2937; }}
    .card {{ border: 1px solid #d1d5db; border-radius: 8px; padding: 16px; margin-bottom: 16px; background: #f9fafb; }}
    label {{ display: block; margin-top: 8px; font-weight: 600; }}
    input, textarea, select {{ width: 100%; padding: 8px; margin-top: 4px; box-sizing: border-box; }}
    button {{ margin-top: 12px; padding: 8px 16px; background: #2563eb; color: #fff; border: none; border-radius: 4px; cursor: pointer; }}
    .badge {{ background: #fef3c7; color: #92400e; padding: 2px 8px; border-radius: 4px; font-size: 12px; }}
  </style>
</head>
<body>
  <h1>SMS Campaign Management &amp; Automated Testing</h1>
  <p><span class="badge">MODE A: SIMULATION (Free Local Mock Gateway)</span></p>

  <div class="card">
    <h2>1. Create / Update Campaign &amp; Upload Recipients CSV</h2>
    <form method="post" action="/ui/campaigns" enctype="multipart/form-data">
      <label>Campaign ID</label>
      <input name="campaign_id" value="CMP-1001" required />
      <label>Campaign Name</label>
      <input name="campaign_name" value="Appointment Reminder" required />
      <label>SMS Template</label>
      <textarea name="template" rows="2" required>Hi {{name}}, your appointment is scheduled for {{appointment_date}} at {{appointment_time}}.</textarea>
      <label>Scheduled Time (ISO, optional)</label>
      <input name="scheduled_time" placeholder="2026-12-20T10:00:00" />
      <label>Recipients CSV (leave empty to use sample_recipients.csv)</label>
      <input type="file" name="csv_file" accept=".csv" />
      <button type="submit">Save Campaign</button>
    </form>
  </div>

  <div class="card">
    <h2>2. Campaigns</h2>
    <ul>{campaigns_html}</ul>
  </div>

  <div class="card">
    <h2>3. Generated Test Reports &amp; Visual Trend Dashboard</h2>
    <p><a href="/dashboard" target="_blank" style="display:inline-block;padding:8px 14px;background:#059669;color:#fff;text-decoration:none;border-radius:4px;font-weight:600;">Open Visual Trend Dashboard (SVG Charts)</a></p>
    <ul>{reports_html}</ul>
  </div>
</body>
</html>"""


def _decode_csv_bytes(raw_bytes: bytes) -> str:
    """Decode CSV bytes trying UTF-16 (when BOM present), UTF-8 (with BOM), and Windows cp1252."""
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw_bytes.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=400, detail="Invalid UTF-16 CSV file.") from exc
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise HTTPException(status_code=400, detail="CSV file encoding is not supported (use UTF-8 or Windows CSV).")


def _parse_recipients_csv(raw_bytes: bytes, template: str) -> list[dict[str, str]]:
    """Decode, clean, and validate an uploaded recipients CSV file."""
    text = _decode_csv_bytes(raw_bytes)

    delimiter = ","
    first_line = text.splitlines()[0] if text.splitlines() else ""
    if "," not in first_line:
        if ";" in first_line:
            delimiter = ";"
        elif "\t" in first_line:
            delimiter = "\t"

    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if not reader.fieldnames:
        print("CSV upload error: empty or missing header row")
        raise HTTPException(status_code=400, detail="CSV file is empty or missing a header row.")

    headers = [h.strip() for h in reader.fieldnames if h is not None]
    reader.fieldnames = headers

    placeholders = {fname for _, fname, _, _ in string.Formatter().parse(template) if fname}
    required_cols = {"recipient_id", "phone_number"} | placeholders
    lower_map = {h.lower(): h for h in headers}
    rename_map: dict[str, str] = {}
    missing_cols: list[str] = []
    for col in sorted(required_cols):
        if col in headers:
            rename_map[col] = col
        elif col.lower() in lower_map:
            rename_map[lower_map[col.lower()]] = col
        else:
            missing_cols.append(col)

    if missing_cols:
        msg = f"CSV is missing required column(s): {', '.join(missing_cols)}. Found columns: {', '.join(headers)}"
        print(f"CSV upload error: {msg}")
        raise HTTPException(status_code=400, detail=msg)

    recipients: list[dict[str, str]] = []
    for row_num, row in enumerate(reader, start=2):
        cleaned = {
            rename_map.get(k.strip(), k.strip()): (v or "").strip()
            for k, v in row.items()
            if k is not None
        }
        if not any(cleaned.values()):
            continue
        if not cleaned.get("recipient_id") or not cleaned.get("phone_number"):
            msg = f"CSV row {row_num} is missing required recipient_id or phone_number."
            print(f"CSV upload error: {msg}")
            raise HTTPException(status_code=400, detail=msg)
        recipients.append(cleaned)

    if not recipients:
        msg = "CSV contains no recipient rows."
        print(f"CSV upload error: {msg}")
        raise HTTPException(status_code=400, detail=msg)
    return recipients


def _save_masked_upload_csv(campaign_id: str, recipients: list[dict[str, str]]) -> Path:
    """Save a phone-masked copy of the uploaded CSV into the Git-tracked uploads folder."""
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", campaign_id.strip()) or "campaign"
    out_path = UPLOADS_DIR / f"{safe_id}_recipients.csv"
    masked_rows = [
        {**row, "phone_number": mask_phone_number(str(row.get("phone_number", "")))}
        for row in recipients
    ]
    fieldnames = list(masked_rows[0].keys()) if masked_rows else ["recipient_id", "phone_number"]
    atomic_write_csv(out_path, fieldnames, masked_rows)
    return out_path


@app.post("/ui/campaigns")
async def create_campaign_ui(
    campaign_id: str = Form(...),
    campaign_name: str = Form(...),
    template: str = Form(...),
    scheduled_time: str = Form(""),
    csv_file: UploadFile | None = File(None),
) -> HTMLResponse:
    if csv_file and csv_file.filename:
        raw_bytes = await csv_file.read()
    else:
        raw_bytes = (BASE_DIR / "campaigns" / "sample_recipients.csv").read_bytes()

    try:
        recipients = _parse_recipients_csv(raw_bytes, template)
    except HTTPException as exc:
        return HTMLResponse(
            f"<div style='font-family:sans-serif;padding:16px;border:1px solid #fca5a5;background:#fef2f2;'>"
            f"<h3 style='color:#b91c1c;margin-top:0;'>CSV Upload Failed</h3>"
            f"<p>{exc.detail}</p>"
            f"<p><a href='/'>Back to Portal</a></p></div>",
            status_code=exc.status_code,
        )
    campaigns = _load_campaigns()
    campaigns[campaign_id] = {
        "campaign_id": campaign_id,
        "campaign_name": campaign_name,
        "template": template,
        "scheduled_time": scheduled_time.strip() or None,
        "status": "SCHEDULED" if scheduled_time.strip() else "CREATED",
        "mode": "simulation",
        "recipients": recipients,
        "executions": campaigns.get(campaign_id, {}).get("executions", []),
    }
    _save_campaigns(campaigns)
    saved_csv = _save_masked_upload_csv(campaign_id, recipients)
    display_csv = str(saved_csv.relative_to(BASE_DIR)) if saved_csv.is_relative_to(BASE_DIR) else str(saved_csv)
    return HTMLResponse(
        f"<p>Campaign <b>{campaign_id}</b> saved with {len(recipients)} recipients "
        f"(masked CSV saved to <code>{display_csv}</code>). <a href='/'>Back</a></p>"
    )


@app.post("/ui/execute/{campaign_id}")
def execute_campaign_ui(campaign_id: str) -> HTMLResponse:
    result = execute_campaign_by_id(campaign_id, mode="simulation")
    return HTMLResponse(
        f"<p>Executed <b>{campaign_id}</b> (Execution ID: <code>{result['execution_id']}</code>, Mode: {result['mode']}). "
        f"Dataset exported to <code>{result['dataset_folder']}</code>. <a href='/'>Back</a></p>"
    )


@app.post("/api/campaigns")
async def api_create_campaign(
    campaign_id: str = Form(...),
    campaign_name: str = Form(...),
    template: str = Form(...),
    scheduled_time: str = Form(""),
    dlt_template_id: str = Form(""),
    sender_id: str = Form(""),
    entity_id: str = Form(""),
    csv_file: UploadFile | None = File(None),
) -> JSONResponse:
    if csv_file and csv_file.filename:
        raw_bytes = await csv_file.read()
    else:
        raw_bytes = (BASE_DIR / "campaigns" / "sample_recipients.csv").read_bytes()
    recipients = _parse_recipients_csv(raw_bytes, template)
    campaigns = _load_campaigns()
    campaigns[campaign_id] = {
        "campaign_id": campaign_id,
        "campaign_name": campaign_name,
        "template": template,
        "scheduled_time": scheduled_time.strip() or None,
        "dlt_template_id": dlt_template_id.strip() or None,
        "sender_id": sender_id.strip() or None,
        "entity_id": entity_id.strip() or None,
        "status": "SCHEDULED" if scheduled_time.strip() else "CREATED",
        "mode": "simulation",
        "recipients": recipients,
        "executions": campaigns.get(campaign_id, {}).get("executions", []),
    }
    _save_campaigns(campaigns)
    saved_csv = _save_masked_upload_csv(campaign_id, recipients)
    display_csv = str(saved_csv.relative_to(BASE_DIR)) if saved_csv.is_relative_to(BASE_DIR) else str(saved_csv)
    return JSONResponse(
        {
            "status": "saved",
            "campaign_id": campaign_id,
            "recipient_count": len(recipients),
            "saved_csv": display_csv,
        }
    )


@app.post("/api/campaigns/{campaign_id}/execute")
def api_execute_campaign(
    campaign_id: str,
    mode: str = "simulation",
    explicit_real_approval: bool = False,
    inject_mismatch_index: int | None = None,
    mismatch_old: str | None = None,
    mismatch_new: str | None = None,
    fault_profile: str | None = None,
    fault_config_json: str | None = None,
    strict_order: bool = False,
    max_delivery_delay_ms: int | None = None,
) -> JSONResponse:
    replacement = (mismatch_old, mismatch_new) if (mismatch_old and mismatch_new) else None
    parsed_cfg = json.loads(fault_config_json) if fault_config_json else None
    try:
        result = execute_campaign_by_id(
            campaign_id=campaign_id,
            mode=mode,
            explicit_real_approval=explicit_real_approval,
            inject_mismatch_index=inject_mismatch_index,
            mismatch_replacement=replacement,
            fault_profile=fault_profile,
            fault_config=parsed_cfg,
            strict_order=strict_order,
            max_delivery_delay_ms=max_delivery_delay_ms,
        )
        return JSONResponse(result)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _verify_twilio_request(request: Request, form_params: dict[str, Any]) -> None:
    """Validate X-Twilio-Signature when TWILIO_VALIDATE_SIGNATURE=true or TWILIO_AUTH_TOKEN is set."""
    validate_enabled = os.getenv("TWILIO_VALIDATE_SIGNATURE", "true").lower() == "true"
    auth_token = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
    if validate_enabled and auth_token:
        sig = request.headers.get("X-Twilio-Signature")
        if not validate_twilio_signature(auth_token, str(request.url), form_params, sig):
            raise HTTPException(status_code=403, detail="Invalid or missing X-Twilio-Signature")


@app.post("/api/webhooks/twilio/inbound")
async def twilio_inbound_webhook(
    request: Request,
    From: str = Form(...),
    Body: str = Form(...),
    MessageSid: str = Form(""),
    campaign_id: str = Form(""),
    execution_id: str = Form(""),
) -> JSONResponse:
    """Option 2: Capture inbound SMS webhook from Twilio or compatible provider."""
    form_data = dict(await request.form())
    _verify_twilio_request(request, form_data)

    # Two-way reply & STOP opt-out handling (deduped on MessageSid, auto-reply logged only)
    reply_outcome = handle_inbound_reply(
        phone_number=From,
        body=Body,
        message_sid=MessageSid,
        campaign_id=campaign_id,
        db_path=DEFAULT_DB_PATH,
    )

    WEBHOOK_LOG.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "campaign_id": campaign_id,
        "execution_id": execution_id,
        "recipient_id": "",
        "phone_number": mask_phone_number(From),
        "received_message": Body,
        "received_timestamp": datetime.now().isoformat(timespec="seconds"),
        "message_id": MessageSid,
        "reply_outcome": reply_outcome,
    }
    with WEBHOOK_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return JSONResponse({"status": "captured", "message_id": MessageSid, "reply_outcome": reply_outcome})


@app.post("/api/campaigns/{campaign_id}/reschedule")
def api_reschedule_recipient(
    campaign_id: str,
    recipient_id: str = Form(...),
    new_date: str = Form(...),
    new_time: str = Form(...),
) -> JSONResponse:
    try:
        updated = transition_appointment_state(
            campaign_id, recipient_id, "RESCHEDULED", new_date=new_date, new_time=new_time, db_path=DEFAULT_DB_PATH
        )
        return JSONResponse({"status": "rescheduled", "appointment": updated})
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/campaigns/{campaign_id}/cancel")
def api_cancel_recipient(campaign_id: str, recipient_id: str = Form(...)) -> JSONResponse:
    try:
        updated = transition_appointment_state(campaign_id, recipient_id, "CANCELLED", db_path=DEFAULT_DB_PATH)
        return JSONResponse({"status": "cancelled", "appointment": updated})
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/webhooks/twilio/status")
async def twilio_status_webhook(
    request: Request,
    MessageSid: str = Form(...),
    MessageStatus: str = Form(...),
    ErrorCode: str = Form(""),
    campaign_id: str = Form(""),
    execution_id: str = Form(""),
    recipient_id: str = Form(""),
) -> JSONResponse:
    """Delivery Receipt (DLR) webhook tracking queued -> sent -> delivered/failed."""
    form_data = dict(await request.form())
    _verify_twilio_request(request, form_data)
    record_delivery_status(
        execution_id=execution_id,
        campaign_id=campaign_id,
        recipient_id=recipient_id,
        message_id=MessageSid,
        status=MessageStatus.lower(),
        provider="twilio",
        error_code=ErrorCode,
        db_path=DEFAULT_DB_PATH,
    )
    return JSONResponse({"status": "recorded", "message_id": MessageSid, "dlr_status": MessageStatus.lower()})


@app.get("/api/suppression")
def api_get_suppression() -> JSONResponse:
    return JSONResponse({"suppressed": list_suppressed(db_path=DEFAULT_DB_PATH)})


@app.post("/api/suppression")
def api_add_suppression(phone_number: str = Form(...), reason: str = Form("STOP")) -> JSONResponse:
    add_to_suppression_list(phone_number, reason=reason, source="api", db_path=DEFAULT_DB_PATH)
    return JSONResponse({"status": "suppressed", "phone_number": phone_number})


@app.get("/dashboard")
def serve_dashboard() -> FileResponse:
    dash = REPORTS_DIR / "trend_dashboard.html"
    if not dash.exists():
        from integrations.reporting import generate_trend_dashboard

        generate_trend_dashboard(dash, db_path=DEFAULT_DB_PATH)
    return FileResponse(dash)


@app.get("/reports/{folder}/{filename}")
def serve_report(folder: str, filename: str) -> FileResponse:
    target = (REPORTS_DIR / folder / filename).resolve()
    if not str(target).startswith(str(REPORTS_DIR.resolve())) or not target.exists():
        raise HTTPException(status_code=404, detail="Report file not found")
    return FileResponse(target)


if __name__ == "__main__":
    host = os.getenv("APP_HOST", "127.0.0.1")
    port = int(os.getenv("APP_PORT", "8000"))
    uvicorn.run(app, host=host, port=port)
