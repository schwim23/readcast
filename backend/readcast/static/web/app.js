// Readcast web client: the same library, reader and player as the iPhone app, in a browser.
// Plain JS, no build step. Talks to /api/* with an HttpOnly session cookie set by /web/session.
// Article data comes from arbitrary web pages, so it is only ever inserted with textContent.
"use strict";

const RATES = [0.8, 1.0, 1.2, 1.4, 1.6, 1.8, 2.0];
const WORKING = new Set(["queued", "fetching", "summarizing", "speaking"]);
const STATUS_LABEL = {
  queued: "Waiting…", fetching: "Fetching…", summarizing: "Summarizing…",
  speaking: "Recording audio…", ready: "Ready", failed: "Failed",
};
const KIND_LABEL = { summary: "Summary", full: "Full article" };

const state = {
  signedIn: false,
  articles: [],
  total: 0,
  filter: load("filter", "unread"),
  pollTimer: null,
  textCache: new Map(),
  tab: "summary",
  extra: new Map(),        // articles opened from search or a source, older than the newest 200
  search: { q: "", items: null, timer: null, seq: 0 },
  listArea: null,
};

// ---------- small helpers ----------

function load(key, fallback) {
  try { const v = localStorage.getItem("readcast." + key); return v === null ? fallback : JSON.parse(v); }
  catch { return fallback; }
}
function save(key, value) {
  try { localStorage.setItem("readcast." + key, JSON.stringify(value)); } catch { /* private mode */ }
}

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

function fmtTime(sec) {
  if (!isFinite(sec) || sec < 0) sec = 0;
  sec = Math.floor(sec);
  const hrs = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (hrs ? hrs + ":" + String(m).padStart(2, "0") : m) + ":" + String(s).padStart(2, "0");
}
function minutesLabel(sec) {
  const m = Math.max(1, Math.round(sec / 60));
  return m + " min";
}
function host(url) {
  try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return null; }
}
function safeHttpUrl(url) {
  try { const u = new URL(url); return u.protocol === "http:" || u.protocol === "https:" ? u.href : null; }
  catch { return null; }
}
function title(a) { return a.title || a.url || "Untitled"; }

let toastTimer;
function toast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 3500);
}

// ---------- API ----------

class AuthError extends Error {}

