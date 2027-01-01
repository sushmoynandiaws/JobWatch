"""UI acceptance run. Copies public postings only; blocks external delivery and live scanning."""

import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

import uvicorn
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
store = TemporaryDirectory(ignore_cleanup_errors=True)
temp = Path(store.name) / "app.db"
base = "http://127.0.0.1:8963"
os.environ.update(
    DATABASE_URL="sqlite:///" + str(temp),
    PUBLIC_URL=base,
    SMTP_HOST="",
    TELEGRAM_BOT_TOKEN="",
    WORKERS="1",
)
from app import db, main, worker

src_db = root / "data/jobwatch.db"
if src_db.exists():
    with sqlite3.connect(src_db) as src, sqlite3.connect(temp) as dst:
        src.backup(dst)
db.init()
with sqlite3.connect(temp) as link:
    link.execute("PRAGMA foreign_keys=OFF")
    for table in (
        "deliveries",
        "notices",
        "reminders",
        "saved",
        "social_submissions",
        "agent_runs",
        "agent_watches",
        "user_briefings",
        "capture_events",
        "push_subscriptions",
        "employer_submissions",
        "user_vectors",
        "tokens",
        "audit",
        "users",
    ):
        link.execute(f"DELETE FROM {table}")
    link.execute("DELETE FROM jobs WHERE scope != 'public'")
    link.execute("DELETE FROM job_vectors WHERE job_id NOT IN (SELECT id FROM jobs)")
    link.execute("DELETE FROM analysis WHERE job_id NOT IN (SELECT id FROM jobs)")
    link.execute("PRAGMA foreign_keys=ON")
    link.commit()
worker.sync = lambda stop: None
server = uvicorn.Server(
    uvicorn.Config(main.app, host="127.0.0.1", port=8963, log_level="warning")
)
threading.Thread(target=server.run, daemon=True).start()
for _ in range(60):
    if server.started:
        break
    time.sleep(0.2)
