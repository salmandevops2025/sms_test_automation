# End-to-End SMS Campaign Management & Automated Testing

A complete, free, open-source local SMS campaign automation and testing system built for Windows 11 with Python, FastAPI, Watchdog, pytest, `pytest-html`, and Docker (Jenkins + optional playSMS).

---

## 1. Project Architecture

```text
SMS_Automation/
├── campaigns/
│   ├── sample_recipients.csv        # 6 synthetic recipients (no real patient data)
│   └── campaigns.json               # Saved campaign definitions & execution history
├── config/
│   ├── .env.example                 # Environment variable template
│   ├── Dockerfile.jenkins           # Jenkins LTS image with Python 3 + pytest + pytest-html
│   └── jenkins_init.groovy          # Enables Jenkins security & creates pipeline job
├── input/
│   └── campaign_YYYYMMDD_HHMMSS/    # Atomic timestamped campaign datasets
│       ├── expected_sms.csv
│       ├── received_sms.csv
│       ├── metadata.json
│       └── READY                    # Written only after CSV & metadata validation
├── integrations/
│   ├── campaign_app.py              # FastAPI Web UI & REST API (http://127.0.0.1:8000)
│   ├── sms_gateway.py               # Mode A (Mock + optional playSMS) & Mode B (Twilio)
│   ├── sms_receiver.py              # Modular receiver: Android ADB, Webhook, Manual CSV
│   ├── storage.py                   # Atomic file writer & CSV/metadata validator
│   ├── validator.py                 # Expected vs Received SMS comparison engine
│   ├── watchdog_service.py          # Monitors input/ & triggers Jenkins or local fallback
│   └── run_validation.py            # Standalone validation & HTML report runner
├── logs/
│   ├── simulated_gateway_log.jsonl  # Clearly tagged simulated outbound messages
│   ├── processed_executions.json    # Persistent deduplication tracking
│   └── watchdog.log                 # Watchdog execution logs
├── processed/                       # Archived copies of validated campaign folders
├── reports/                         # Per-campaign HTML reports & summary JSONs
├── tests/
│   ├── conftest.py                  # pytest --campaign-dir & pytest-html summary hooks
│   ├── test_sms_validation.py       # 20 deterministic unit & negative tests (TC001-TC020)
│   └── test_campaign_execution.py   # Live campaign dataset validation
├── docker-compose.yml               # Jenkins LTS + optional playSMS containers
├── Jenkinsfile                      # Jenkins pipeline definition
└── requirements.txt                 # Python dependencies
```

---

## 2. Installation Steps (Windows 11 PowerShell)

1. **Create and activate the Python virtual environment:**
   ```powershell
   cd e:\Projects\Sms_test_automation
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r SMS_Automation\requirements.lock
   ```
   - **Enable Git pre-commit secret scanning after cloning:**
     ```powershell
     git config core.hooksPath .githooks
     ```
     *(Required after every fresh `git clone`, since Git does not automatically apply `core.hooksPath`.)*

2. **Copy the environment template:**
   ```powershell
   Copy-Item SMS_Automation\config\.env.example SMS_Automation\config\.env
   ```

3. **Optional — Start Jenkins (and playSMS) via Docker Desktop:**
   Ensure Docker Desktop is running, then run:
   ```powershell
   cd e:\Projects\Sms_test_automation\SMS_Automation
   docker compose up -d jenkins
   # Optional: also start playSMS
   docker compose --profile playsms up -d
   ```
   - Jenkins UI: `http://127.0.0.1:8080` (user: `admin`, password: `SmsAdmin!2026Local`, API token auto-written to `config/.jenkins_token`).

---

## 3. Campaign Creation & 4. CSV Upload

Start the Campaign Management Web Portal:
```powershell
.\.venv\Scripts\python.exe SMS_Automation\integrations\campaign_app.py
```
Open `http://127.0.0.1:8000` in your browser:
- Enter **Campaign ID** (e.g. `CMP-1001`), **Campaign Name** (`Appointment Reminder`), and **SMS Template**:
  `Hi {name}, your appointment is scheduled for {appointment_date} at {appointment_time}.`