async function api(path, { method = "GET", body, keepalive = false } = {}) {
  const headers = { "X-Readcast-Web": "1" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(path, {
    method, headers, keepalive, credentials: "same-origin",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 401) { showSignIn(); throw new AuthError("Signed out"); }
  if (!res.ok) {
    let detail = res.statusText;
    try { const j = await res.json(); detail = typeof j.detail === "string" ? j.detail : detail; } catch { /* not json */ }
    throw new Error(detail || "Request failed (" + res.status + ")");
  }
  if (res.status === 204) return null;
  const type = res.headers.get("content-type") || "";
  return type.includes("application/json") ? res.json() : res.text();
}

function report(err) {
  if (err instanceof AuthError) return;
  toast(err.message || "Something went wrong");
}

// ---------- library data ----------

async function refresh() {
  const data = await api("/api/articles?limit=200");
  state.articles = data.items;
  state.total = data.total;
  if (player.article) {
    const fresh = byId(player.article.id);
    if (fresh) player.article = fresh;
  }
  schedulePoll();
  return data;
}

function byId(id) { return state.articles.find(a => a.id === id) || state.extra.get(id); }

// A conversation is open (article Discuss tab or Ask your library): re-rendering would
// steal focus from the question box.
function inChat() {
  return (state.tab === "discuss" && location.hash.startsWith("#/a/")) || location.hash === "#/ask";
}

function upsert(a) {
  const i = state.articles.findIndex(x => x.id === a.id);
  if (i >= 0) state.articles[i] = a; else { state.articles.unshift(a); state.total += 1; }
}

function schedulePoll() {
  clearTimeout(state.pollTimer);
  // Like the app: every 4 s while something is processing, otherwise a slow backstop.
  const busy = state.articles.some(a => WORKING.has(a.status));
  state.pollTimer = setTimeout(async () => {
    if (document.hidden || !state.signedIn) { schedulePoll(); return; }
    // Re-rendering mid-conversation would steal focus from the question box.
    const chatting = inChat() || state.showTextForm || document.activeElement?.id === "search";
    try { await refresh(); if (!chatting) render(); } catch (e) { report(e); }
  }, busy ? 4000 : 60000);
}

async function saveLink(url) {
  const a = await api("/api/articles", { method: "POST", body: { url } });
  upsert(a);
  schedulePoll();
  toast(WORKING.has(a.status) ? "Saved. It'll be ready in a minute or two." : "Already in your library.");
  return a;
}

async function setRead(a, read) {
  const updated = await api("/api/articles/" + a.id, { method: "PATCH", body: { is_read: read } });
  upsert(updated);
  render();
}

async function retry(a) {
  upsert(await api("/api/articles/" + a.id + "/retry", { method: "POST" }));
  schedulePoll();
  render();
}

async function remove(a) {
  if (!confirm("Delete “" + title(a) + "” and its audio?")) return;
  await api("/api/articles/" + a.id, { method: "DELETE" });
  if (player.article && player.article.id === a.id) player.stop(false);
  state.articles = state.articles.filter(x => x.id !== a.id);
  state.total = Math.max(0, state.total - 1);
  state.textCache.delete(a.id);
  if (location.hash.startsWith("#/a/")) location.hash = "#/"; else render();
  toast("Deleted.");
}

function saveProgress(a, seconds, keepalive = false) {
  const local = byId(a.id);
  if (local) local.progress_seconds = seconds;
  return api("/api/articles/" + a.id, { method: "PATCH", body: { progress_seconds: seconds }, keepalive })
    .catch(report);
}

// ---------- player ----------

const player = {
  el: null, article: null, kind: null, lastSaved: 0, seeking: false,

  init() {
    this.el = document.getElementById("audio");
    const rate = load("rate", 1.0);
    const sel = document.getElementById("p-rate");
    for (const r of RATES) sel.append(h("option", { value: r }, r.toFixed(1) + "×"));
    sel.value = String(RATES.includes(rate) ? rate : 1.0);
    sel.addEventListener("change", () => { this.el.playbackRate = Number(sel.value); save("rate", Number(sel.value)); });

    document.getElementById("p-toggle").addEventListener("click", () => this.toggle());
    document.getElementById("p-back").addEventListener("click", () => this.skip(-15));
    document.getElementById("p-fwd").addEventListener("click", () => this.skip(30));
    document.getElementById("p-close").addEventListener("click", () => this.stop(true));
    const seek = document.getElementById("p-seek");
    seek.addEventListener("input", () => { this.seeking = true; document.getElementById("p-time").textContent = fmtTime(seek.value); });
    seek.addEventListener("change", () => { this.el.currentTime = Number(seek.value); this.seeking = false; });

    const el = this.el;
    el.addEventListener("timeupdate", () => this.tick());
    el.addEventListener("loadedmetadata", () => this.tick());
    el.addEventListener("play", () => { this.paint(); this.mediaState(); });
    el.addEventListener("pause", () => { this.save(true); this.paint(); this.mediaState(); });
    el.addEventListener("ended", () => this.finished());
    el.addEventListener("error", () => { if (this.article) toast("Couldn't play this audio."); });

    // Lock-screen / media-key controls, like the app's Now Playing controls.
    if ("mediaSession" in navigator) {
      const ms = navigator.mediaSession;
      const set = (action, fn) => { try { ms.setActionHandler(action, fn); } catch { /* unsupported */ } };
      set("play", () => this.resume());
      set("pause", () => this.pause());
      set("seekbackward", d => this.skip(-(d.seekOffset || 15)));
      set("seekforward", d => this.skip(d.seekOffset || 30));
      set("seekto", d => { if (d.seekTime !== undefined) el.currentTime = d.seekTime; });
      set("stop", () => this.stop(true));
    }

    // Save the position when the tab is closed or hidden.
    const flush = () => this.save(true, true);
    window.addEventListener("pagehide", flush);
    document.addEventListener("visibilitychange", () => { if (document.hidden) flush(); });
  },

  play(a, kind) {
    const audio = kind === "full" ? a.audio_full : a.audio_summary;
    if (!audio) return;
    if (this.article && this.article.id === a.id && this.kind === kind) { this.toggle(); return; }
    this.save(true);
    this.article = a;
    this.kind = kind;
    const el = this.el;
    el.src = audio.url;
    el.playbackRate = Number(document.getElementById("p-rate").value);
    // Pick up where you left off in the full article (unless you were at the very end).
    const start = kind === "full" ? (a.progress_seconds || 0) : 0;
    const dur = audio.seconds || 0;
    this.lastSaved = start;
    el.addEventListener("loadedmetadata", () => {
      if (start > 5 && start < dur - 10) el.currentTime = start;
      el.playbackRate = Number(document.getElementById("p-rate").value);
    }, { once: true });
    el.play().catch(() => { /* autoplay blocked: the play button still works */ });
    document.getElementById("player").hidden = false;
    document.getElementById("p-title").textContent = title(a);
    document.getElementById("p-title").href = "#/a/" + a.id;
    document.getElementById("p-kind").textContent = KIND_LABEL[kind];
    if ("mediaSession" in navigator) {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: title(a),
        artist: a.site_name || host(a.url) || "Readcast",
        album: KIND_LABEL[kind],
        artwork: [{ src: "/apple-touch-icon.png", sizes: "180x180", type: "image/png" }],
      });
    }
    this.paint();
    render();
  },

  resume() { if (this.article) this.el.play().catch(report); },
  pause() { this.el.pause(); },
  toggle() { if (!this.article) return; this.el.paused ? this.resume() : this.pause(); },
  skip(s) {
    if (!this.article) return;
    const d = isFinite(this.el.duration) ? this.el.duration : Infinity;
    this.el.currentTime = Math.max(0, Math.min(this.el.currentTime + s, d - 0.5));
  },

  stop(saveIt) {
    if (saveIt) this.save(true);
    this.el.pause();
    this.el.removeAttribute("src");
    this.el.load();
    this.article = null;
    this.kind = null;
    document.getElementById("player").hidden = true;
    if ("mediaSession" in navigator) { navigator.mediaSession.metadata = null; navigator.mediaSession.playbackState = "none"; }
    render();
  },

  isCurrent(a, kind) { return this.article && this.article.id === a.id && this.kind === kind; },
  isPlaying(a, kind) { return this.isCurrent(a, kind) && !this.el.paused; },

  save(force, keepalive = false) {
    if (!this.article || this.kind !== "full") return;
    const t = this.el.currentTime || 0;
    if (force ? Math.abs(t - this.lastSaved) >= 1 : Math.abs(t - this.lastSaved) >= 15) {
      this.lastSaved = t;
      saveProgress(this.article, t, keepalive);
    }
  },

  async finished() {
    const a = this.article, kind = this.kind;
    this.paint();
    this.mediaState();
    if (!a || kind !== "full") return;
    // Finishing the full article resets its position and marks it read, as in the app.
    this.lastSaved = 0;
    try { await saveProgress(a, 0); await setRead(a, true); } catch (e) { report(e); }
  },

  tick() {
    const el = this.el;
    const dur = isFinite(el.duration) ? el.duration : (this.article && (this.kind === "full" ? this.article.audio_full : this.article.audio_summary)?.seconds) || 0;
    const seek = document.getElementById("p-seek");
    seek.max = Math.floor(dur);
    if (!this.seeking) {
      seek.value = Math.floor(el.currentTime);
      document.getElementById("p-time").textContent = fmtTime(el.currentTime);
    }
    document.getElementById("p-dur").textContent = fmtTime(dur);
    if ("mediaSession" in navigator && navigator.mediaSession.setPositionState && dur > 0) {
      try { navigator.mediaSession.setPositionState({ duration: dur, position: Math.min(el.currentTime, dur), playbackRate: el.playbackRate }); }
      catch { /* ignore */ }
    }
    this.save(false);
  },

  mediaState() {
    if ("mediaSession" in navigator) navigator.mediaSession.playbackState = this.el.paused ? "paused" : "playing";
  },

  paint() {
    const btn = document.getElementById("p-toggle");
    const playing = !this.el.paused;
    btn.textContent = playing ? "❚❚" : "▶";
    btn.setAttribute("aria-label", playing ? "Pause" : "Play");
    // Keep the listen buttons on the article page in step.
    document.querySelectorAll("[data-listen]").forEach(b => {
      const [id, kind] = b.dataset.listen.split(":");
      const a = byId(id);
      if (a) b.firstChild.textContent = (this.isPlaying(a, kind) ? "❚❚ " : "▶ ");
    });
  },
};