out = root / "data" / "review"
out.mkdir(exist_ok=True)
with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome")
    context = b.new_context(
        viewport={"width": 1360, "height": 910},
        permissions=["notifications"],
        timezone_id="Asia/Dhaka",
    )
    pg = context.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.set_default_timeout(14000)

    def click(name):
        pg.get_by_role("button", name=name, exact=True).first.click()

    def capture(name):
        pg.mouse.move(1, 1)
        pg.locator(".toast").wait_for(state="hidden")
        pg.evaluate("document.fonts.ready")
        pg.wait_for_timeout(420)
        pg.screenshot(path=str(out / (name + ".png")))

    def fill(name, value):
        pg.locator(f'[name="{name}"]').fill(value)

    def notices():
        return pg.evaluate(
            "async()=>{const s=await navigator.serviceWorker.getRegistration();return s?(await s.getNotifications()).map(x=>x.title):[]}"
        )

    def wait_for_alert(title):
        for _ in range(70):
            if title in notices():
                return
            pg.wait_for_timeout(500)
        raise AssertionError((title, notices()))

    try:
        pg.goto(base, wait_until="networkidle")
        for w in [1360, 960, 820, 768, 390, 320]:
            pg.set_viewport_size({"width": w, "height": 910})
            assert pg.evaluate("document.body.scrollWidth <= window.innerWidth")
            if w in (1360, 390):
                capture("jobs-" + str(w))
        pg.set_viewport_size({"width": 1360, "height": 910})
        click("EN")
        click("Set preferences")
        fill("name", "Acceptance Test")
        fill("email", "acceptance@example.org")
        fill("password", "test-password-for-local-only")
        click("Create account")
        pg.locator('dialog .chips button[aria-pressed="true"]').filter(
            has_text="All subjects"
        ).wait_for()
        capture("subjects")
        click("CSE / IT")
        pg.locator('select[name="grade"]').select_option("9")
        click("Save preferences")
        pg.wait_for_url(base + "/#matches")
        pg.wait_for_selector("article.job")
        capture("matches")
        pg.get_by_label("Search jobs").fill("BITAC")
        pg.wait_for_selector("article.job")
        assert "Assistant Programmer" in pg.locator("article.job").first.inner_text()
        click("Assistant Programmer")
        pg.locator("dialog .evidence blockquote").filter(has_text="প্রোগ্রামার").wait_for()
        assert "OCR" in pg.locator("dialog .evidence").inner_text()
        assert (
            pg.locator("dialog .evidence a")
            .get_attribute("href")
            .endswith(".pdf#page=1")
        )
        capture("evidence")
        click("Close")
        click("Save job")
        pg.wait_for_selector('[aria-label="Save job"][aria-pressed="true"]')
        print("Live BITAC posting found, matched and bookmarked.", flush=True)
        click("Account")
        pg.locator("dialog").get_by_text("Notifications", exact=True).click()
        click("Turn on")
        click("Test enabled channels")
        wait_for_alert("Test notification")
        print("Browser test", notices(), flush=True)
        click("Close")
        click("Set reminder")
        value = datetime.now(ZoneInfo("Asia/Dhaka")) + timedelta(seconds=14)
        pg.locator("input[type=datetime-local]").fill(
            value.strftime("%Y-%m-%dT%H:%M:%S")
        )
        capture("schedule")
        click("Save reminder")
        pg.wait_for_selector("aside .reminder")
        click("Reminders")
        pg.get_by_text("Scheduled", exact=False).first.wait_for()
        pg.reload(wait_until="networkidle")
        pg.wait_for_selector(".reminder")
        capture("reminders")
        print("Schedule persisted through refresh", flush=True)
        wait_for_alert("Reminder · Assistant Programmer")
        print("Reminder read from Chrome", notices(), flush=True)
        click("Inbox")
        pg.get_by_text("Reminder · Assistant Programmer", exact=True).first.wait_for()
        capture("inbox")
        click("Matches")
        click("Edit preferences")
        click("CSE / IT")
        pg.locator('select[name="sector"]').select_option("govt")
        fill("location", "Dhaka")
        fill("keywords", "অর্থনীতি")
        fill("degree", "Economics")
        fill("cgpa", "3.60")
        click("Save preferences")
        pg.locator("button.jobTitle").filter(
            has_text="Institute of Business Administration"
        ).click()
        assert "CGPA ≥ 3.50" in pg.locator("dialog .matchline").inner_text()
        assert "Economics" in pg.locator("dialog .evidence blockquote").inner_text()
        capture("iba")
        click("Close")
        print("Bangla keyword and CGPA matched English IBA PDF", flush=True)
        click("Edit preferences")
        pg.locator('select[name="sector"]').select_option("private")
        fill("location", "")
        fill("degree", "")
        fill("cgpa", "")
        fill("keywords", "")
        fill("customSubjects", "আন্তর্জাতিক সম্পর্ক")
        click("Agriculture")
        click("Save preferences")
        pg.get_by_label("Search jobs").fill("Youth-hub")
        pg.locator("button.jobTitle").filter(has_text="Youth-hub").first.click()
        assert "PDF · p.2" in pg.locator("dialog .matchline").inner_text()
        assert "AI quote verified" in pg.locator("dialog .evidence").inner_text()
        assert (
            "International Relations"
            in pg.locator("dialog .evidence blockquote").inner_text()
        )
        capture("actionaid")
        click("Close")
        pg.locator("button.signal").click()
        pg.locator("dialog .evidence").filter(has_text="Local Qwen").wait_for()
        capture("coverage")
        click("Close")
        click("Edit preferences")
        assert (
            pg.locator('input[name="customSubjects"]').input_value() == "আন্তর্জাতিক সম্পর্ক"
        )
        click("All subjects")
        assert pg.locator('input[name="customSubjects"]').input_value() == ""
        pg.locator('select[name="sector"]').select_option("all")
        pg.locator('select[name="grade"]').select_option("0")
        click("Save preferences")
        pg.locator("dialog").wait_for(state="hidden")
        with db.Session() as tx:
            count = len(worker.open_jobs(tx))
        assert int(pg.locator(".sectionhead h2 em").first.inner_text()) == count
        print("All subjects matched the entire public catalogue", count, flush=True)
        click("বাংলা")
        click("পছন্দ বদলান")
        pg.locator('dialog .chips button[aria-pressed="true"]').filter(
            has_text="সব বিষয়"
        ).wait_for()
        capture("all-subjects-bn")
        click("Close")
        click("EN")
        click("Edit preferences")
        pg.set_viewport_size({"width": 390, "height": 905})
        assert pg.locator("dialog").evaluate("el=>el.scrollWidth<=el.clientWidth")
        click("Close")
        pg.set_viewport_size({"width": 1360, "height": 910})
        print(
            "ActionAid PDF, verified local AI quote and source dashboard passed",
            flush=True,
        )
        # M5 checks: Saved pipeline selector, Capture post dialog, and AI Job Scout dialog
        click("Saved")
        pg.locator('select[aria-label="Application status"]').first.select_option(
            "preparing"
        )
        click("Capture post")
        pg.locator("dialog").wait_for(state="visible")
        capture("capture-modal")
        click("Close")
        click("Explore")
        click("AI Job Scout")
        pg.locator("dialog").wait_for(state="visible")
        capture("scout-modal")
        click("Close")
        with db.Session.begin() as tx:
            u = tx.query(db.User).one()
            u.admin = True
            assert tx.query(db.Notice).filter_by(kind="reminder").count() == 1
        pg.reload(wait_until="networkidle")
        click("Account")
        click("Admin console")
        pg.wait_for_selector(".adminrow")
        click("Plans")
        pg.wait_for_selector(".admin .cols")
        capture("admin")
        click("Sources")
        pg.get_by_role("button", name="Add dynamic source", exact=True).wait_for()
        click("Submissions")
        pg.get_by_role("heading", name="Submissions", exact=True).wait_for()
        pg.set_viewport_size({"width": 390, "height": 905})
        assert pg.evaluate("document.body.scrollWidth <= window.innerWidth")
        print("Admin console verified. JS errors:", errors, flush=True)
        assert not errors
    except Exception:
        print("PAGE", pg.locator("body").inner_text()[:470], errors, flush=True)
        capture("failure")
        raise
    finally:
        b.close()
        server.should_exit = True
