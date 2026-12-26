# SMS_Automation — Complete Project Documentation

> **Document Date:** December 20, 2026  
> **Project Location:** `SMS_Automation/`  
> **Mode Verified:** Simulation Mode (`simulated: true` — no real SMS delivered during automated runs)

---

## 1. Purpose and Problem Statement

In healthcare and appointment-based workflows (similar to Luma Health), teams send personalized SMS reminders such as:
> *"Hi {name}, your appointment is scheduled for {appointment_date} at {appointment_time}."*

### The Manual Process Being Replaced
Without automation, verifying a campaign requires a QA engineer to:
1. Open the campaign tool and create a campaign.
2. Upload a CSV of recipients and schedule/send the messages.
3. Open a test phone (or carrier logs) and read each received SMS **by eye**.
4. Manually compare the received text against the expected template for every recipient to spot missing messages, duplicates, wrong dates/times, or broken characters.

This manual check is slow, impossible to repeat reliably at 100–10,000 recipients, and leaves no structured audit trail. **SMS_Automation** automates steps 1–4 locally using free, open-source tools, while keeping real paid SMS gated behind explicit approval and environment variables.

---

## 2. Architecture

```mermaid
flowchart LR
    A["Web Portal (FastAPI)<br/>127.0.0.1:8000"] --> B["SMS Gateway<br/>(Mock / Twilio / Fast2SMS / playSMS)"]
    B --> C["Atomic Storage<br/>expected_sms.csv + received_sms.csv + metadata.json + READY"]
    C --> D["Watchdog Service<br/>(Polls input/ & tracks SQLite)"]
    D --> E["Jenkins Pipeline (Docker)<br/>127.0.0.1:8080"]
    E --> F["Security Scans<br/>pip-audit + gitleaks"]
    F --> G["Pytest + Validator<br/>(validator.py)"]
    G --> H["HTML Report & JUnit XML<br/>(reports/<campaign>/)"]
    G --> I["Static Trend Dashboard<br/>(reports/trend_dashboard.html)"]
```

### Component Flow Explained
- **Web Portal (`campaign_app.py`):** Local browser UI and REST API to create campaigns, upload recipient CSVs, execute runs, and receive inbound/status webhooks.
- **SMS Gateway (`sms_gateway.py`):** Sends outbound messages. Defaults to `MockSMSGateway` (free simulation with optional fault injection). Real providers (`TwilioSMSGateway`, `Fast2SMSGateway`, `PlaySMSGateway`) are disabled unless explicitly enabled.
- **Atomic Storage (`storage.py`):** Writes `expected_sms.csv`, `received_sms.csv`, and `metadata.json` safely, and creates the `READY` marker file only after all files are complete.
- **Watchdog Service (`watchdog_service.py`):** Monitors `input/` for `READY`, validates metadata, records idempotency keys in SQLite (`logs/sms_automation.db`), and triggers Jenkins via authenticated API (with retry/backoff and a dead-letter `input/_failed/` folder).
- **Jenkins Pipeline (`Jenkinsfile`):** Runs inside Docker (`sms-jenkins` on `localhost:8080`) with security enabled. Runs `pip-audit` and `gitleaks`, executes `run_validation.py`, and archives HTML/JUnit reports.
- **Validator (`validator.py`):** Compares `expected_sms.csv` vs `received_sms.csv` by `(campaign_id, execution_id, recipient_id)`, masks phone numbers, computes character-level diffs, and writes `validation_summary.json`.
- **HTML Report & Trend Dashboard (`conftest.py`, `reporting.py`):** Generates per-campaign `test_report.html` (with an inline static Expected vs Received table) and updates `trend_dashboard.html` with inline SVG charts.

---

## 3. What Was Built

