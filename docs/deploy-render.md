# Deploying JobWatch BD for Free (Render Free + Neon/Supabase PostgreSQL)

This guide deploys **JobWatch BD** at **\$0/month with no credit card** using:

- **App Host:** Render Free Web Service (Docker, 750 free hours/month, Singapore region closest to Bangladesh)
- **Database:** Neon.tech or Supabase Free PostgreSQL (persistent across restarts)
- **24/7 Keep-Awake:** Free `cron-job.org` or UptimeRobot ping every 10 minutes to `/health`

---

## Step 1 — Create a Free PostgreSQL Database (No Card Required)

Choose either **Neon.tech** (recommended, easiest) or **Supabase**:

### Option A: Neon.tech (Recommended)
1. Sign up free at [neon.tech](https://neon.tech) (GitHub/Google login, no card).
2. Create a project (choose **Singapore** region if available).
3. Copy the **Connection String** (looks like `postgresql://neondb_owner:...@ep-xxx.aws.neon.tech/neondb?sslmode=require`).
   - JobWatch BD automatically converts `postgresql://` and `postgres://` to `postgresql+psycopg://` for SQLAlchemy + psycopg v3.

### Option B: Supabase
1. Sign up free at [supabase.com](https://supabase.com) and create a project (**Southeast Asia / Singapore**).
2. Go to **Connect -> Connection String -> Transaction / Session Pooler** (Session Pooler recommended for persistent FastAPI connections, IPv4-compatible) and copy the `postgresql://...` URI.

---

## Step 2 — Push Code to GitHub

From `e:\Job Search`:

```powershell
git init
git add .
git commit -m "Deploy JobWatch BD on Render Free"
```

Create a **private or public** GitHub repository and push your branch (`main`).
> Never commit `.env` or `data/jobwatch.db` — `.gitignore` and `.dockerignore` already exclude them.

---

## Step 3 — Deploy on Render Free (No Card Required)

1. Sign in to [render.com](https://render.com) with GitHub.
2. Click **New -> Blueprint** and connect your GitHub repository (Render automatically reads [render.yaml](../render.yaml) and [Dockerfile](../Dockerfile)).
   - Or choose **New -> Web Service -> Docker**, set Plan to **Free**, Region to **Singapore**, and Health Check Path to `/health`.
3. Paste your Neon/Supabase connection string into **`DATABASE_URL`**.
4. Leave the other optional secrets blank for now and click **Apply / Deploy**.
5. Once live, open `https://<your-service>.onrender.com/health` — you should see:
   ```json
   {"ok":true,"service":"jobwatch-bd","semantic":false,"ai_gateway":"off","search_provider":"off"}
   ```
   - `PUBLIC_URL` does **not** need to be set manually unless you attach a custom domain — JobWatch BD automatically reads Render's `RENDER_EXTERNAL_URL`.

---

## Step 4 — Promote Your Account to Administrator (No SSH Needed)

Render Free does not include SSH Shell access, so JobWatch BD supports a safe one-time bootstrap:

1. Open your live site `https://<your-service>.onrender.com` and **Sign up** with your email and password.
2. In Render Dashboard -> **Environment**, set:
   - `BOOTSTRAP_ADMIN_EMAIL` = `your-registered-email@example.com`
3. Save changes (Render restarts once and promotes your existing account to Admin, recording an Audit entry).
4. Refresh the site -> open **Account -> Admin console** to confirm Admin access.
5. **Remove `BOOTSTRAP_ADMIN_EMAIL`** from Render Environment Variables so the bootstrap stays off.

---

## Step 5 — Keep the Server Awake 24/7 (Free)

Render Free spins down after 15 minutes of inactivity, which pauses scheduled job scans, reminders, and Telegram polling. Because Render gives **750 free hours/month** (more than 744 hours in a 31-day month), one ping every 10 minutes keeps one service awake all month for free:

1. Create a free account on [cron-job.org](https://cron-job.org) or [uptimerobot.com](https://uptimerobot.com).
2. Add a monitor targeting `https://<your-service>.onrender.com/health` (`GET` or `HEAD`) every **10 minutes**.

---

## Step 6 — Optional Free AI, Web Search, Telegram & Email Upgrades

Add any of these in **Render Dashboard -> Environment** whenever you want them:

### Free Hosted AI (for AI Career Pages, AI Job Scout & FB Capture)
Use **Google Gemini Flash** (OpenAI-compatible endpoint, free tier in Google AI Studio) or **Groq**:
- `JOB_AI_PROVIDER` = `openai`
- `JOB_AI_URL` = `https://generativelanguage.googleapis.com/v1beta/openai/chat/completions`
- `JOB_AI_KEY` = your Gemini API key
- `JOB_AI_MODEL` = `gemini-2.5-flash` (or `gemini-2.0-flash`)
- `JOB_AI_LIMIT` = `6`

### Open-Web AI Job Scout (Google-like Web Search)
- `SEARCH_PROVIDER` = `serper` (2,500 free searches at [serper.dev](https://serper.dev)) or `tavily` (1,000/month free at [tavily.com](https://tavily.com))
- `SEARCH_API_KEY` = your API key
- `SEARCH_DAILY_BUDGET` = `100`

### Interactive Telegram Bot (100% Free)
1. Message `@BotFather` on Telegram -> `/newbot` -> copy the token and bot username (without `@`).
2. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_BOT_NAME` in Render Environment.

### Email alerts
- Render Free blocks outbound SMTP on ports 25, 465 and 587. Set `SMTP_FROM` to a verified sender and either `RESEND_API_KEY` or `BREVO_API_KEY` in the Render service environment for HTTPS delivery. Other hosts can use authenticated SMTP.
- Enable email in JobWatch and verify the recipient using the emailed code. An unverified recipient cannot receive job alerts.
- Keep `CRAWLER_QUEUE_ONLY=1` on GitHub Actions only. The scheduled workflow queues eligible notifications in the shared database. The Render process sends them. Keep provider keys on Render and leave `WORKERS=1` there.
- A healthy deployment reports its Git revision and channel readiness at `/health`. A provider acknowledgement means the provider accepted a message. It does not prove inbox arrival.

---

## Memory Notes for 512 MB Render Free

- `JOB_SEMANTIC=0` is enabled by default in `Dockerfile` and `render.yaml`, saving ~300 MB RAM by skipping the local ONNX E5 model. Bilingual keyword, subject alias, degree, CGPA, experience, circular OCR, AI Scout, and social capture all run normally.
- If a very large scanned circular ever causes tight memory on 512 MB, you can also set `JOB_OCR_BACKGROUND=0` in Render Environment (on-demand Facebook screenshot capture still remains active).