// ---------- views ----------

const view = () => document.getElementById("view");

function showSignIn(message) {
  state.signedIn = false;
  clearTimeout(state.pollTimer);
  document.getElementById("add-form").hidden = true;
  document.getElementById("signout").hidden = true;
  if (player.article) player.stop(false);
  const input = h("input", { id: "token", type: "password", autocomplete: "current-password",
    placeholder: "READCAST_API_TOKEN", required: true, spellcheck: "false" });
  const err = h("p", { class: "error", role: "alert" }, message || "");
  const form = h("form", { class: "signin", onsubmit: async e => {
      e.preventDefault();
      err.textContent = "";
      const res = await fetch("/web/session", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Readcast-Web": "1" },
        body: JSON.stringify({ token: input.value }),
      }).catch(() => null);
      if (res && res.status === 204) { input.value = ""; start(); }
      else err.textContent = res && res.status === 401 ? "That token doesn't match the server's." : "Couldn't reach the server.";
    } },
    h("h1", {}, "Sign in to Readcast"),
    h("p", { class: "muted" }, "Paste the same token the iPhone app uses (READCAST_API_TOKEN in the server's .env). This browser stays signed in; the token itself isn't stored here."),
    h("label", { for: "token" }, "Token"),
    input,
    h("button", { class: "primary", type: "submit" }, "Sign in"),
    err,
  );
  view().replaceChildren(form);
  input.focus();
}

