import { getSettings, normalizeServer, originPattern, testConnection } from "./lib.js";

const $ = (id) => document.getElementById(id);

function report(ok, message) {
  $("result").textContent = message;
  $("result").className = ok === null ? "muted" : ok ? "ok" : "bad";
}

async function load() {
  const s = await getSettings();
  $("server").value = s.server;
  $("token").value = s.token;
  $("send-page").checked = s.sendPage;
  const [cmd] = (await chrome.commands.getAll()).filter((c) => c.name === "_execute_action");
  $("shortcut").textContent = cmd?.shortcut || "not set";
}

$("shortcuts").addEventListener("click", (e) => {
  e.preventDefault();
  chrome.tabs.create({ url: "chrome://extensions/shortcuts" });
});

$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  let server;
  try {
    server = normalizeServer($("server").value);
  } catch (err) {
    report(false, err.message);
    return;
  }
  const token = $("token").value.trim();
  if (!token) {
    report(false, "Enter the API token.");
    return;
  }
  const sendPage = $("send-page").checked;
  const origin = originPattern(server);

  // Chrome only shows the permission prompt during the click, so ask before anything else awaits.
  chrome.permissions.request({ origins: [origin] }).then(async (granted) => {
    if (!granted) {
      report(false, "Readcast needs permission to reach your server. Click Save and test and choose Allow.");
      return;
    }
    const previous = await getSettings();
    await chrome.storage.local.set({ server, token, sendPage });
    $("server").value = server;
    if (previous.server && originPattern(previous.server) !== origin) {
      chrome.permissions.remove({ origins: [originPattern(previous.server)] }).catch(() => {});
    }
    report(null, "Saved. Checking the connection…");
    const result = await testConnection({ server, token });
    report(result.ok, result.message);
  }, (err) => report(false, err.message));
});

load();