| Component | File | Purpose | Status |
|---|---|---|---|
| Campaign Web Portal & API | `integrations/campaign_app.py` | UI (`/`), dashboard (`/dashboard`), campaign API, CSV upload, webhooks | **Working** |
| Mock SMS Gateway | `integrations/sms_gateway.py` | Simulated outbound/received SMS with seeded fault injection | **Working** |
| Twilio SMS Gateway | `integrations/sms_gateway.py` | Real SMS via Twilio REST API (`TWILIO_LIVE_ENABLED=false` by default) | **Optional** (live disabled by default) |
| Fast2SMS Gateway | `integrations/sms_gateway.py` | India Quick SMS (`route=q`) via Fast2SMS API (`FAST2SMS_ENABLED=false`) | **Optional** (live **NOT VERIFIED**) |
| playSMS Gateway | `integrations/sms_gateway.py` | Optional local playSMS webservice integration (`PLAYSMS_ENABLED=false`) | **Optional** (mock-tested only) |
| WhatsApp Gateway | — | Not present in `sms_gateway.py` (only SMS gateways exist) | **Not Present** |
| Manual CSV Receiver | `integrations/sms_receiver.py` | Imports real/manual `received_sms.csv` records (Option 3) | **Working** |
| Webhook Receiver | `integrations/sms_receiver.py` | Captures inbound provider webhooks (`X-Twilio-Signature` verified) | **Working** (local; needs tunnel for public Twilio) |
| Android ADB Receiver | `integrations/sms_receiver.py` | Reads SMS from authorized Android device/emulator via `adb` | **Not Verified** (emulator test skipped/known issue) |
| Fault Injection Engine | `integrations/fault_injector.py` | Injects 12 deterministic faults from YAML/JSON/API | **Working** |
| SQLite State Store | `integrations/db.py` | WAL-mode SQLite DB (`campaigns`, `executions`, `delivery_status`, `suppression_list`, etc.) | **Working** (host); read/write skipped gracefully inside Docker if bind-mount WAL hits `disk I/O error` |
| Atomic File Storage | `integrations/storage.py` | Writes CSVs/metadata atomically and creates `READY` marker | **Working** |
| Watchdog Service | `integrations/watchdog_service.py` | Watches `input/`, triggers Jenkins with retry/backoff & dead-letter queue | **Working** |
| Validation Engine | `integrations/validator.py` | Compares expected vs received, diffs, fuzzy match, normalization, phone masking | **Working** |
| India Compliance | `integrations/india_compliance.py` | DLT metadata/template validation, GSM-7 vs UCS-2 segment counter, STOP suppression | **Working** (DLT rules **UNVERIFIED** against live operator) |
| Appointments & 2-Way Replies | `integrations/appointments.py` | Multi-step reminder state machine (`CONFIRMED`, `RESCHEDULED`, `CANCELLED`) & reply parsing | **Working** |
| Reporting & Dashboard | `integrations/reporting.py` | Phone masking, char diffs, static SVG `trend_dashboard.html`, optional SMTP/Slack alerts | **Working** (alerts disabled by default) |
| Jenkins JCasC & Docker | `config/jenkins.yaml`, `config/plugins.txt`, `docker-compose.yml`, `Jenkinsfile` | Jenkins 127.0.0.1:8080 with security, JCasC, `disableConcurrentBuilds()`, HTML Publisher, JUnit | **Working** |
| Security Scans | `Jenkinsfile`, `.githooks/pre-commit`, `.gitleaks.toml` | `pip-audit` + `gitleaks` (fail-closed) on every build and git commit | **Working** |

---

## 4. How to Use (Step-by-Step Windows Commands)

Run all commands from the repository root (`e:\Projects\Sms_test_automation`).

### 4.1 Start Services
1. **Start Jenkins (Docker):**
   ```powershell
   docker compose -f SMS_Automation\docker-compose.yml up -d
   ```
2. **Start the Campaign Web Portal (Terminal 1):**
   ```powershell
   .\.venv\Scripts\python.exe SMS_Automation\integrations\campaign_app.py
   ```
3. **Start the Watchdog Service (Terminal 2):**
   ```powershell
   .\.venv\Scripts\python.exe SMS_Automation\integrations\watchdog_service.py
   ```