- Upload a CSV with columns `recipient_id,name,phone_number,appointment_date,appointment_time` (or leave blank to use `campaigns/sample_recipients.csv`).
- Optionally set an ISO **Scheduled Time** (e.g. `2026-12-20T10:00:00`).

---

## 5. SMS Simulation & Fault Injection (Mode A)

Simulation mode requires **no paid subscriptions**.
- Outbound messages are sent through `MockSMSGateway` (`integrations/sms_gateway.py`), logged to `logs/simulated_gateway_log.jsonl` with `"simulated": true`, and paired with simulated received records.
- **Fault-Injection Layer (`integrations/fault_injector.py`):** Supports `drop_message`, `duplicate_message`, `delay_message`, `reorder_messages`, `truncate_message`, `corrupt_encoding`, `swap_name`, `swap_date`, `swap_time`, `wrong_phone_number`, `wrong_recipient_id`, and `wrong_execution_id` with deterministic seeded randomness.
- Configure reusable profiles in `config/fault_profiles.yaml` or pass `fault_profile` / `fault_config_json` to `POST /api/campaigns/{campaign_id}/execute`.
- Every simulated dataset sets `"simulated": true` in `metadata.json` and displays a **`SIMULATED DATA, no real delivery occurred`** banner in the HTML report.
- If playSMS is running via Docker (`PLAYSMS_ENABLED=true` in `config/.env`), messages are also forwarded to playSMS's HTTP Webservices API.
- **Limitation:** Simulation mode does not deliver SMS over cellular networks.

---

## 6. Real SMS Integration & India Readiness (Mode B — Twilio / TRAI DLT)

