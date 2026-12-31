"use strict";

const MENU_ID = "jobwatch-clip";

function registerMenu() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_ID,
      title: "Clip to JobWatch BD",
      contexts: ["selection", "link", "page"],
    });
  });
}

chrome.runtime.onInstalled.addListener(registerMenu);
chrome.runtime.onStartup.addListener(registerMenu);

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId !== MENU_ID) return;
  const clip = {
    text: (info.selectionText || "").trim().slice(0, 8000),
    url: (info.linkUrl || info.pageUrl || (tab && tab.url) || "").trim(),
    title: (tab && tab.title ? tab.title : "").trim().slice(0, 160),
    createdAt: Date.now(),
  };
  chrome.storage.local.set({ pendingClip: clip }, () => {
    chrome.action.setBadgeBackgroundColor({ color: "#0a6e50" });
    chrome.action.setBadgeText({ text: "1" });
    if (typeof chrome.action.openPopup === "function") {
      chrome.action.openPopup().catch(() => {
        // Fallback: badge "1" notifies the user to click the toolbar icon.
      });
    }
  });
});