### 4.2 Create, Upload CSV, Schedule, and Execute via Portal
1. Open `http://127.0.0.1:8000` in your browser.
2. Fill in **Campaign ID** (e.g., `CMP-1001`), **Campaign Name**, **SMS Template**, and optional **Scheduled Time**.
3. Upload a CSV file (must include `recipient_id`, `phone_number`, and template placeholders; supports UTF-8/BOM, UTF-16 BOM, `cp1252`, `,`/`;`/`\t`, and automatically ignores trailing blank rows).
4. Click **Save Campaign**, then click **Execute** next to the campaign.
5. **Find the output folder:** Look in `SMS_Automation\input\campaign_YYYYMMDD_HHMMSS\` for `expected_sms.csv`, `received_sms.csv`, `metadata.json`, and `READY`.
6. **Watch Jenkins:** Open `http://127.0.0.1:8080/job/sms-campaign-validation/` — the watchdog triggers a build automatically.
7. **Open the Reports:**
   - Per-campaign HTML report: `SMS_Automation\reports\campaign_YYYYMMDD_HHMMSS\test_report.html` (also archived in Jenkins under **SMS Validation HTML Report**).
   - Trend dashboard: `http://127.0.0.1:8000/dashboard` or `SMS_Automation\reports\trend_dashboard.html`.

### 4.3 Standalone Fallback (Without Jenkins)
If Jenkins is stopped, run validation directly:
```powershell
.\.venv\Scripts\python.exe SMS_Automation\integrations\run_validation.py --campaign-dir campaign_20261220_181602
```

### 4.4 Run the Full Pytest Suite
```powershell
.\.venv\Scripts\python.exe -m pytest SMS_Automation\tests -v -rxs
```
*(Verified today: `78 passed, 4 skipped, 2 deselected in 19.25s`.)*

---

## 5. Test Data Used

### 5.1 Sample Campaign (`CMP-1001`)
- **Campaign ID:** `CMP-1001`
- **Campaign Name:** `Appointment Reminder`
- **Template:** `Hi {name}, your appointment is scheduled for {appointment_date} at {appointment_time}.`

### 5.2 Synthetic Recipients (`campaigns/sample_recipients.csv` & `CMP-1001`)
All phone numbers are synthetic and masked in documentation/reports:

| `recipient_id` | `name` | `phone_number` (Masked) | `appointment_date` | `appointment_time` |
|---|---|---|---|---|
| `REC-001` | `Salman` (or `Shaik` in updated CSV) | `+1XXXXXX1001` / `XXXXXX6033` | `January 20` / `Jan-22` | `10 AM` / `4:00 PM` |
| `REC-002`..`REC-006` | Synthetic patients | `+1XXXXXX1002`..`1006` | Synthetic dates | Synthetic times |

- **100-name dataset:** **NOT PRESENT** in the repository (`SMS_Automation/campaigns/`). A user-provided 100-row synthetic CSV in `Downloads\sample_recipients.csv` (`REC-001` to `REC-100`) was tested separately against `_parse_recipients_csv` (`100` rows parsed). Load tests (`test_load.py`) also generate 1,000 and 10,000 synthetic recipients in-memory.

### 5.3 The 12 Seeded Faults (`integrations/fault_injector.py`)
1. `drop_message` — Simulates carrier/gateway message loss (missing SMS).
2. `duplicate_message` — Simulates retry/double-send creating duplicate SMS.
3. `delay_message` — Simulates high delivery latency exceeding threshold.
4. `reorder_messages` — Simulates out-of-order delivery across recipients.
5. `truncate_message` — Simulates message cut off before the end.
6. `corrupt_encoding` — Simulates garbled characters (`\ufffd` / UTF-8/Latin-1 corruption).
7. `swap_name` — Simulates wrong patient name merged into template.
8. `swap_date` — Simulates wrong appointment date.
9. `swap_time` — Simulates wrong appointment time.
10. `wrong_phone_number` — Simulates SMS delivered to mismatched phone number.
11. `wrong_recipient_id` — Simulates corrupted/mismatched recipient identifier.
12. `wrong_execution_id` — Simulates cross-execution contamination.