Real SMS is disabled by default and **never** sends without explicit approval.
Based on Twilio's official documentation and TRAI TCCCPR 2018 DLT guidelines:
- **Twilio Trial Account:** Includes 100 free SMS units for 30 days, prepends a `"Sent from a Twilio Trial account"` watermark, and **only sends to manually verified phone numbers**. Alphanumeric Sender IDs are not allowed on trial accounts.
- **India TRAI DLT Requirements (`integrations/india_compliance.py`):**
  - Requires **Principal Entity ID (`entity_id`)**, 6-character **Header/Sender ID (`sender_id`)**, and **Content Template ID (`dlt_template_id`)**.
  - Templates use `{#var#}` placeholders (up to 30 characters per variable) and static text must match the registered pattern exactly.
  - Sources: [TRAI (trai.gov.in)](https://www.trai.gov.in/), [Twilio India SMS Guidelines](https://www.twilio.com/en-us/guidelines/in/sms), and [Twilio Webhook Security](https://www.twilio.com/docs/usage/webhooks/webhooks-security).
- **Encoding & Segmentation:** `analyze_sms_encoding()` detects **GSM-7** (160 septets single / 153 multipart) vs **UCS-2** (70 UTF-16 units single / 67 multipart, triggered by emoji, Telugu, Hindi, Urdu, etc.) and exposes counts in the HTML report.
- **Delivery Receipts (DLR) & Webhook Security:** `POST /api/webhooks/twilio/status` tracks `queued -> sent -> delivered/failed` independently of content match. Both `/api/webhooks/twilio/inbound` and `/status` validate `X-Twilio-Signature` (HMAC-SHA1) when `TWILIO_AUTH_TOKEN` is set.
- **STOP / Opt-Out Suppression:** Inbound `STOP` replies add the phone number to the SQLite `suppression_list`; suppressed recipients are skipped during sending and are not counted as missing SMS.
- **Configuration (Twilio):** Set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER`, and `TWILIO_APPROVED_TEST_NUMBERS` in `SMS_Automation/config/.env`.
- **Optional Fast2SMS Gateway (`Fast2SMSGateway`, disabled by default):**
  - Uses official `POST https://www.fast2sms.com/dev/bulkV2` with header `Authorization: <FAST2SMS_API_KEY>` and JSON `{"route": "q", "message": ..., "numbers": ...}`.
  - Requires `FAST2SMS_ENABLED=true`, `FAST2SMS_API_KEY`, `FAST2SMS_APPROVED_TEST_NUMBERS`, and `explicit_approval=True`.
  - **Quick SMS (`route=q`) Message Behavior (UNVERIFIED):** The official reference (`https://docs.fast2sms.com/reference/quick-sms`) documents the `message` parameter (`Pass full message "text" that you want to send.`) but does **not** explicitly guarantee whether downstream carriers/routes modify or prefix the text. Treat unmodified delivery on `route=q` as **UNVERIFIED** until tested live; `NormalizationConfig(strip_prefixes=...)` is ready if any prefix is observed.
  - **Fast2SMS Signup Credit vs. Recharge (UNVERIFIED):** Search summaries indicate ₹50 signup credit and a ₹100 minimum recharge for Quick SMS API (`route=q`), but no direct official URL quote was verified (`404` on help URL). Treat free-credit API usability as **UNVERIFIED**.

---

## 7. Received SMS Capture

`integrations/sms_receiver.py` provides three modular options:
1. **Option 1 — Android ADB / Emulator (`AndroidADBSMSReceiver`):** Reads `content://sms/inbox` from an Android Emulator or an owned, USB-debugging-enabled Android test device only when `ANDROID_SMS_CAPTURE_AUTHORIZED=true`. Records are labeled `"emulator"` or `"physical_device"` in `capture_source` / `metadata.json`.
   - **Send SMS to Emulator (official `adb` syntax):** `adb emu sms send <sender-phone-number> "<text-message>"`
   - **To install the Android Emulator on Windows (if missing):** Open Android Studio -> **SDK Manager** -> **SDK Tools** -> install **Android Emulator** + a system image (e.g., API 34), then create/start an AVD in **Device Manager**.
2. **Option 2 — Inbound Webhook (`WebhookSMSReceiver`):** Receives provider webhooks at `POST http://127.0.0.1:8000/api/webhooks/twilio/inbound`.
3. **Option 3 — Manual CSV Import (`ManualCSVSMSReceiver`):** Imports `received_sms.csv` directly without needing a live SMS provider.

---

## 8. Folder Monitoring (Watchdog)

Start the watchdog service in a separate terminal:
```powershell
.\.venv\Scripts\python.exe SMS_Automation\integrations\watchdog_service.py
```
- Watches `SMS_Automation\input\` for new folders containing a `READY` marker.
- Validates `expected_sms.csv`, `received_sms.csv`, and `metadata.json` (with retry on Windows file locks).
- Uses SQLite WAL mode (`logs/sms_automation.db`) with idempotency keys for both gateway sends and Jenkins triggers (auto-migrating legacy `campaigns.json` and `processed_executions.json` with `.bak` backups).
- Uses exponential backoff with jitter for Jenkins API calls; invalid or repeatedly failing datasets are moved to `input/_failed/<folder>/ERROR.txt`.
- Falls back to `integrations/run_validation.py` if Jenkins is offline.

---

## 9. Jenkins Configuration (JCasC & Security)

- **Jenkins Configuration as Code (`config/jenkins.yaml` & `config/plugins.txt`):**
  - Security is always enabled (`allowsSignup: false`, `allowAnonymousRead: false`).
  - Twilio credentials are stored in Jenkins' Credentials Store via environment variables (`TWILIO_AUTH_TOKEN`, `TWILIO_ACCOUNT_SID`), never in plain files. `.jenkins_token` and `.env` are excluded in `.gitignore`.
  - Docker volume `jenkins_home` preserves job history and archived reports across container rebuilds.
- **Pipeline (`Jenkinsfile`):** Runs `pip-audit` (dependency vulnerability scan) and `gitleaks` (secret scan), executes `pytest` with `pytest-html` + `--junitxml`, and publishes HTML + JUnit reports.
- **Localhost-Only Binding:** The FastAPI portal (`127.0.0.1:8000`), webhooks, and Jenkins (`127.0.0.1:8080`) bind strictly to `127.0.0.1`.
  - *Optional Temporary Public Webhook Testing:* If you later need Twilio to reach your local webhook, use an authenticated temporary tunnel (e.g. `ngrok http 127.0.0.1:8000` or `cloudflared tunnel --url http://127.0.0.1:8000`) with `TWILIO_VALIDATE_SIGNATURE=true` enabled, and close the tunnel immediately after testing.

---

## 10. Test Execution & 11. Report Generation

Run all tests (`TC001`–`TC020`, fault-injection, watchdog, Android receiver, India readiness, `TC021`–`TC028`, multi-step/two-way replies, and provider contracts; load tests are excluded by default via `pytest.ini`):
```powershell
.\.venv\Scripts\python.exe -m pytest SMS_Automation\tests -v --html=SMS_Automation\reports\unit_tests_report.html --self-contained-html
```
Run load/throughput benchmarks (1,000 and 10,000 synthetic recipients):
```powershell
.\.venv\Scripts\python.exe -m pytest SMS_Automation\tests\test_load.py -m load -s
```
- **Validation Rules (`integrations/text_matching.py`):** Supports configurable normalization (`collapse_whitespace`, `normalize_smart_quotes`, `case_insensitive`, `unicode_form`), Levenshtein fuzzy near-miss vs. total mismatch classification, schedule timing tolerances (`Asia/Kolkata`, `UTC`, `America/New_York` DST), and an optional disabled-by-default `SemanticCheckerInterface`.

Validate a specific campaign folder manually (standalone):
```powershell
.\.venv\Scripts\python.exe SMS_Automation\integrations\run_validation.py --campaign-dir campaign_YYYYMMDD_HHMMSS
```
Each campaign produces:
- `SMS_Automation/reports/<campaign_folder>/test_report.html` (with character-level `<del>`/`<ins>` diff highlighting and masked phone numbers like `+91XXXXXX1234`)
- `SMS_Automation/reports/<campaign_folder>/junit_report.xml` (for Jenkins Test Trend graph)
- `SMS_Automation/reports/<campaign_folder>/validation_summary.json`
- `SMS_Automation/reports/trend_dashboard.html` (static trend dashboard across all SQLite executions)
- Structured JSON logs (`integrations/logging_utils.py`) include `campaign_id` and `execution_id` in every line; optional Slack/SMTP failure alerts (`send_failure_alert`) are disabled by default.

---

## 12. Troubleshooting

- **Docker daemon not responding:** Open **Docker Desktop** from the Windows Start Menu, wait until the whale icon shows *Engine running*, then run `docker compose up -d jenkins`.
- **Jenkins unreachable:** The watchdog automatically runs `integrations/run_validation.py` as a local fallback so reports are still generated.
- **Port 8000 already in use:** Change `APP_PORT` in `SMS_Automation/config/.env`.

---

## 13. VirtualNumberReceiver (Mailosaur & Twilio Inbound Logs)

`VirtualNumberReceiver` (`integrations/sms_receiver.py`) is a read-only, pluggable receiver that fetches inbound SMS from a virtual test number API and writes `received_sms.csv`. **It never sends any SMS.**

- **Mailosaur (`MailosaurVirtualNumberProvider`):**
  - Official docs: [Mailosaur API Guide](https://mailosaur.com/docs/api) and [Messages API](https://mailosaur.com/docs/api/messages).
  - **Endpoint:** `POST https://mailosaur.com/api/messages/search?server={server_id}` (with optional `receivedAfter` ISO 8601 query parameter).
  - **Auth:** HTTP Basic Auth over HTTPS using your API key as the username (`-u "api:YOUR_API_KEY"`), configured via `MAILOSAUR_API_KEY` and `MAILOSAUR_SERVER_ID` environment variables (never logged).
  - **Rate limits:** Plan-based monthly SMS usage limits and standard HTTP rate limiting apply per Mailosaur docs; exact numeric requests/second limit is **UNVERIFIED**.
- **Twilio Inbound Logs (`TwilioInboundLogProvider`):**
  - Plugs into the same `VirtualNumberProvider` interface using `GET /2010-04-01/Accounts/{AccountSid}/Messages.json?To={TWILIO_VIRTUAL_NUMBER}` (filtering for `direction` starting with `inbound`).
- **Configurable Matching (`metadata.json` `matching_rule`):**
  - `by_phone` (default): matches normalized digits of `to_phone` against `expected_sms.csv`.
  - `by_unique_name`: matches recipient name in `received_message`.
  - `by_test_token`: matches `test_token` (or `execution_id`) in `received_message`.
  - If more than one inbound message matches a single expected row, `VirtualNumberReceiver` flags it in `last_ambiguous_matches` (with masked phone numbers) instead of guessing.

