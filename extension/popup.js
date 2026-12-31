"use strict";

const DEFAULT_SERVER = "https://jobwatch-bd.onrender.com";

const el = {
  settingsBox: document.getElementById("settingsBox"),
  serverUrl: document.getElementById("serverUrl"),
  clipperToken: document.getElementById("clipperToken"),
  toggleToken: document.getElementById("toggleToken"),
  saveSettings: document.getElementById("saveSettings"),
  settingsSaved: document.getElementById("settingsSaved"),
  captureMode: document.getElementById("captureMode"),
  clipForm: document.getElementById("clipForm"),
  rereadBtn: document.getElementById("rereadBtn"),
  jobTitle: document.getElementById("jobTitle"),
  jobUrl: document.getElementById("jobUrl"),
  jobText: document.getElementById("jobText"),
  autoRemind: document.getElementById("autoRemind"),
  submitPublic: document.getElementById("submitPublic"),
  submitBtn: document.getElementById("submitBtn"),
  statusBox: document.getElementById("statusBox"),
};

function normalizeServer(raw) {
  return String(raw || DEFAULT_SERVER)
    .trim()
    .replace(/\/+$/, "");
}

function isAllowedServer(server) {
  try {
    const parsed = new URL(server);
    if (parsed.protocol === "https:") return true;
    if (
      parsed.protocol === "http:" &&
      (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost")
    ) {
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

function setStatus(kind, lines, linkUrl) {
  el.statusBox.className = "status " + kind;
  el.statusBox.textContent = "";
  for (const line of lines) {
    const div = document.createElement("div");
    div.textContent = line;
    el.statusBox.appendChild(div);
  }
  if (linkUrl) {
    const a = document.createElement("a");
    a.href = linkUrl;
    a.target = "_blank";
    a.rel = "noreferrer";
    a.textContent = "Open Saved list in JobWatch BD ->";
    el.statusBox.appendChild(a);
  }
}

function clearStatus() {
  el.statusBox.className = "status";
  el.statusBox.textContent = "";
}

function warningText(code) {
  switch (code) {
    case "no_deadline":
      return "Note: No deadline detected; tentative +14 day date set.";
    case "low_ocr_confidence":
      return "Note: Low OCR confidence; verify extracted fields.";
    case "login_wall":
      return "Note: Link required sign-in; extracted from pasted text.";
    default:
      return "Note: " + code;
  }
}

async function readActiveTab() {
  clearStatus();
  try {
    const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
    const tab = tabs && tabs[0];
    if (!tab || !tab.id) return;
    if (tab.url && /^https:\/\//i.test(tab.url)) {
      el.jobUrl.value = tab.url;
    }
    if (
      tab.url &&
      /^(chrome|edge|about|chrome-extension):/i.test(tab.url)
    ) {
      el.captureMode.textContent = "Manual";
      return;
    }
    const results = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      files: ["content.js"],
    });
    const data = results && results[0] && results[0].result;
    if (data) {
      if (data.url && /^https:\/\//i.test(data.url)) {
        el.jobUrl.value = data.url;
      }
      if (data.text) {
        el.jobText.value = data.text;
      }
      if (data.mode === "selection") {
        el.captureMode.textContent = "Selection";
      } else if (data.mode === "article") {
        el.captureMode.textContent = "Post text";
      } else {
        el.captureMode.textContent = "Page text";
      }
    }
  } catch {
    el.captureMode.textContent = "Manual";
  }
}

async function init() {
  const stored = await chrome.storage.local.get([
    "serverUrl",
    "clipperToken",
    "pendingClip",
  ]);
  el.serverUrl.value = normalizeServer(stored.serverUrl || DEFAULT_SERVER);
  el.clipperToken.value = stored.clipperToken || "";
  if (!stored.clipperToken) {
    el.settingsBox.open = true;
  }

  const pending = stored.pendingClip;
  const isFresh =
    pending &&
    typeof pending.createdAt === "number" &&
    Date.now() - pending.createdAt < 5 * 60 * 1000;

  if (isFresh) {
    el.jobUrl.value =
      pending.url && /^https:\/\//i.test(pending.url) ? pending.url : "";
    el.jobText.value = pending.text || "";
    el.captureMode.textContent = "Context clip";
    await chrome.storage.local.remove("pendingClip");
    chrome.action.setBadgeText({ text: "" });
    if (!pending.text) {
      await readActiveTab();
    }
  } else {
    chrome.action.setBadgeText({ text: "" });
    await readActiveTab();
  }
}

el.toggleToken.addEventListener("click", () => {
  const hidden = el.clipperToken.type === "password";
  el.clipperToken.type = hidden ? "text" : "password";
  el.toggleToken.textContent = hidden ? "Hide" : "Show";
});

el.saveSettings.addEventListener("click", async () => {
  const server = normalizeServer(el.serverUrl.value);
  const token = el.clipperToken.value.trim();
  if (!isAllowedServer(server)) {
    setStatus("err", [
      "Server URL must use https:// (or http://127.0.0.1 / http://localhost for local dev).",
    ]);
    return;
  }
  await chrome.storage.local.set({ serverUrl: server, clipperToken: token });
  el.serverUrl.value = server;
  el.settingsSaved.textContent = "Saved";
  clearStatus();
  if (token) el.settingsBox.open = false;
  window.setTimeout(() => {
    el.settingsSaved.textContent = "";
  }, 2000);
});

el.rereadBtn.addEventListener("click", () => {
  void readActiveTab();
});

el.clipForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  clearStatus();

  const server = normalizeServer(el.serverUrl.value);
  const token = el.clipperToken.value.trim();
  if (!isAllowedServer(server)) {
    el.settingsBox.open = true;
    setStatus("err", [
      "Invalid Server URL. Use https:// or localhost for local testing.",
    ]);
    return;
  }
  if (!token) {
    el.settingsBox.open = true;
    setStatus("err", [
      "Please paste your Personal Clipper Token from JobWatch BD -> Account -> Browser Clipper.",
    ]);
    return;
  }

  const text = el.jobText.value.trim();
  const url = el.jobUrl.value.trim();
  const title = el.jobTitle.value.trim();
  if (!text && !url) {
    setStatus("err", ["Provide post text or a source URL before clipping."]);
    return;
  }

  await chrome.storage.local.set({ serverUrl: server, clipperToken: token });
  el.submitBtn.disabled = true;
  el.submitBtn.textContent = "Clipping…";

  try {
    const payload = {
      auto_remind: Boolean(el.autoRemind.checked),
      submit_public: Boolean(el.submitPublic.checked),
    };
    if (text) payload.text = text;
    if (url) payload.url = url;
    if (title) payload.title = title;

    const response = await fetch(server + "/api/capture", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer " + token,
        "X-JobWatch": "1",
      },
      body: JSON.stringify(payload),
    });

    let data = {};
    try {
      data = await response.json();
    } catch {
      // Non-JSON error body
    }

    if (!response.ok) {
      const detail = Array.isArray(data.detail)
        ? data.detail[0] && data.detail[0].msg
        : data.detail;
      throw new Error(detail || "Capture failed (HTTP " + response.status + ")");
    }

    const job = data.job || {};
    const lines = [
      "Captured: " + (job.title || "Saved job"),
      (job.org ? job.org : "Captured Post") +
        (job.deadline ? " · Deadline " + job.deadline : ""),
    ];
    if (data.auto_reminders_armed > 0) {
      lines.push(data.auto_reminders_armed + " auto-reminder(s) scheduled.");
    }
    if (data.submission_id) {
      lines.push("Queued for community review.");
    }
    if (Array.isArray(data.warnings)) {
      for (const w of data.warnings) {
        lines.push(warningText(w));
      }
    }
    setStatus("ok", lines, server + "/#saved");
  } catch (err) {
    setStatus("err", [
      err instanceof Error ? err.message : "Could not connect to JobWatch BD.",
    ]);
  } finally {
    el.submitBtn.disabled = false;
    el.submitBtn.textContent = "Clip to JobWatch BD";
  }
});

void init();
