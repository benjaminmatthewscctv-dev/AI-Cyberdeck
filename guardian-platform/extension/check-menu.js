// Right-click > "Check with Guardian" for selected text, links and pages.
// Imported by background.js; reuses the server/token the extension already stores (api.js).
import { call, settings } from "./api.js";

const LEVEL_TEXT = {
  scam_likely: "This looks like a scam",
  caution: "Be careful with this",
  looks_ok: "Nothing obvious stands out",
};

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: "guardian-check",
    title: "Check with Guardian",
    contexts: ["selection", "link", "page"],
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== "guardian-check") return;
  const content = (info.selectionText || info.linkUrl || info.pageUrl || tab?.url || "").slice(0, 8000);
  const { server, token } = await settings();
  if (!server || !token) {
    return notify("Guardian isn't linked yet", "Open the extension options to link it.");
  }
  try {
    const v = await call("/api/f/check", { content });
    notify(LEVEL_TEXT[v.level] || "Checked",
      [v.advice, ...(v.reasons || []).slice(0, 2)].filter(Boolean).join("\n"));
  } catch {
    notify("Couldn't check right now", "Guardian couldn't be reached. Try again in a minute.");
  }
});

function notify(title, message) {
  chrome.notifications.create({ type: "basic", iconUrl: "icons/128.png", title, message, priority: 2 });
}