function render() {
  if (!state.signedIn) return;
  const m = location.hash.match(/^#\/a\/([0-9a-f]+)$/);
  if (m) renderArticle(m[1]);
  else if (location.hash === "#/ask") renderAsk();
  else renderLibrary();
  player.paint();
}

function textForm() {
  const title = h("input", { type: "text", placeholder: "Title (optional)", maxlength: "500", "aria-label": "Title" });
  const body = h("textarea", { rows: "8", placeholder: "Paste a newsletter, a note, anything you want to read or listen to…",
    "aria-label": "Text to save" });
  const save = h("button", { type: "button", class: "primary", onclick: async () => {
    const text = body.value.trim();
    if (text.split(/\s+/).length < 5) { toast("Paste a bit more text first."); return; }
    save.disabled = true;
    try {
      const a = await api("/api/articles", { method: "POST", body: { text, title: title.value.trim() || null } });
      upsert(a); schedulePoll();
      state.showTextForm = false;
      toast("Saved. It'll be ready in a minute or two.");
      render();
    } catch (e) { report(e); save.disabled = false; }
  } }, "Save text");
  const cancel = h("button", { type: "button", onclick: () => { state.showTextForm = false; render(); } }, "Cancel");
  setTimeout(() => body.focus(), 0);
  return h("section", { class: "text-form" }, title, body, h("div", { class: "text-form-actions" }, cancel, save));
}

function renderLibrary() {
  document.title = "Readcast";
  const area = h("div", {}, ...(state.search.q ? [searchResults()] : libraryNodes()));
  state.listArea = area;
  view().replaceChildren(state.showTextForm ? textForm() : "", searchBar(), area);
}

function libraryNodes() {
  const filters = [["unread", "Unread"], ["all", "All"], ["processing", "In progress"]];
  const list = state.articles.filter(a =>
    state.filter === "unread" ? !a.is_read :
    state.filter === "processing" ? WORKING.has(a.status) || a.status === "failed" : true);

  const tabs = h("div", { class: "tabs", role: "tablist" },
    filters.map(([key, label]) => h("button", {
      type: "button", role: "tab", "aria-selected": String(state.filter === key),
      onclick: () => { state.filter = key; save("filter", key); render(); },
    }, label)),
    h("span", { class: "count muted" }, list.length + " of " + state.total),
  );

  const body = list.length === 0
    ? h("div", { class: "list" }, h("p", { class: "empty" },
        state.filter === "unread" ? "Nothing unread. Paste a link above, or share one from your iPhone." :
        state.filter === "processing" ? "Nothing in progress." : "Your library is empty. Paste a link above to save one."))
    : h("ul", { class: "list" }, list.map(rowView));

  const more = state.articles.length < state.total
    ? h("p", { class: "muted center" }, "Showing the newest " + state.articles.length + ". Search finds the rest.")
    : null;

  return [tabs, body, more || ""];
}

// ---------- search, and asking the whole library ----------

function searchBar() {
  const input = h("input", { id: "search", type: "search", placeholder: "Search everything you've saved…",
    "aria-label": "Search your library", autocomplete: "off", value: state.search.q,
    oninput: () => runSearch(input.value) });
  return h("div", { class: "search-bar" }, input,
    h("a", { class: "button", href: "#/ask", title: "Ask a question across everything you've saved" }, "Ask your library"));
}

function runSearch(q) {
  const s = state.search;
  s.q = q.trim();
  clearTimeout(s.timer);
  if (!s.q) { s.items = null; fillList(); return; }
  s.timer = setTimeout(async () => {
    const seq = ++s.seq;
    try {
      const data = await api("/api/search?limit=30&q=" + encodeURIComponent(s.q));
      if (seq !== s.seq) return;  // a newer search is on its way
      s.items = data.items;
      for (const hit of data.items) if (!state.articles.some(a => a.id === hit.article.id)) state.extra.set(hit.article.id, hit.article);
      fillList();
    } catch (e) { report(e); }
  }, 250);
}

function fillList() {
  if (!state.listArea || !state.listArea.isConnected) { render(); return; }
  state.listArea.replaceChildren(...(state.search.q ? [searchResults()] : libraryNodes()));
}

// Snippets mark matched words with **; show them bold, as text nodes only.
function snippetNodes(snippet) {
  return snippet.split("**").map((part, i) => i % 2 ? h("mark", {}, part) : part);
}

function searchResults() {
  const s = state.search;
  if (s.items === null) return h("p", { class: "muted center" }, "Searching…");
  if (!s.items.length) {
    return h("div", { class: "list" }, h("p", { class: "empty" }, "Nothing saved matches \u201c" + s.q + "\u201d. ",
      h("a", { href: "#/ask" }, "Ask your library"), " to look by meaning instead."));
  }
  return h("div", {},
    h("p", { class: "count muted" }, s.items.length + (s.items.length === 1 ? " match" : " matches")),
    h("ul", { class: "list" }, s.items.map(hit => {
      const row = rowView(byId(hit.article.id) || hit.article);
      if (hit.snippet) row.querySelector(".row-main").append(h("div", { class: "snippet" }, snippetNodes(hit.snippet)));
      return row;
    })));
}

function renderAsk() {
  document.title = "Ask your library · Readcast";
  view().replaceChildren(
    h("a", { class: "back", href: "#/" }, "← Library"),
    h("article", { class: "article" },
      h("header", {}, h("h1", {}, "Ask your library"),
        h("div", { class: "meta" }, "Questions across everything you've saved. Claude searches your saves, reads the ones that matter, and checks the web when they don't cover it.")),
      discuss.panelFor("library")));
}

function rowView(a) {
  const meta = [];
  meta.push(a.site_name || host(a.url));
  if (WORKING.has(a.status)) meta.push(h("span", { class: "status" }, STATUS_LABEL[a.status]));
  else if (a.status === "failed") meta.push(h("span", { class: "failed" }, "Failed"));
  else if (a.audio_full) meta.push(minutesLabel(a.audio_full.seconds) + " listen");
  if (a.progress_seconds > 5 && a.audio_full && a.progress_seconds < a.audio_full.seconds - 10) {
    meta.push(fmtTime(a.audio_full.seconds - a.progress_seconds) + " left");
  }
  const metaEl = h("div", { class: "row-meta" });
  meta.filter(Boolean).forEach((m, i) => { if (i) metaEl.append(" · "); metaEl.append(m); });

  const actions = h("div", { class: "row-actions" });
  if (a.audio_full) {
    actions.append(h("button", { type: "button", "aria-label": "Play " + title(a), title: "Play full article",
      onclick: () => player.play(a, "full") }, player.isPlaying(a, "full") ? "❚❚" : "▶"));
  }
  if (a.status === "failed") actions.append(h("button", { type: "button", onclick: () => retry(a).catch(report) }, "Retry"));
  actions.append(h("button", { type: "button", class: "hide-sm", title: a.is_read ? "Mark unread" : "Mark read",
    onclick: () => setRead(a, !a.is_read).catch(report) }, a.is_read ? "Unread" : "Read"));
  actions.append(h("button", { type: "button", class: "hide-sm danger", title: "Delete", "aria-label": "Delete " + title(a),
    onclick: () => remove(a).catch(report) }, "Delete"));

  return h("li", { class: "row" + (a.is_read ? " read" : "") },
    h("span", { class: "dot", "aria-hidden": "true" }),
    h("a", { class: "row-main", href: "#/a/" + a.id },
      h("div", { class: "row-title" }, title(a)), metaEl),
    actions);
}

function paragraphs(text) {
  return text.split(/\n\s*\n/).map(p => p.trim()).filter(Boolean).map(p => h("p", {}, p));
}

function renderArticle(id) {
  const a = byId(id);
  if (!a) {
    // Older than the newest 200 (opened from a search or a source): fetch it once.
    const msg = h("p", { class: "empty" }, "Loading…");
    view().replaceChildren(h("a", { class: "back", href: "#/" }, "← Library"), msg);
    api("/api/articles/" + id).then(art => {
      state.extra.set(id, art);
      if (location.hash === "#/a/" + id) render();
    }).catch(e => { msg.textContent = "Article not found."; if (e.message !== "No such article") report(e); });
    return;
  }
  document.title = title(a) + " · Readcast";
  const metaBits = [a.author, a.site_name || host(a.url), a.published_at].filter(Boolean);
  const header = h("header", {},
    h("h1", {}, title(a)),
    metaBits.length ? h("div", { class: "meta" }, metaBits.join(" · ")) : null,
    a.reading_minutes ? h("div", { class: "meta" }, a.reading_minutes + " min read") : null);

  let notice = null;
  if (a.status === "failed") {
    notice = h("div", { class: "notice failed" },
      h("div", { class: "error" }, a.error || "Something went wrong."),
      h("button", { type: "button", onclick: () => retry(a).catch(report) }, "Try again"));
  } else if (WORKING.has(a.status)) {
    notice = h("div", { class: "notice muted" }, "⏳ " + STATUS_LABEL[a.status]);
  }

  const listen = h("div", { class: "listen" });
  for (const kind of ["summary", "full"]) {
    const audio = kind === "full" ? a.audio_full : a.audio_summary;
    if (!audio) continue;
    listen.append(h("button", { type: "button", class: kind === "full" ? "primary" : "",
      "data-listen": a.id + ":" + kind, onclick: () => player.play(a, kind) },
      player.isPlaying(a, kind) ? "❚❚ " : "▶ ", KIND_LABEL[kind] + " · " + minutesLabel(audio.seconds)));
  }

  const toolbar = h("div", { class: "toolbar" },
    h("button", { type: "button", onclick: () => setRead(a, !a.is_read).catch(report) }, a.is_read ? "Mark unread" : "Mark read"));
  const original = safeHttpUrl(a.url);
  if (original) toolbar.append(h("a", { class: "button", href: original, target: "_blank", rel: "noopener noreferrer" }, "Open original ↗"));
  if (a.audio_full) toolbar.append(h("a", { class: "button", href: a.audio_full.url, download: "" }, "Download audio"));
  if (a.status === "ready") toolbar.append(h("button", { type: "button", title: "Fetch, summarize and record again",
    onclick: () => retry(a).catch(report) }, "Redo"));
  toolbar.append(h("button", { type: "button", class: "danger", onclick: () => remove(a).catch(report) }, "Delete"));

  const seg = h("div", { class: "segmented", role: "tablist" },
    [["summary", "Summary"], ["article", "Article"], ["discuss", "Discuss"]].map(([key, label]) => h("button", {
      type: "button", role: "tab", "aria-selected": String(state.tab === key),
      onclick: () => { state.tab = key; render(); },
    }, label)));

  if (state.tab === "discuss") {
    view().replaceChildren(
      h("a", { class: "back", href: "#/" }, "← Library"),
      h("article", { class: "article" }, header, notice, listen, toolbar, seg, discuss.panelFor(a.id)));
    return;
  }

  const body = h("div", { class: "body" });
  if (state.tab === "summary") {
    if (a.summary) body.append(...paragraphs(a.summary));
    else body.append(h("p", { class: "muted" },
      a.summary_error ? "No summary: " + a.summary_error :
      WORKING.has(a.status) ? "The summary is on its way." : "No summary for this article."));
  } else {
    const cached = state.textCache.get(a.id);
    if (cached !== undefined) body.append(...paragraphs(cached));
    else if (["ready", "speaking", "summarizing"].includes(a.status)) {
      body.append(h("p", { class: "muted" }, "Loading…"));
      api("/api/articles/" + a.id + "/text").then(text => {
        state.textCache.set(a.id, text);
        if (location.hash === "#/a/" + a.id && state.tab === "article") render();
      }).catch(e => { body.replaceChildren(h("p", { class: "muted" }, "Couldn't load the text.")); report(e); });
    } else body.append(h("p", { class: "muted" }, WORKING.has(a.status) ? "The text is on its way." : "No text for this article."));
  }

  view().replaceChildren(
    h("a", { class: "back", href: "#/" }, "← Library"),
    h("article", { class: "article" }, header, notice, listen, toolbar, seg, body));
}

// ---------- Discuss: chat about the article, by text or voice ----------

// Light Markdown for answers: paragraphs, "- " bullets, **bold**. Built with DOM nodes only.
function inlineMd(text) {
  const out = [];
  text.split(/(\*\*[^*]+\*\*)/).forEach(part => {
    if (/^\*\*[^*]+\*\*$/.test(part)) out.push(h("strong", {}, part.slice(2, -2)));
    else if (part) out.push(part);
  });
  return out;
}
function markdownNodes(text) {
  const nodes = [];
  for (const block of text.split(/\n\s*\n/)) {
    const lines = block.split("\n").filter(l => l.trim());
    if (!lines.length) continue;
    if (lines.every(l => /^\s*[-*•] /.test(l))) {
      nodes.push(h("ul", {}, lines.map(l => h("li", {}, inlineMd(l.replace(/^\s*[-*•] /, ""))))));
    } else {
      const p = h("p", {});
      lines.forEach((l, i) => { if (i) p.append(h("br")); p.append(...inlineMd(l)); });
      nodes.push(p);
    }
  }
  return nodes;
}

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;

// Speaks reply text sentence by sentence with the server's voice, fetching the next
// sentence while the current one plays.
const speaker = {
  queue: [], buffer: "", playing: false, audio: new Audio(), current: null, onIdle: null, epoch: 0,

  feed(text) {
    this.buffer += text;
    const re = /[^.!?]*[.!?]+["')\]]*\s+/g;
    let m, last = 0;
    while ((m = re.exec(this.buffer)) !== null) {
      if (m.index + m[0].length - last >= 1 && this.buffer.slice(last, re.lastIndex).trim().length > 0) {
        this.push(this.buffer.slice(last, re.lastIndex));
        last = re.lastIndex;
      }
    }
    this.buffer = this.buffer.slice(last);
  },
  flush() { if (this.buffer.trim()) this.push(this.buffer); this.buffer = ""; this.pump(); },
  push(text) {
    const clean = text.replace(/\*\*/g, "").replace(/^\s*[-*•]\s+/gm, "").trim();
    if (!clean) return;
    const epoch = this.epoch;
    const item = { text: clean, blob: fetch("/api/speak", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Readcast-Web": "1" },
      body: JSON.stringify({ text: clean.slice(0, 1500) }),
    }).then(r => r.ok ? r.blob() : null).catch(() => null) };
    if (epoch === this.epoch) { this.queue.push(item); this.pump(); }
  },
  async pump() {
    if (this.playing) return;
    const item = this.queue.shift();
    if (!item) { if (!this.buffer && this.onIdle) { const f = this.onIdle; this.onIdle = null; f(); } return; }
    this.playing = true;
    const epoch = this.epoch;
    const blob = await item.blob;
    if (epoch !== this.epoch) return;
    if (blob) {
      if (player.article && !player.el.paused) player.pause();  // don't talk over the article
      const url = URL.createObjectURL(blob);
      this.audio.src = url;
      await new Promise(resolve => {
        this.audio.onended = this.audio.onerror = resolve;
        this.audio.play().catch(resolve);
      });
      URL.revokeObjectURL(url);
    }
    if (epoch !== this.epoch) return;
    this.playing = false;
    this.pump();
  },
  stop() {
    this.epoch += 1;
    this.queue = []; this.buffer = ""; this.playing = false; this.onIdle = null;
    this.audio.pause(); this.audio.removeAttribute("src");
  },
  get busy() { return this.playing || this.queue.length > 0; },
};

const discuss = {
  // scope: an article id, or "library" for questions across everything saved.
  scope: null, panel: null, conv: null, convs: [], sending: false, rec: null, listening: false,
  voice: load("voiceReplies", false), talk: false,

  get library() { return this.scope === "library"; },
  get hash() { return this.library ? "#/ask" : "#/a/" + this.scope; },
  get chatUrl() { return this.library ? "/api/library/chat" : "/api/articles/" + this.scope + "/chat"; },
  get listUrl() { return this.library ? "/api/library/conversations" : "/api/articles/" + this.scope + "/conversations"; },

  panelFor(scope) {
    if (this.panel && this.scope === scope) return this.panel;
    this.reset();
    this.scope = scope;
    this.build();
    this.loadConversations().catch(report);
    return this.panel;
  },

  reset() {
    speaker.stop();
    this.stopListening();
    this.panel = null; this.conv = null; this.convs = []; this.talk = false; this.sending = false;
  },

  build() {
    const els = this.els = {};
    els.select = h("select", { "aria-label": "Conversation", onchange: () => this.open(els.select.value) });
    els.newBtn = h("button", { type: "button", onclick: () => this.newConversation() }, "New");
    els.delBtn = h("button", { type: "button", class: "danger", hidden: true, onclick: () => this.deleteConversation() }, "Delete");
    els.log = h("div", { class: "chat-log", "aria-live": "polite" });
    els.status = h("div", { class: "chat-status muted", hidden: true });
    els.input = h("textarea", { rows: "2", "aria-label": "Your question",
      placeholder: this.library ? "Ask about anything you've saved…" : "Ask about this article…",
      onkeydown: e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); this.send(); } } });
    els.send = h("button", { type: "button", class: "primary", onclick: () => this.send() }, "Send");
    els.mic = h("button", { type: "button", class: "icon", title: "Ask by voice", "aria-label": "Ask by voice",
      hidden: !Recognition, onclick: () => this.toggleMic() }, "🎤");
    els.voice = h("input", { type: "checkbox", id: "voice-replies", onchange: () => {
      this.voice = els.voice.checked; save("voiceReplies", this.voice); if (!this.voice) speaker.stop(); } });
    els.voice.checked = this.voice;
    els.talk = h("button", { type: "button", hidden: !Recognition, title: "Hands-free: it listens, answers out loud, then listens again",
      onclick: () => this.toggleTalk() }, "Start talking");
    els.stop = h("button", { type: "button", hidden: true, onclick: () => this.stopAll() }, "Stop");

    els.log.append(h("p", { class: "muted chat-empty" }, this.library
      ? "Ask across everything you've saved: \u201cWhat have I read about batteries?\u201d, \u201cWhat did I save this week?\u201d, \u201cCompare what my saves say about rate cuts.\u201d Answers name the saves they draw on."
      : "Ask anything about this article. Answers start from the article, and Claude searches the web for what it doesn't cover."));

    this.panel = h("section", { class: "discuss" },
      h("div", { class: "chat-bar" }, els.select, els.newBtn, els.delBtn),
      els.log, els.status,
      h("div", { class: "chat-input" }, els.mic, els.input, els.send),
      h("div", { class: "chat-voice" },
        h("label", { for: "voice-replies" }, els.voice, " Read answers aloud"),
        els.talk, els.stop,
        Recognition ? null : h("span", { class: "muted" }, "Voice input needs Chrome, Edge or Safari.")));
  },

  async loadConversations() {
    const scope = this.scope;
    const convs = await api(this.listUrl);
    if (scope !== this.scope) return;
    this.convs = convs;
    this.fillSelect();
    if (convs.length) await this.open(convs[0].id);
  },

  fillSelect() {
    const sel = this.els.select;
    sel.replaceChildren(h("option", { value: "" }, "New conversation"),
      ...this.convs.map(c => h("option", { value: c.id }, c.title)));
    sel.value = this.conv ? this.conv.id : "";
    sel.hidden = this.convs.length === 0;
    this.els.delBtn.hidden = !this.conv;
  },

  async open(cid) {
    speaker.stop();
    if (!cid) { this.newConversation(); return; }
    const detail = await api("/api/conversations/" + cid);
    this.conv = detail;
    this.els.log.replaceChildren(...detail.messages.map(m => this.bubble(m)));
    this.fillSelect();
    this.scroll();
  },

  newConversation() {
    speaker.stop();
    this.conv = null;
    this.els.log.replaceChildren(h("p", { class: "muted chat-empty" },
      "New conversation. Ask anything about " + (this.library ? "what you've saved." : "this article.")));
    this.fillSelect();
    this.els.input.focus();
  },

  async deleteConversation() {
    if (!this.conv || !confirm("Delete this conversation?")) return;
    await api("/api/conversations/" + this.conv.id, { method: "DELETE" });
    this.convs = this.convs.filter(c => c.id !== this.conv.id);
    this.newConversation();
  },

  bubble(m) {
    const el = h("div", { class: "msg " + m.role });
    if (m.role === "user") el.append(h("p", {}, m.text));
    else el.append(...markdownNodes(m.text));
    if (m.sources && m.sources.length) {
      el.append(h("div", { class: "sources" }, "Sources: ",
        m.sources.map((s, i) => {
          const label = s.title.length > 60 ? s.title.slice(0, 57) + "…" : s.title;
          // A saved item opens in Readcast; a web page opens in a new tab.
          if (s.article_id && /^[0-9a-f]+$/.test(s.article_id)) {
            return [i ? " · " : "", h("a", { href: "#/a/" + s.article_id, class: "saved-source" }, "📄 " + label)];
          }
          const href = safeHttpUrl(s.url);
          return [i ? " · " : "", href ? h("a", { href, target: "_blank", rel: "noopener noreferrer" }, label) : label];
        })));
    }
    return el;
  },

  scroll() { this.els.log.scrollTop = this.els.log.scrollHeight; },

  setStatus(text) { this.els.status.textContent = text || ""; this.els.status.hidden = !text; },

  async send(text, viaVoice = false) {
    const question = (text ?? this.els.input.value).trim();
    if (!question || this.sending) return;
    this.sending = true;
    this.els.send.disabled = true;
    this.els.input.value = "";
    const spoken = this.voice || this.talk;
    if (spoken) speaker.stop();
    this.els.log.querySelector(".chat-empty")?.remove();
    this.els.log.append(this.bubble({ role: "user", text: question }));
    const answer = h("div", { class: "msg assistant pending" });
    const live = h("p", {});
    answer.append(live);
    this.els.log.append(answer);
    this.scroll();
    this.setStatus("Thinking…");
    let raw = "";
    const scope = this.scope;
    try {
      const res = await fetch(this.chatUrl, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Readcast-Web": "1" },
        body: JSON.stringify({ message: question, conversation_id: this.conv ? this.conv.id : null, voice: spoken || viaVoice }),
      });
      if (res.status === 401) { showSignIn(); return; }
      if (!res.ok) {
        let detail = "Request failed (" + res.status + ")";
        try { detail = (await res.json()).detail || detail; } catch { /* not json */ }
        throw new Error(detail);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const block = buf.slice(0, idx); buf = buf.slice(idx + 2);
          const ev = /^event: (.*)$/m.exec(block)?.[1];
          const dataLine = /^data: (.*)$/m.exec(block)?.[1];
          if (!ev || dataLine === undefined) continue;
          const data = JSON.parse(dataLine);
          if (scope !== this.scope) continue;  // user navigated away; drop the rest
          if (ev === "conversation") {
            if (!this.conv) {
              this.conv = { id: data.id, title: data.title, messages: [] };
              this.convs.unshift({ id: data.id, title: data.title });
              this.fillSelect();
            }
          } else if (ev === "status") {
            this.setStatus(data.text);
          } else if (ev === "delta") {
            this.setStatus("");
            raw += data.text;
            live.textContent = raw;
            if (spoken) speaker.feed(data.text);
            this.scroll();
          } else if (ev === "done") {
            answer.replaceWith(this.bubble(data.message));
            if (spoken) speaker.flush();
            this.scroll();
          } else if (ev === "error") {
            throw new Error(data.message);
          }
        }
      }
    } catch (e) {
      answer.classList.add("error");
      answer.replaceChildren(h("p", {}, (raw ? raw + "\n\n" : "") + "⚠ " + (e.message || "Something went wrong.")));
      speaker.stop();
      if (this.talk) this.toggleTalk(false);
    } finally {
      this.sending = false;
      this.els.send.disabled = false;
      this.setStatus("");
      if (this.talk) {
        // Hands-free: listen again once the answer has been spoken.
        if (speaker.busy || speaker.buffer) speaker.onIdle = () => { if (this.talk) this.startListening(true); };
        else this.startListening(true);
      }
    }
  },

  toggleMic() {
    if (this.listening) { this.stopListening(); return; }
    speaker.stop();
    this.startListening(false);
  },

  toggleTalk(on = !this.talk) {
    this.talk = on;
    this.els.talk.textContent = on ? "Talking… (tap to end)" : "Start talking";
    this.els.talk.classList.toggle("primary", on);
    this.els.stop.hidden = !on;
    if (on) { speaker.stop(); this.startListening(true); }
    else { this.stopListening(); speaker.stop(); this.setStatus(""); }
  },

  stopAll() { speaker.stop(); if (this.talk) this.toggleTalk(false); else this.stopListening(); },

  startListening(autoSend) {
    if (!Recognition || this.listening) return;
    if (player.article && !player.el.paused) player.pause();
    const rec = new Recognition();
    rec.lang = navigator.language || "en-US";
    rec.interimResults = true;
    rec.continuous = false;
    let finalText = "";
    rec.onresult = e => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        if (e.results[i].isFinal) finalText += e.results[i][0].transcript;
        else interim += e.results[i][0].transcript;
      }
      this.els.input.value = (finalText + interim).trim();
    };
    rec.onerror = e => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        toast("Microphone access was blocked."); if (this.talk) this.toggleTalk(false);
      }
    };
    rec.onend = () => {
      this.listening = false;
      this.els.mic.classList.remove("primary");
      this.setStatus("");
      const said = finalText.trim();
      if (said) this.send(said, true);
      else if (this.talk && !this.sending) setTimeout(() => { if (this.talk && !this.listening && !this.sending) this.startListening(true); }, 300);
    };
    this.rec = rec;
    this.listening = true;
    this.els.mic.classList.add("primary");
    this.setStatus("Listening…");
    try { rec.start(); } catch { this.listening = false; this.setStatus(""); }
  },

  stopListening() {
    if (this.rec && this.listening) { try { this.rec.stop(); } catch { /* already stopped */ } }
    this.listening = false;
    if (this.els) this.els.mic.classList.remove("primary");
  },
};

