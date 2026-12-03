// Service worker: right-click menus, and the save the popup (or Alt+Shift+S) asks for.
import { MAX_HTML, getSettings, httpUrl, save } from "./lib.js";

chrome.runtime.onInstalled.addListener(({ reason }) => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: "save-page", title: "Save page to Readcast", contexts: ["page"] });
    chrome.contextMenus.create({ id: "save-link", title: "Save link to Readcast", contexts: ["link"] });
    chrome.contextMenus.create({ id: "save-selection", title: "Save selected text to Readcast", contexts: ["selection"] });
  });
  if (reason === "install") chrome.runtime.openOptionsPage();
});

/** The page as the browser shows it (signed in, after its scripts ran), or null if Chrome won't allow it. */
async function capture(tabId) {
  try {
    const [frame] = await chrome.scripting.executeScript({
      target: { tabId },
      func: () => ({ url: location.href, title: document.title, html: document.documentElement.outerHTML }),
    });
    return frame?.result || null;
  } catch {
    return null; // the Web Store, chrome:// pages, the PDF viewer, ...
  }
}

async function selectedText(tabId, fallback) {
  // The menu's own selectionText loses line breaks, so read the selection from the page.
  // executeScript returns one result per frame; take the frame that has the selection.
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      func: () => String(getSelection() || ""),
    });
    const text = results.map((r) => r.result).find((t) => t && t.trim());
    return text || fallback;
  } catch {
    return fallback;
  }
}

async function saveTab(tab) {
  const url = httpUrl(tab?.url);
  if (!url) return { ok: false, message: "Readcast can only save web pages." };
  const { sendPage } = await getSettings();
  if (sendPage) {
    const page = await capture(tab.id);
    if (page && page.html && page.html.length <= MAX_HTML) {
      return save({ url: httpUrl(page.url) || url, title: page.title || tab.title, html: page.html });
    }
  }
  return save({ url, title: tab.title });
}

async function saveLink(linkUrl, linkText) {
  const url = httpUrl(linkUrl);
  if (!url) return { ok: false, message: "Only web links can be saved." };
  return save({ url, title: linkText });
}

async function saveSelection(tab, fallback) {
  const text = await selectedText(tab.id, fallback);
  if (!text || !text.trim()) return { ok: false, message: "No text is selected." };
  return save({ text, url: httpUrl(tab.url), title: tab.title });
}

/** Feedback on the toolbar button for saves that don't open the popup. */
function flash(tabId, result) {
  if (tabId === undefined || tabId < 0) return;
  const ok = result.ok;
  chrome.action.setBadgeBackgroundColor({ tabId, color: ok ? "#1a7f37" : "#cf222e" }).catch(() => {});
  chrome.action.setBadgeText({ tabId, text: ok ? "✓" : "!" }).catch(() => {});
  chrome.action.setTitle({ tabId, title: `Readcast: ${result.message}` }).catch(() => {});
  setTimeout(() => {
    chrome.action.setBadgeText({ tabId, text: "" }).catch(() => {});
    chrome.action.setTitle({ tabId, title: "Save to Readcast" }).catch(() => {});
  }, ok ? 4000 : 15000);
}

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  let result;
  if (info.menuItemId === "save-link") result = await saveLink(info.linkUrl, info.selectionText);
  else if (info.menuItemId === "save-selection") result = await saveSelection(tab, info.selectionText);
  else result = await saveTab(tab);
  flash(tab?.id, result);
  if (result.setup) chrome.runtime.openOptionsPage();
});

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (sender.id !== chrome.runtime.id || msg?.type !== "save-tab") return false;
  chrome.tabs
    .get(msg.tabId)
    .then(saveTab)
    .catch((err) => ({ ok: false, message: String(err?.message || err) }))
    .then((result) => {
      flash(msg.tabId, result);
      reply(result);
    });
  return true; // reply asynchronously
});
