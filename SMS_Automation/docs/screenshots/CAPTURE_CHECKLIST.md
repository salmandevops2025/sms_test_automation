# Screenshot Capture Checklist

Playwright is not installed in `.venv`, so real browser/desktop screenshots should be captured manually and saved in `SMS_Automation/docs/screenshots/` using the exact filenames below.
Before capturing, ensure **phone numbers are masked** and **no secrets** (`config/.env`, API keys, Twilio SIDs, or Jenkins tokens) are visible.

| # | Filename | What to Capture | Exact URL or Command |
|---|----------|-----------------|----------------------|
| 01 | `01_portal_home.png` | Campaign Web Portal home & Create Campaign form | Open `http://127.0.0.1:8000` |
| 02 | `02_csv_upload_and_execution.png` | CSV upload confirmation & campaign execution status | Submit form on `http://127.0.0.1:8000` and click **Execute** |
| 03 | `03_input_folder_ready.png` | Input folder showing `expected_sms.csv`, `received_sms.csv`, `metadata.json`, `READY` | `explorer SMS_Automation\input\campaign_20261220_181602` |
| 04 | `04_watchdog_log.png` | Watchdog log detecting folder & triggering Jenkins | `Get-Content SMS_Automation\logs\watchdog.log -Tail 15` |
| 05 | `05_jenkins_pipeline_and_security.png` | Jenkins Pipeline Stage View & Console Output (`pip-audit` + `gitleaks`) | Open `http://127.0.0.1:8080/job/sms-campaign-validation/60/console` |
| 06 | `06_html_report_pass.png` | HTML report for passing campaign (`CMP-1001`, 6/6 PASS) | Open `SMS_Automation\reports\campaign_20261220_181602\test_report.html` |
| 07 | `07_html_report_fail_diff.png` | HTML report for failing campaign showing `January 20` vs `January 21` diff | Open `SMS_Automation\reports\campaign_20261220_181613\test_report.html` |
| 08 | `08_trend_dashboard.png` | Static Trend Dashboard with inline SVG charts | Open `http://127.0.0.1:8000/dashboard` |
| 09 | `09_pytest_summary_terminal.png` | Terminal showing `pytest -v -rxs` summary | `.\.venv\Scripts\python.exe -m pytest SMS_Automation\tests -v -rxs` |
