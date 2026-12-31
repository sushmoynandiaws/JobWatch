# JobWatch BD

Bangladesh job discovery for multiple accounts. The current app supersedes the static architecture.html and demo.html sketches.

## Start locally on Windows

Install Node 24 and uv. Double-click **Start.cmd**, then visit [JobWatch BD](http://127.0.0.1:8765). The first start installs packages. On a fresh database, allow the first scan to finish. Close the server to stop scheduled scans and alerts. Restarting preserves accounts and pending events.

For a manual build from the project root, run the following commands.

```powershell
rtk proxy uv sync --locked
rtk proxy npm --prefix ocr ci --ignore-scripts
rtk proxy uv run --locked python -m app.semantic
rtk proxy uv run --locked python -m app.local_ai
rtk proxy npm --prefix web ci
rtk proxy npm --prefix web run build
rtk proxy uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8765
```

## Use the MVP

1. Browse listings in Bangla or English. Select a job title to open source information. The source link is the place to confirm eligibility, deadline and the actual application process.
2. New profiles start with **All subjects** (সব বিষয়), all sectors and any grade. This includes listings without a known category. Select one or more of the 19 groups or type your own subjects, separated by commas. Any selected or typed subject can match. The All subjects button clears both lists. Other filters remain in effect. Optional keywords require a separate match. Grade applies only to government listings. Degree, four-point CGPA and years of experience are optional.
3. Save the preference. Existing openings populate your inbox. New matching roles trigger notifications on the channels you enable. Initial matching avoids external mail floods. Multiple discoveries within one scan are grouped for external delivery.
4. Select the calendar by any role and choose an exact future Dhaka time, or a relative date at 09:00. You can set multiple reminders. Delete a pending reminder from Reminders. Date-only posts may close during the last day, so set an early alert.
5. Use the account menu to enable notifications and test enabled channels. Browser alerts require permission and an open, signed-in tab. Notifications sent while away stay in the inbox. The latest 250 are displayed.

## Check an AI match

Open Matches and select a job. The detail view lists matching terms, uncertainties and the public excerpt when available. For example, while the current IBA lecturer notice is open, try government grade 9, Dhaka, keyword অর্থনীতি, major Economics and CGPA 3.60. The subject appears in the PDF. The card links to the original page. Confirm all qualifications there, including school results, age and degree level.

Unknown requested fields, alternative criteria and semantic-only suggestions appear under **Needs review**. Enable **Include matches that need review in alerts** to receive those alongside normal alerts. A definite mismatch with a parsed minimum is excluded from Matches. Browse all listings in Explore. An OCR score measures text recognition quality.

The first start downloads the pinned [multilingual E5 model](https://huggingface.co/Xenova/multilingual-e5-small) and verifies its files. OCR uses local Bangla and English language packs. The app can continue with keyword matching if the embedding model is unavailable. Open the feed count to see indexing progress. See [architecture](docs/architecture.md) and [live checks](docs/verification.md) for coverage and limits.

## AI Gateway

Windows x64 uses JOB_AI_PROVIDER=local by default. Start.cmd provisions the pinned [llama.cpp CPU runtime](https://github.com/ggml-org/llama.cpp/releases/tag/b13368) and [Qwen2.5 0.5B Instruct](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF), about 519 MB together. Downloads are checksum-verified under data/gateway. The server listens only on this computer with a temporary key during a document batch. It receives public excerpts and proposes short degree quotations. The app verifies text before display. Missing binaries or an invalid answer leave rule-based extraction and OCR available. Set JOB_AI_PROVIDER=off to disable the model server.

For a hosted gateway, copy .env.example to .env, configure the relevant variables and restart. Hosted inference is opt-in. Requests include only the public position and selected extracts. JOB_AI_LIMIT defaults to 40 local or 2 hosted calls per scan. Use 0 to disable calls.

- For an OpenAI-compatible gateway, set JOB_AI_PROVIDER=openai, JOB_AI_URL to the full HTTPS chat completions endpoint, JOB_AI_MODEL to the model identifier, and JOB_AI_KEY to the bearer key. For [Cloudflare unified chat completions](https://developers.cloudflare.com/ai-gateway/usage/chat-completion/), use the gateway's /compat/chat/completions endpoint and provider/model identifier. Set CF_AIG_TOKEN for additional gateway authentication when needed.
- For a Messages-compatible endpoint use JOB_AI_PROVIDER=anthropic, ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN and ANTHROPIC_MODEL. This mode sends bearer authentication.
- A hosted content-blocked reply stops further gateway submissions in that batch. The reader continues with local extraction and records the rejection. The same blocked document is skipped on unchanged rechecks. No paid provider is enabled. A provider-side block requires the provider to allow the intended use.

## Administrator

Register your own account first. On the server computer launch **Manage Admin.cmd** or run `rtk proxy uv run --locked python -m app.admin`. Enter the exact registered email and confirm the account. Refresh, then choose **Account → Admin console**. There is no default admin password. Do not promote any untrusted account.

- **Users** grants Free or Pro with optional 30 or 365 day expiry and enables or suspends access. Suspending invalidates sessions.
- **Plans** sets an active reminder cap (0 means unlimited) and external channel access. Both plans start unrestricted. Existing reminders survive a downgrade. No prices, charges, checkout, or automatic renewals are enabled.
- **Sources** shows each monitor's result and permits an on-demand scan.
- **Activity** shows administrative changes and external delivery counts. Accepted means submission to the provider, not proof of reading.

## External channels

Copy .env.example to .env, enter server values locally, then restart. Do not send secrets in chat or commit .env. Each recipient must opt in.

- **Email** requires SMTP_HOST, SMTP_PORT, SMTP_FROM and usually SMTP_USER and SMTP_PASSWORD. Use starttls or ssl. The user enables Email and pastes the short-lived verification token from their mailbox into the same signed-in account.
- **Telegram** requires TELEGRAM_BOT_TOKEN and TELEGRAM_BOT_NAME without @. Use a dedicated polling bot with no webhook or other consumer. Each user opens their own 15-minute start link, then presses Start in a private chat. The bot binds that chat to the signed-in account. Use /stop to disconnect.
- **Browser** needs localhost or HTTPS and an open tab. Permission is local to the browser. This version does not run closed-browser Web Push.
- **Inbox** persists without external keys. If delivery fails, the dispatcher retries with increasing delays, up to five attempts. Remote providers may duplicate a submission after a crash between acceptance and acknowledgement.

## Project layout

| Path | Purpose |
|---|---|
| app/main.py | HTTP routes, account security, preferences, plans and admin actions |
| app/db.py | SQLAlchemy tables, SQLite or PostgreSQL connection |
| app/sources.py | Public HTML source readers and bilingual date conversion |
| app/attachments.py, app/circular.py, app/pdf_reader.py, ocr/ | Per-site discovery, LangGraph, PDF text, page rendering and bilingual OCR |
| app/local_ai.py, app/gateway.py, app/enrichment.py | Model calls, verified quotes, document batches and shared cache |
| app/semantic.py, app/matching.py | Local topic retrieval, subject aliases, profile checks and review flags |
| app/worker.py | Scheduled imports, deadline changes, matching and reminders |
| app/messaging.py | Outbox, SMTP, Telegram and verification |
| web/src | React and TypeScript user and admin interfaces |
| tests | Isolated API, mail, bot and browser workflows |
| docs/architecture.md | Multi-account architecture and operating limits |

## Checks

```powershell
rtk proxy uv run pytest -q
rtk proxy npm --prefix web run build
rtk proxy uv run --with playwright python tests/browser_smoke.py
```

The browser check needs Chrome and a completed local scan with the current BITAC Assistant Programmer, DU IBA lecturer and ActionAid Youth-hub notices. It copies public jobs, sources and analyses to a temporary database, disables external delivery, creates a test account and checks a Chrome notification. Screenshots go to data/review. Set TEST_LIVE_CATALOG=1 for pytest to replay those examples, including local SMTP and simulated Telegram. Replace dated examples after they close.

## Deployment boundary

This is a locally running multi-account MVP. Keep one Uvicorn process because its scheduler and polling bot are in-process. See the architecture notes for the path to a public deployment. The local instance and its data directory are private to this computer.
#   J o b W a t c h  
 