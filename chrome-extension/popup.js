// Opening the popup (toolbar button or Alt+Shift+S) saves the current tab right away.
// The save runs in the service worker, so it finishes even if the popup closes.
import { getSettings } from "./lib.js";

const $ = (id) => document.getElementById(id);

function show(id, visible) {
  $(id).hidden = !visible;
}

async function currentTab() {
  // ?tab=<id> lets the tests point the popup at a tab; normally it's the active one.
  const param = new URLSearchParams(location.search).get("tab");
  if (param) return chrome.tabs.get(Number(param));
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

async function run(tab) {
  $("status").textContent = "Saving…";
  $("status").className = "status";
  show("detail", false);
  show("open", false);
  show("retry", false);
  show("setup", false);

  const result = await chrome.runtime.sendMessage({ type: "save-tab", tabId: tab.id });
  $("status").textContent = result.ok ? `✓ ${result.message}` : result.message;
  $("status").className = "status " + (result.ok ? "ok" : "bad");
  if (result.ok) {
    $("open").href = result.link;
    show("open", true);
    $("detail").textContent = result.captured
      ? "Sent the page as you see it. The summary and audio will be ready in a minute or two."
      : "Your server is fetching it. The summary and audio will be ready in a minute or two.";
    show("detail", true);
  } else if (result.setup) {
    show("setup", true);
  } else {
    show("retry", true);
  }
}

async function main() {
  const { server } = await getSettings();
  if (server) {
    $("library").href = server + "/";
    show("library", true);
  }
  $("options").addEventListener("click", (e) => {
    e.preventDefault();
    chrome.runtime.openOptionsPage();
  });
  $("setup").addEventListener("click", () => chrome.runtime.openOptionsPage());

  const tab = await currentTab();
  $("page-title").textContent = tab?.title || tab?.url || "";
  if (!tab) {
    $("status").textContent = "No page to save.";
    return;
  }
  $("retry").addEventListener("click", () => run(tab));
  await run(tab);
}

main();