### 5.4 Edge-Case Inputs Tested (`test_india_compliance.py` & `test_advanced_validation.py`)
- **Emoji:** `"Hi Salman, appointment confirmed ✅"` → verifies `UCS-2` encoding detection.
- **Telugu, Hindi, Urdu names:** `"Hi రమేష్..."`, `"Hi रमेश..."`, `"Hi سلمان..."` → verifies `UCS-2` detection and segment counting.
- **Long multi-segment Hindi text:** `"नमस्ते " * 15` → verifies multipart segmentation (`segments >= 2`).
- **Comma in SMS body (`test_android_receiver.py`):** Verifies ADB row parser preserves commas inside message text.
- **Property-based fuzzing (`test_tc028` with Hypothesis):** Generates random names, dates, times, Unicode, and long strings against personalization and validation.

---

## 6. Test Cases

> **Negative Unit Tests vs Campaign Validation:** Negative tests (`TC006`–`TC014`, `TC016`–`TC019`) **PASS** when `validator.py` successfully detects bad/missing/corrupted data. By contrast, live/dataset campaign validation (`test_campaign_execution.py`) **FAILS** whenever any real mismatch occurs so Jenkins marks the build `FAILURE`.

| Test ID / Name | File | What It Checks | Expected Result | Actual Result (Today) |
|---|---|---|---|---|
| `TC001`–`TC005` | `test_sms_validation.py` | Correct content, recipient, phone, date, time | PASS | **PASS** |
| `TC006`–`TC014` | `test_sms_validation.py` | Missing, duplicate, wrong content, unexpected, invalid recipient, missing/wrong campaign ID, empty msg, invalid CSV | PASS (defect detected) | **PASS** |
| `TC015` | `test_sms_validation.py` | Multiple recipients | PASS | **PASS** |
| `TC016`–`TC019` | `test_sms_validation.py` | Missing received file, duplicate recipient IDs, bad personalization, execution ID mismatch | PASS (defect detected) | **PASS** |
| `TC020` | `test_sms_validation.py` | Full successful campaign validation | PASS | **PASS** |
| `TC021`–`TC028` | `test_advanced_validation.py` | Normalization, fuzzy matching, LLM interface (disabled), timing tolerance, IST/UTC/US DST timezones, Hypothesis fuzzing | PASS | **PASS** |
| Fault Injection (15 tests) | `test_fault_injection.py` | All 12 individual faults, 100% fault matrix, seeded determinism, YAML profile loading | PASS | **PASS** |
| India Compliance (5 tests) | `test_india_compliance.py` | DLT metadata/template, GSM-7/UCS-2 & segmentation, DLR vs content separation, Twilio signature & STOP suppression | PASS | **PASS** |
| Multi-Step & Replies (3 tests) | `test_multistep_and_replies.py` | State transitions, `CANCELLED` terminal, idempotency, `C`/`R`/`STOP`/unknown reply handling | PASS | **PASS** |
| Provider Contracts (9 tests) | `test_provider_contracts.py` | Shared contract (`mock`, `playsms`, `twilio`, `fast2sms`), safety guards, prefix detection (`7` pass, `2` live tests skipped) | 7 PASS, 2 SKIPPED | **7 PASS, 2 SKIPPED** |
| Reporting & Security (6 tests) | `test_reporting.py` | Phone masking, char-level diff, trend dashboard, JUnit XML, JSON logging, API key never logged | PASS | **PASS** |
| Watchdog & SQLite (5 tests) | `test_watchdog.py` | SQLite WAL + migration, partial write, early `READY` dead-letter, Windows file lock, Jenkins down/recovery | PASS | **PASS** |
| CSV Upload (6 tests) | `test_csv_upload.py` | BOM, blank rows, missing column/ID, `cp1252`, `;` delimiter, case-insensitive headers, 100 rows | PASS | **PASS** |
| Android Receiver (4 tests) | `test_android_receiver.py` | Auth guard, device labeling, commas in body (`3` pass); live emulator pipeline (`1` skipped) | 3 PASS, 1 SKIPPED | **3 PASS, 1 SKIPPED** |
| Campaign Runner (1 test) | `test_campaign_execution.py` | Per-campaign dataset validation (skipped unless `--campaign-dir` is passed) | SKIPPED in default suite | **SKIPPED** |
| Load Tests (2 tests) | `test_load.py` | 1,000 and 10,000 synthetic recipients (`-m load`, deselected in default suite) | 2 PASS when run with `-m load` | **2 PASS** |

