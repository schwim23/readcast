// Shared by the service worker, popup and options page.

export const DEFAULTS = { server: "", token: "", sendPage: true };

// The server rejects html over 8M characters; leave room for the rest of the request.
export const MAX_HTML = 7_500_000;

/** Settings live in chrome.storage.local: on this computer only, never synced. */
export function getSettings() {
  return chrome.storage.local.get(DEFAULTS);
}

/**
 * "prometheus.example.ts.net" or "https://host/anything" -> "https://host".
 * Plain http is accepted only for localhost, so the token never crosses a network in the clear.
 */
export function normalizeServer(input) {
  let text = String(input || "").trim();
  if (!text) throw new Error("Enter your Readcast server's address.");
  if (!/^[a-z]+:\/\//i.test(text)) text = "https://" + text;
  let url;
  try {
    url = new URL(text);
  } catch {
    throw new Error("That doesn't look like a web address.");
  }
  const local = url.hostname === "localhost" || url.hostname === "127.0.0.1";
  if (url.protocol !== "https:" && !(url.protocol === "http:" && local)) {
    throw new Error("Use an https:// address (plain http only works for localhost).");
  }
  return url.origin;
}

/** The host permission Chrome needs to reach the server (match patterns cover every port). */
export function originPattern(server) {
  const url = new URL(server);
  return `${url.protocol}//${url.hostname}/*`;
}

export function httpUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}

export function articleLink(server, id) {
  return `${server}/#/a/${id}`;
}

async function errorDetail(res) {
  try {
    const body = await res.json();
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) return body.detail.map((d) => d.msg).filter(Boolean).join("; ");
  } catch {
    // not JSON
  }
  return "";
}

function unreachable(err) {
  return err?.name === "TimeoutError"
    ? "Your Readcast server took too long to answer."
    : "Couldn't reach your Readcast server. Is this computer on Tailscale?";
}

async function call(settings, path, init = {}) {
  const res = await fetch(settings.server + path, {
    ...init,
    credentials: "omit",
    signal: AbortSignal.timeout(init.timeout ?? 60_000),
    headers: { Authorization: `Bearer ${settings.token}`, ...(init.headers || {}) },
  });
  return res;
}

async function ready(settings) {
  if (!settings.server || !settings.token) {
    return { ok: false, setup: true, message: "Add your Readcast server and token in the extension's options." };
  }
  const allowed = await chrome.permissions.contains({ origins: [originPattern(settings.server)] });
  if (!allowed) {
    return { ok: false, setup: true, message: "Allow access to your Readcast server in the extension's options." };
  }
  return null;
}

/**
 * Saves {url}, {url, title, html} or {text, title?, url?} (see SaveRequest on the server).
 * Resolves to {ok, message, ...}; never throws.
 */
export async function save(body) {
  const settings = await getSettings();
  const notReady = await ready(settings);
  if (notReady) return notReady;

  const payload = {};
  for (const [key, value] of Object.entries(body)) {
    if (value !== undefined && value !== null && value !== "") payload[key] = value;
  }
  if (payload.title) payload.title = String(payload.title).slice(0, 500);

  let res;
  try {
    res = await call(settings, "/api/articles", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    return { ok: false, message: unreachable(err) };
  }
  if (res.status === 401) {
    return { ok: false, setup: true, message: "Your Readcast server rejected the token. Check it in the extension's options." };
  }
  if (!res.ok) {
    const detail = await errorDetail(res);
    return { ok: false, message: detail || `Your Readcast server answered ${res.status}.` };
  }
  const article = await res.json();
  const created = res.status === 201;
  const captured = "html" in payload || "text" in payload;
  let message = "Saved to Readcast";
  if (!created) message = captured ? "Already saved; updated with this copy" : "Already in your library";
  return { ok: true, created, captured, message, article, link: articleLink(settings.server, article.id) };
}

/** Checks the address and token. Resolves to {ok, message}. */
export async function testConnection(settings) {
  let res;
  try {
    res = await call(settings, "/api/articles?limit=1", { timeout: 15_000 });
  } catch (err) {
    return { ok: false, message: unreachable(err) };
  }
  if (res.status === 401) return { ok: false, message: "The server rejected that token." };
  if (!res.ok) return { ok: false, message: `The server answered ${res.status}. Is this your Readcast server?` };
  let total = null;
  try {
    total = (await res.json()).total;
  } catch {
    return { ok: false, message: "That address answered, but not like a Readcast server." };
  }
  if (typeof total !== "number") return { ok: false, message: "That address answered, but not like a Readcast server." };
  return { ok: true, message: `Connected. ${total} ${total === 1 ? "item" : "items"} in your library.` };
}
