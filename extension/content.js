"use strict";

(function extractActivePost() {
  const MAX_CHARS = 8000;
  // shortcut: cap at 10 posts to stay within /api/capture's 10/min rate limit; add batch endpoint if larger sweeps needed.
  const MAX_POSTS = 10;
  const JOB_CUE_RE =
    /\b(hiring|vacancy|vacancies|circular|recruit|apply|deadline|career|position|intern|job|mto|officer|engineer|developer)\b|নিয়োগ|নিয়োগ|বিজ্ঞপ্তি|চাকরি|আবেদন|পদে/i;

  function cleanText(raw) {
    return String(raw || "")
      .replace(/\r\n/g, "\n")
      .replace(/\n{3,}/g, "\n\n")
      .trim()
      .slice(0, MAX_CHARS);
  }

  function findFocusedPostText() {
    const active = document.activeElement;
    const selectors = [
      '[role="article"]',
      "article",
      ".feed-shared-update-v2",
      '[data-ad-preview="message"]',
      "main",
    ];
    if (active && typeof active.closest === "function") {
      for (const sel of selectors) {
        const container = active.closest(sel);
        if (container) {
          const txt = cleanText(container.innerText);
          if (txt.length >= 40) return txt;
        }
      }
    }
    const articles = document.querySelectorAll('[role="article"], article');
    let best = "";
    const vpHeight = window.innerHeight || 800;
    for (const el of articles) {
      const rect = el.getBoundingClientRect();
      if (rect.bottom < 0 || rect.top > vpHeight) continue;
      const txt = cleanText(el.innerText);
      if (txt.length >= 60 && txt.length > best.length) {
        best = txt;
      }
    }
    return best;
  }

  function extractPermalink(el) {
    const link = el.querySelector(
      'a[href*="/posts/"], a[href*="/permalink/"], a[href*="story_fbid"], a[href*="/photos/"]',
    );
    const raw = (link && link.href) || location.href;
    if (!/^https:\/\//i.test(raw)) return "";
    try {
      const u = new URL(raw);
      if (!u.searchParams.has("story_fbid")) u.search = "";
      u.hash = "";
      return u.toString();
    } catch {
      return raw;
    }
  }

  function extractVisiblePosts() {
    const nodes = document.querySelectorAll(
      '[role="article"], article, .feed-shared-update-v2',
    );
    const seen = new Set();
    const posts = [];
    for (const el of nodes) {
      // Skip nested comment articles inside a Facebook post container.
      if (el.parentElement && el.parentElement.closest('[role="article"]')) {
        continue;
      }
      const txt = cleanText(el.innerText);
      if (txt.length < 60) continue;
      const key = txt.slice(0, 120).toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      const firstLine =
        txt
          .split("\n")
          .map((l) => l.trim())
          .find((l) => l.length >= 12) || txt;
      posts.push({
        preview: firstLine.slice(0, 90),
        url: extractPermalink(el),
        text: txt,
        likelyJob: JOB_CUE_RE.test(txt),
      });
      if (posts.length >= MAX_POSTS) break;
    }
    return posts;
  }

  function extract() {
    const selection = cleanText(
      window.getSelection ? window.getSelection().toString() : "",
    );
    let text = selection;
    let mode = selection ? "selection" : "page";

    if (!text) {
      const focused = findFocusedPostText();
      if (focused) {
        text = focused;
        mode = "article";
      } else {
        text = cleanText(document.body ? document.body.innerText : "");
        mode = "page";
      }
    }

    return {
      title: cleanText(document.title).slice(0, 160),
      url: location.href,
      text,
      mode,
      posts: extractVisiblePosts(),
    };
  }

  if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.onMessage) {
    if (!window.__jobwatchClipperListenerAdded) {
      window.__jobwatchClipperListenerAdded = true;
      chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
        if (msg && msg.type === "JOBWATCH_EXTRACT") {
          sendResponse(extract());
        }
      });
    }
  }

  return extract();
})();