---

## 7. Real Results (Fresh Run — December 20, 2026)

### 7.1 Full Pytest Summary (`-v -rxs`)
Command: `.\.venv\Scripts\python.exe -m pytest SMS_Automation\tests -v -rxs`
```text
SKIPPED [1] SMS_Automation\tests\test_android_receiver.py:63: No running Android emulator attached
SKIPPED [1] SMS_Automation\tests\test_campaign_execution.py:44: --campaign-dir not provided
SKIPPED [1] SMS_Automation\tests\test_provider_contracts.py:153: LIVE_FAST2SMS_CONTRACT_TEST not enabled
SKIPPED [1] SMS_Automation\tests\test_provider_contracts.py:209: LIVE_SMS_CONTRACT_TEST not enabled
================ 78 passed, 4 skipped, 2 deselected in 19.25s =================
```
*(0 failed, 0 xfailed; 2 deselected are `@pytest.mark.load` tests.)*

### 7.2 Jenkins End-to-End Builds (Today)
| Build # | Campaign Folder | Execution ID | Result | Duration | Notes |
|---|---|---|---|---|---|
| **#60** | `campaign_20261220_181602` | `EXE-20261220_181602-90636A` | **SUCCESS** | 39,226 ms (39.2s) | `CMP-1001`, `6/6` passed (`pip-audit` + `gitleaks` passed) |
| **#61** | `campaign_20261220_181613` | `EXE-20261220_181613-D1A7A7` | **FAILURE** | 15,546 ms (15.5s) | Intentional date mismatch on `REC-001` (`+1XXXXXX1001`): `January 20` vs `January 21` (`edit_distance=1`, `similarity=0.9846`) |

### 7.3 Fault-Injection Matrix (`test_fault_matrix_100_percent_detection`)
| Fault | Expected Category | Detected |
|---|---|---|
| `drop_message` | `missing_messages` | **Yes** |
| `duplicate_message` | `duplicate_messages` | **Yes** |
| `delay_message` | `latency_violations` | **Yes** |
| `reorder_messages` | `order_violations` | **Yes** |
| `truncate_message` | `content_mismatches` | **Yes** |
| `corrupt_encoding` | `content_mismatches` | **Yes** |
| `swap_name` | `content_mismatches` | **Yes** |
| `swap_date` | `content_mismatches` | **Yes** |
| `swap_time` | `content_mismatches` | **Yes** |
| `wrong_phone_number` | `incorrect_recipients` | **Yes** |
| `wrong_recipient_id` | `missing_messages` | **Yes** |
| `wrong_execution_id` | `missing_messages` | **Yes** |

### 7.4 Load Test Throughput (Median of 3 Fresh Runs)
**Environment:** Python `3.14.6`, Windows `11-10.0.26300-SP0`, `8` CPUs.

| Scale | Stage | Run 1 | Run 2 | Run 3 | **Median** | **Median Throughput** |
|---|---|---|---|---|---|---|
| **1,000 rows** | SQLite batch insert | 0.1209s | 0.1506s | 0.1328s | **0.1328s** | **7,530 rows/s** |
| **1,000 rows** | Atomic CSV+READY write | 0.1492s | 0.1499s | 0.1759s | **0.1499s** | **6,673 rows/s** |
| **1,000 rows** | Validator (dict-indexed) | 0.0356s | 0.0228s | 0.0438s | **0.0356s** | **28,066 rows/s** |
| **10,000 rows** | SQLite batch insert | 0.2050s | 0.1982s | 0.2551s | **0.2050s** | **48,772 rows/s** |
| **10,000 rows** | Atomic CSV+READY write | 0.6176s | 0.4963s | 0.6610s | **0.6176s** | **16,192 rows/s** |
| **10,000 rows** | Validator (dict-indexed) | 0.3313s | 0.2888s | 0.3320s | **0.3313s** | **30,182 rows/s** |