// ---------- start ----------

async function start() {
  try {
    await refresh();
  } catch (e) {
    if (!(e instanceof AuthError)) view().replaceChildren(h("p", { class: "error center" }, "Couldn't reach the server: " + e.message));
    return;
  }
  state.signedIn = true;
  document.getElementById("add-form").hidden = false;
  document.getElementById("signout").hidden = false;
  render();
}

document.addEventListener("DOMContentLoaded", () => {
  player.init();

  window.addEventListener("hashchange", () => {
    if (location.hash.startsWith("#/a/")) state.tab = "summary";
    if (discuss.scope && location.hash !== discuss.hash) { discuss.reset(); discuss.scope = null; }
    render();
    window.scrollTo(0, 0);
  });

  document.getElementById("add-form").addEventListener("submit", async e => {
    e.preventDefault();
    const input = document.getElementById("add-url");
    const btn = e.target.querySelector("button");
    btn.disabled = true;
    try { await saveLink(input.value.trim()); input.value = ""; render(); }
    catch (err) { report(err); }
    finally { btn.disabled = false; }
  });

  document.getElementById("text-btn").addEventListener("click", () => {
    state.showTextForm = !state.showTextForm;
    if (location.hash.startsWith("#/a/")) location.hash = "#/"; else render();
  });

  document.getElementById("signout").addEventListener("click", async () => {
    await fetch("/web/signout", { method: "POST", credentials: "same-origin", headers: { "X-Readcast-Web": "1" } }).catch(() => null);
    showSignIn("Signed out.");
  });

  // Space toggles playback; J/L skip, like most web players.
  document.addEventListener("keydown", e => {
    if (e.target.closest("input, textarea, select, button, a") || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === " " && player.article) { e.preventDefault(); player.toggle(); }
    else if (e.key === "j" && player.article) player.skip(-15);
    else if (e.key === "l" && player.article) player.skip(30);
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && state.signedIn) refresh().then(() => { if (!inChat() && document.activeElement?.id !== "search") render(); }).catch(report);
  });

  start();
});
