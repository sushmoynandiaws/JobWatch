"use strict";

(function extractActivePost() {
  const MAX_CHARS = 8000;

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