### 7.5 Watchdog Timing (`logs/watchdog.log`)
- **Jenkins UP (Build #60, `campaign_20261220_181602`):**
  - Folder detected: `2026-12-20 18:16:02,976`
  - Jenkins triggered (HTTP 201): `2026-12-20 18:16:03,100` (**0.124s** trigger latency)
- **Jenkins UP (Build #61, `campaign_20261220_181613`):**
  - Folder detected: `2026-12-20 18:16:13,935`
  - Jenkins triggered (HTTP 201): `2026-12-20 18:16:14,023` (**0.088s** trigger latency)
- **Standalone Fallback (`run_validation.py` on `campaign_20261220_175506`):**
  - Pytest validation + HTML/JUnit generation: **0.51s**.

---

## 8. Screenshots

> Playwright is not installed in `.venv`, so numbered placeholders are provided below. Follow `docs/screenshots/CAPTURE_CHECKLIST.md` to capture and save them into `docs/screenshots/` with phone numbers masked and no secrets visible.

- `[SCREENSHOT 01: Portal home & Create Campaign form]` — `docs/screenshots/01_portal_home.png` (`http://127.0.0.1:8000`)
- `[SCREENSHOT 02: CSV upload & execution status]` — `docs/screenshots/02_csv_upload_and_execution.png` (`http://127.0.0.1:8000`)
- `[SCREENSHOT 03: Input folder with expected_sms.csv, received_sms.csv, metadata.json, READY]` — `docs/screenshots/03_input_folder_ready.png` (`SMS_Automation\input\campaign_20261220_181602`)
- `[SCREENSHOT 04: Watchdog log detecting folder and triggering Jenkins]` — `docs/screenshots/04_watchdog_log.png` (`SMS_Automation\logs\watchdog.log`)
- `[SCREENSHOT 05: Jenkins pipeline stage view & security scan console]` — `docs/screenshots/05_jenkins_pipeline_and_security.png` (`http://127.0.0.1:8080/job/sms-campaign-validation/60/console`)
- `[SCREENSHOT 06: Passing HTML report (CMP-1001, 6/6 PASS)]` — `docs/screenshots/06_html_report_pass.png` (`SMS_Automation\reports\campaign_20261220_181602\test_report.html`)
- `[SCREENSHOT 07: Failing HTML report showing January 20 -> January 21 diff]` — `docs/screenshots/07_html_report_fail_diff.png` (`SMS_Automation\reports\campaign_20261220_181613\test_report.html`)
- `[SCREENSHOT 08: Trend dashboard]` — `docs/screenshots/08_trend_dashboard.png` (`http://127.0.0.1:8000/dashboard`)
- `[SCREENSHOT 09: Terminal showing pytest -v -rxs summary]` — `docs/screenshots/09_pytest_summary_terminal.png`

---

## 9. Time Saving (Honest Method)

### 9.1 Comparison Table
| Step | Manual Effort | Automated Effort (Measured) |
|---|---|---|
| Create campaign & upload CSV | `[MANUAL ESTIMATE: to be filled by you]` | Portal/API upload (< 1s) |
| Generate expected & received test records | `[MANUAL ESTIMATE: to be filled by you]` | `0.1499s` (1,000 rows) / `0.6176s` (10,000 rows) |
| Trigger validation & security scans | `[MANUAL ESTIMATE: to be filled by you]` | Watchdog trigger: `0.088s–0.124s` |
| Compare expected vs received SMS | `[MANUAL ESTIMATE: to be filled by you]` | `0.0356s` (1,000 rows) / `0.3313s` (10,000 rows) |
| Generate HTML/JUnit report & dashboard | `[MANUAL ESTIMATE: to be filled by you]` | Full Jenkins build (6 msgs): `39.2s` (PASS) / `15.5s` (FAIL) |

### 9.2 Worked Formula (Placeholder Example)
```text
time saved per campaign = (recipients × minutes per manual check) - automated run time
```
*Placeholder example (using hypothetical 0.5 min/SMS for 100 recipients):* `(100 × 0.5 min) - 0.65 min = 49.35 minutes saved`.

Run the included script with **your own** manual estimate:
```powershell
.\.venv\Scripts\python.exe SMS_Automation\docs\time_saving_calculator.py --recipients 100 --minutes-per-check 0.5
```

### 9.3 Demonstrated Non-Time Benefits
- **Catches subtle errors:** Detects 1-character date/time typos (`January 20` vs `January 21`), missing messages, duplicates, and encoding corruption.
- **Repeatable:** Seeded fault injection produces identical test runs every time.
- **Auditable:** Generates a permanent per-campaign `test_report.html`, `validation_summary.json`, and `junit_report.xml`.

---

## 10. Limitations and What Is NOT Verified

- **Simulation vs Real Network:** Simulation mode (`simulated: true`) proves `validator.py` and the pipeline work; it does **not** prove real carrier SMS delivery.
- **Android Emulator Capture:** Marked as a **known issue / NOT VERIFIED** (`test_emulator_send_and_capture_pipeline` skipped when no emulator is attached; earlier emulator inbox capture was blocked by Android permissions).
- **Fast2SMS Claims:** Live Fast2SMS API delivery, whether `route=q` modifies/prefixes messages, and free-credit API eligibility are **UNVERIFIED** (no live paid account tested).
- **India DLT:** DLT template validation logic is implemented, but real operator/TRAI DLT registration and scrubbing are **UNVERIFIED**.
- **Contract Tests:** Mock-server tests for `playSMS`, `Twilio`, and `Fast2SMS` test **against our assumptions**, not live provider servers.

---

## 11. Path to Real Testing

1. **Android Phone / Emulator + Manual CSV Import (Free / Owned Device):**
   - Receive real SMS on a phone you own, export to `received_sms.csv` (Option 3), and drop into `input/` for automatic Jenkins validation.
2. **Twilio Virtual Number (Requires Paid/Trial Credits & Approval):**
   - Receive SMS from Luma/sender on a Twilio virtual number; export from Twilio Console/API into `received_sms.csv`, or expose `/api/webhooks/twilio/inbound` via an authenticated tunnel (requires explicit approval).
3. **Twilio / Fast2SMS Outbound (Requires Paid Credits, Explicit Approval, & India DLT for Indian Recipients):**
   - Set `TWILIO_LIVE_ENABLED=true` or `FAST2SMS_ENABLED=true`, add your own number to `*_APPROVED_TEST_NUMBERS`, and pass explicit approval.
4. **WhatsApp Sandbox:** Not implemented in `sms_gateway.py` (would require adding a new gateway subclass of `BaseSMSGateway`).

---

## 12. Appendix

### 12.1 Folder Structure
```text
SMS_Automation/
  campaigns/          # sample_recipients.csv, campaigns.json
  config/             # .env.example, jenkins.yaml, plugins.txt, fault_profiles.yaml, Dockerfile.jenkins
  docs/               # PROJECT_DOCUMENTATION.md, EXECUTIVE_SUMMARY.md, time_saving_calculator.py, screenshots/
  input/              # Timestamped campaign_YYYYMMDD_HHMMSS folders (+ _failed/ dead-letter)
  integrations/       # Core Python modules (portal, gateways, receivers, watchdog, validator, reporting)
  logs/               # sms_automation.db (SQLite), watchdog.log
  processed/          # Archived validated datasets
  reports/            # Per-campaign test_report.html, junit_report.xml, validation_summary.json, trend_dashboard.html
  tests/              # Pytest suite (TC001-TC028, faults, India, multi-step, contracts, watchdog, load, CSV)
  Jenkinsfile
  docker-compose.yml
  requirements.txt / requirements.lock
```

### 12.2 Environment Variable Names (No Values)
`SMS_MODE`, `APP_HOST`, `APP_PORT`, `PLAYSMS_ENABLED`, `PLAYSMS_URL`, `PLAYSMS_USERNAME`, `PLAYSMS_TOKEN`, `TWILIO_LIVE_ENABLED`, `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_API_KEY_SID`, `TWILIO_API_KEY_SECRET`, `TWILIO_FROM_NUMBER`, `TWILIO_APPROVED_TEST_NUMBERS`, `TWILIO_VALIDATE_SIGNATURE`, `FAST2SMS_ENABLED`, `FAST2SMS_API_KEY`, `FAST2SMS_APPROVED_TEST_NUMBERS`, `JENKINS_URL`, `JENKINS_USER`, `JENKINS_API_TOKEN`, `JENKINS_JOB_NAME`, `ANDROID_DEVICE_SERIAL`, `ANDROID_SMS_CAPTURE_AUTHORIZED`.

### 12.3 Glossary
- **Atomic Write:** Writing a file to a temporary name first and renaming it so readers never see a half-written file.
- **DLR (Delivery Receipt):** Carrier/provider status update (`queued`, `sent`, `delivered`, `failed`), tracked separately from message text matching.
- **DLT (Distributed Ledger Technology):** India's TRAI regulatory system requiring registered Entity IDs, Sender IDs, and SMS templates.
- **GSM-7 / UCS-2:** SMS character encodings. Standard English uses GSM-7 (160 chars/segment); emoji and Telugu/Hindi/Urdu switch to UCS-2 (70 chars/segment).
- **Idempotency:** Ensuring a repeated trigger or restart does not process or send the same execution twice.
- **JCasC:** Jenkins Configuration as Code (`config/jenkins.yaml`).
- **`READY` Marker:** An empty file created only after all CSVs and metadata in a campaign folder are complete.
- **Watchdog:** Background script that watches `input/` and triggers Jenkins automatically.

### 12.4 Troubleshooting (Top 10 Issues Met During This Build)
1. **Docker `sms-jenkins` unreachable:** Start Docker Desktop, then run `docker compose -f SMS_Automation\docker-compose.yml up -d`.
2. **SQLite `disk I/O error` inside Jenkins Docker:** SQLite WAL `-shm` fails across Windows-to-Linux bind mounts; `run_validation.py` now logs a warning and continues writing `validation_summary.json` without failing.
3. **Jenkins HTML Publisher shows blank/unstyled `pytest-html` table:** Jenkins CSP blocks inline JS; `conftest.py` now renders a static HTML Expected vs Received table in the summary.
4. **Concurrent folder drops overlapping in Jenkins:** Fixed via `disableConcurrentBuilds()` in `Jenkinsfile` and `jenkins_init.groovy`.
5. **Excel CSV upload failing with blank rows / BOM / `cp1252`:** `_parse_recipients_csv` now strips BOM, handles `cp1252`, auto-detects `;`/`\t`, and skips blank `,,,,` rows.
6. **UTF-16 decoding garbling `cp1252` bytes:** `_decode_csv_bytes` only uses `utf-16` when a UTF-16 BOM (`0xFF 0xFE` / `0xFE 0xFF`) is present.
7. **`gitleaks` scanning local `.env`:** Stopped mounting `.env` into Jenkins; Jenkins uses its credentials store and scans git-tracked files only.
8. **Pre-commit hook when Docker is down:** `.githooks/pre-commit` fails closed if `gitleaks` / Docker is unavailable.
9. **Missing `integrations` import in `conftest.py`:** `sys.path.insert` must run before `from integrations...`.
10. **Twilio trial / restricted key errors:** Ensure `TWILIO_LIVE_ENABLED=true`, recipient is in `TWILIO_APPROVED_TEST_NUMBERS`, and explicit approval is passed.
