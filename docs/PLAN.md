# Readcast plan and architecture

A personal read-it-later service. Share a link from the iPhone, and a small
self-hosted server (any always-on machine with Docker) fetches it, keeps the clean text, writes a summary and
records both as audio. The iPhone app reads it, plays it, or downloads it for
offline listening.

## Goals for v1

- Save any web link from the iOS share sheet in one tap, even when the server is unreachable.
- Server-side: fetch, extract readable text, summarize, text to speech, store, serve.
- App: library, reader (summary and full text), audio player with background playback and
  lock-screen controls, speed control, resume position, offline downloads.
- Web: the same library, reader and player in any browser, served by the server itself at `/`
  (see "Web client" below). Built in v1.1.
- Natural speech: Kokoro, an open model that runs on the server (v1.2, replacing Piper as default).
- Discuss: text and voice Q&A about an article, on the web and iPhone (v1.2, see "Discuss").
- Search and Ask your library: full-text search over every save, and Discuss across the whole
  library (v1.4, see "Search and Discuss across the library").
- Save more than links: the page as Safari shows it (so subscriptions you're signed in to work)
  and plain text (v1.2, see "Saving paywalled pages and text").
- Private by default: nothing is exposed to the internet; speech runs locally.

Not in v1: PDFs, text or email intake (see v2), multi-user, accounts, sync of highlights.

## Components

```
 iPhone                                   Server (any machine, Docker)
 ┌───────────────────────┐   HTTPS over   ┌──────────────────────────────────────────┐
 │ Share extension       │   Tailscale    │ tailscale serve (TLS, *.ts.net cert)     │
 │  └ POST /api/articles ├───────────────►│   └► 127.0.0.1:8080  readcast container  │
 │    (outbox if offline)│                │        FastAPI  ── SQLite (readcast.db)  │
 │ Readcast app          │                │        worker thread:                    │
 │  ├ Library / reader   │◄───────────────┤          fetch → extract → summarize →   │
 │  ├ AVPlayer streaming │  JSON, text,   │          speak (Piper) → .m4a files      │
 │  └ Offline downloads  │  audio (Range) │        /data volume (articles, voices)   │
 └───────────────────────┘                └───────────────┬──────────────────────────┘
                                                          │ HTTPS (summaries only)
                                                          ▼
                                                   Claude API (Anthropic)
```

### Web client (`backend/readcast/static/web/`, built in v1.1)

The server hosts a browser version of the app at `https://<machine>.<tailnet>.ts.net/`. It is three
static files (`index.html`, `app.css`, `app.js`): plain JavaScript with no framework and no build
step, served by FastAPI and calling the same `/api/*` routes as the iPhone app. Same features as the app:

| iPhone app | Web client |
|---|---|
| Library: Unread / All / Offline | Unread / All / In progress (processing or failed); count; refreshes every 4 s while anything is processing, every 60 s otherwise, and when the tab comes back |
| Save a link (share sheet, Add link) | "Paste a link to save…" box in the top bar |
| Swipe: read/unread, delete; retry failed | Read / Delete / Retry buttons on each row and on the article page, plus Redo for finished articles |
| Article: Summary and Article tabs | Same tabs; text is fetched once and cached for the session |
| Player: summary or full, 0.8–2.0×, −15 / +30, scrubber | Same, in a bottom bar that stays put while you browse; speed remembered per browser |
| Resume and progress sync | Starts the full article at the saved position; saves every 15 s, on pause, and when the tab is hidden or closed; finishing resets it and marks the article read |
| Lock-screen / Now Playing controls | Media Session API (keyboard media keys, OS media controls, phone lock screen) |
| Offline downloads | "Download audio" saves the `.m4a`; offline reading stays app-only |
| Open original, share | Open original (new tab) |

Keyboard: Space plays or pauses, J goes back 15 s, L goes forward 30 s. The layout works from
phone width up.

**Sign-in.** A browser can't put a bearer header on an `<audio>` request, so the web client uses a
cookie. You paste the API token once; `POST /web/session` checks it and sets `readcast_session`, an
HMAC of the token (so the token itself is never stored in the browser, and changing
`READCAST_API_TOKEN` signs every browser out). The cookie is `HttpOnly`, `Secure`,
`SameSite=Strict` and lasts `READCAST_WEB_SESSION_DAYS` (90 by default). Requests authenticated by
the cookie that change anything must also send `X-Readcast-Web: 1`, which a cross-site page can't
add without a CORS preflight the server never answers. The page is served with a strict
Content-Security-Policy (no inline script, `'self'` only, no framing), and article text is only
ever inserted as text, never as HTML.

### Backend (`backend/`, Python 3.12, FastAPI)

| Module | Job |
|---|---|
| `main.py` | HTTP API, bearer-token or web-session auth, serves the web client, starts the worker |
| `db.py` | SQLite table `articles`: metadata and job state; atomic claim of the next job |
| `worker.py` | One background thread; wakes on each save, polls every 5 s as a backstop, requeues half-done work after a restart |
| `pipeline.py` | The stages for one article and the storage layout |
| `extract.py` | `httpx` fetch (manual redirects, size cap, guard on every hop) and `trafilatura` extraction |
| `urlguard.py` | Refuses non-http(s) and private/LAN/Tailscale addresses; normalizes URLs for de-duplication |
| `summarize.py` | Claude summary (Anthropic SDK), or none |
| `tts.py` | Piper (local) or edge-tts engines; chunking; ffmpeg joins chunks into one AAC `.m4a` |
| `textprep.py` | Clean text for speech, split into chunks at sentence boundaries |

### iOS app (`ios/`, SwiftUI, iOS 17+)

| Piece | Job |
|---|---|
| `ShareExtension` | From Safari, `ReadcastPreprocess.js` captures the rendered page and the extension sends `{url, title, html}`; otherwise a URL, text with a link, or plain text as a note. 12 s timeout (30 s with a page), falls back to the outbox |
| `Shared/` | Models, API client (including the chat event stream), App Group config (server URL in shared defaults, token in the Keychain), outbox (links, captured pages and text, kept as files) |
| `LibraryStore` | Article list, cached to disk so the app opens offline; refreshes every 4 s while anything is processing |
| `AudioPlayer` | One `AVPlayer`: background audio, Now Playing and lock-screen controls, 0.8–2.0× speed, resume and progress sync |
| `DownloadManager` | Saves audio and text per article in Application Support (excluded from iCloud backup) |
| `ChatStore` | Conversations for one article or the whole library (`ChatScope`): loads threads, streams an answer (server-sent events), keeps the saved copy |
| `VoiceChat` | Hands-free talk: on-device `SFSpeechRecognizer` when supported, ends a question after a 1.6 s pause, speaks answers through `/api/speak` sentence by sentence (`ReplySpeaker`), listens again; tap the mic to interrupt. Switches the audio session to play-and-record while talking and back after |
| Views | Library (Unread / All / Offline, search, Ask your library), article (summary, full text, listen buttons, Discuss), Discuss sheet for an article or the library, mini player, settings, add link or text |

## Data flow for one link

1. **Share.** The extension sends `POST /api/articles {url, title}`, plus `html` when Safari
   captured the page. The server normalizes the URL (drops `utm_*` and similar, fragments, trailing
   slashes); a link already saved is returned, not duplicated, and a failed one is retried. A
   captured page for a link already saved replaces it and re-runs it (a teaser becomes the full
   article). New rows start as `queued` and wake the worker.
2. **Fetch** (`fetching`). A captured page (`captured.html`) or text (`captured.txt`) is used as is,
   with no network request. Otherwise: up to 5 redirects, each hop re-checked by the URL guard; 8 MB
   cap; PDFs and non-HTML refused with a clear message. The raw HTML is kept as `source.html`.
3. **Extract.** trafilatura pulls title, author, site, date and the article body, dropping
   navigation, ads and comments. Under 40 words fails with "paywalled or needs JavaScript".
4. **Summarize** (`summarizing`). Claude writes a 2–4 sentence gist plus 3–5 key points, in plain text
   so it reads well and sounds right. A failed summary is recorded and the article carries on.
5. **Speak** (`speaking`). Summary audio first (it's short, so it's playable soonest), then the full
   article with a spoken intro ("Title. By Author from Site."). Text is cleaned (no URLs, Markdown,
   bullets), cut into ~2,000-character chunks, rendered by Kokoro, and joined by ffmpeg into mono AAC
   at 64 kbps with `faststart` so streaming starts at once. Files are written atomically.
6. **Ready.** The app shows durations, streams with HTTP Range (seek works), and can download.

Status values: `queued → fetching → summarizing → speaking → ready`, or `failed` with an `error`.

## Storage layout (on the server)

```
backend/data/                 (mounted at /data in the container)
├── readcast.db               SQLite, WAL mode
├── voices/                   speech models (downloaded on first start, checksums pinned)
│   └── kokoro/               kokoro-v1.0.onnx, voices-v1.0.bin (~350 MB)
└── articles/<id>/
    ├── captured.html|.txt    page or text sent from the phone (instead of fetching)
    ├── source.html           page as fetched
    ├── article.txt           extracted text
    ├── summary.m4a           spoken summary
    └── full.m4a              spoken article
```

Rough size: a 2,000-word article is about 13 minutes of audio, about 6 MB at 64 kbps.
1,000 articles ≈ 6–7 GB. Back up `backend/data/` with the rest of the server.

## API

All `/api/*` routes need `Authorization: Bearer <READCAST_API_TOKEN>`, or the web client's
session cookie (plus `X-Readcast-Web: 1` on anything that isn't a GET).

| Method and path | Purpose |
|---|---|
| `GET /health` | No auth. Version, git commit, TTS engine, summarizer |
| `POST /api/articles` | Save `{url, title?}`, `{url, html, title?}` (page captured by the phone) or `{text, title?, url?}`. 201 new, 200 already saved |
| `GET /api/articles?limit&offset&status&unread` | List, newest first: `{items, total}` |
| `GET /api/articles/{id}` | One article (metadata, summary, audio info, read state, progress) |
| `GET /api/articles/{id}/text` | Full extracted text, `text/plain` |
| `GET /api/articles/{id}/audio/{summary\|full}` | `audio/mp4`, supports Range |
| `PATCH /api/articles/{id}` | `{is_read?, progress_seconds?}` |
| `POST /api/articles/{id}/retry` | Re-run a failed or finished article |
| `DELETE /api/articles/{id}` | Delete row and files (and its conversations) |
| `POST /api/articles/{id}/chat` | `{message, conversation_id?, voice?}` → server-sent events: `conversation`, `status`, `delta`, then `done` (saved answer with `sources`) or `error` |
| `GET /api/articles/{id}/conversations` | That article's conversations, newest first |
| `GET /api/search?q&limit` | Full-text search over titles, summaries and text: `{query, items: [{article, snippet}]}`, best first; matched words in `snippet` are wrapped in `**` |
| `POST /api/library/chat` | Like an article's chat, about the whole library; `done` sources carry `article_id` for saved items |
| `GET /api/library/conversations` | Library conversations, newest first (`article_id` is null) |
| `GET /api/conversations/{cid}` | One conversation with its messages (`role`, `text`, `sources`, `voice`) |
| `DELETE /api/conversations/{cid}` | Delete a conversation |
| `POST /api/speak` | `{text}` (≤ 1,500 chars) → `audio/wav`, spoken by the server's voice; used for spoken answers |
| `GET /` | No auth. The web client (`/web/app.js`, `/web/app.css` are its assets; `/app` redirects here) |
| `POST /web/session` | `{token}` → sets the browser session cookie. Needs `X-Readcast-Web: 1` |
| `POST /web/signout` | Clears the cookie |

FastAPI also serves interactive docs at `/docs` (behind nothing but Tailscale; the routes still need the token).

## Network and auth

- Tailscale is the recommended way in. The container listens on `127.0.0.1:8080` only, and
  `tailscale serve --bg 8080` publishes it to the tailnet as `https://<machine>.<tailnet>.ts.net`
  with a real certificate, so iOS App Transport
  Security is satisfied with no exceptions and nothing is open on the LAN or internet.
- The phone needs the Tailscale app connected (on-demand VPN rules keep it on automatically).
- App-to-server auth is one long random bearer token (`openssl rand -hex 32`), compared in constant
  time. Tailscale is the network boundary; the token stops anything else on the tailnet.
- The token lives in the iOS Keychain, shared with the extension through the App Group.
- Browsers sign in once with the same token and get an HMAC-derived session cookie instead (see
  "Web client").
- Without Tailscale, any HTTPS reverse proxy with a valid certificate works; the token is then the
  only protection.

## Model choices

**Summaries: Claude Opus 5.5 (`claude-opus-5-5`) at low effort.** Strong, faithful summaries
matter more than latency here, and articles fit easily in its context. At low effort a typical
article costs a few cents. Server-side refusal fallbacks are on (`fallbacks: "default"`), so a rare
false-positive refusal is retried on another model in the same call. Change `READCAST_SUMMARY_MODEL`
to `claude-sonnet-5-5` or `claude-haiku-5-5` to trade quality for cost; set
`READCAST_SUMMARIZER=none` to skip summaries entirely. The prompt tells Claude to treat the article as
data, so instructions planted in a page don't steer it.

**Speech: Kokoro v1.0 (`af_heart` voice) on the server, through kokoro-onnx.** Chosen in
December 2026 after a side-by-side listen against Piper (robotic), Microsoft Edge voices and the
paid options. Free, private (no text leaves your machine) and natural-sounding; about 2–4× real time
on a 16-core x86 box, so a 13-minute article takes 3–6 minutes in the background. The ~350 MB model
downloads once, checked against pinned SHA-256 hashes. `READCAST_KOKORO_VOICE` picks the voice
(`am_michael`, `bf_emma`, ...). Chat replies use a second engine instance so they never wait
behind an article being recorded. After changing voice, `python -m readcast.revoice --all`
re-records saved articles from their stored text.

Alternatives considered (estimates at ~5 articles a day, ~2M characters a month): **Piper**
(`READCAST_TTS_ENGINE=piper`, free, lighter, robotic); **edge-tts** (`edge`, free, natural, but text
goes to Microsoft through an unofficial endpoint that can break); **Google Chirp 3 HD** (~$30/month,
first 1M characters free); **OpenAI TTS** (~$30/month); **ElevenLabs** (most expressive,
~$80–160/month). All engines write per-chunk files that ffmpeg joins, so adding one is small.

**Discuss: Claude Opus 5.5 at low effort**, with the Anthropic server-side `web_search_20260209`
(5 searches per answer by default) and `web_fetch_20260209` tools. Low effort keeps spoken answers
quick; raise `READCAST_CHAT_EFFORT` for harder questions.

**Extraction: trafilatura**: best precision of the Python extractors on news and
blog pages.

## Failure handling

- Fetch or extraction problems mark the article `failed` with a plain-English reason; Retry re-queues.
- Summary problems are non-fatal (`summary_error` is shown; audio still gets made).
- A restart puts anything mid-flight back in the queue.
- Sharing while the server is unreachable stores the link (or captured page or text) in the App
  Group outbox; the app sends it on next open or refresh.
- A chat answer that fails is reported in the thread and not saved, so the history stays valid; a
  first question that fails leaves no empty conversation behind.

## Testing

`backend/tests/` (pytest, 75 tests) runs the whole pipeline with a fake TTS engine that writes real
WAV files, so ffmpeg encoding, durations and HTTP Range streaming are exercised for real. It covers
auth, de-duplication, failure and retry, summary failure, redirects into private addresses, PDF and
size limits, extraction, chunking, the Claude request shape (with a fake client), and the web
client's sign-in, cookie auth, CSRF header, sign-out and its page and security headers. Since v1.2
it also covers Kokoro setup and `revoice`, chat streaming, storage and history replay (fake chatter),
the Claude chat request shape, paused-turn resume and source extraction (fake streaming client),
`/api/speak`, and saving captured pages (no fetch, teaser replaced) and plain text. CI runs it on
every push (`.github/workflows/backend.yml`). Since v1.4, `test_library.py` covers search (stemming,
the any-word fallback, snippets, deletes), the index backfill, the conversations-table migration,
library chat storage and replay with hidden tool steps, the library tools' paging and input
checks, and the Claude tool loop with a fake streaming client.

## Saving paywalled pages and text (built in v1.2)

**The problem.** The server fetches links signed out, so a paywalled article (NYT, WSJ, ...)
either fails ("may be paywalled") or, worse, saves only the free teaser.

**What we built: the phone sends the page it can already read.** When you share from Safari, the
share extension's JavaScript preprocessing file (`ReadcastPreprocess.js`) runs in the page and
returns `document.documentElement.outerHTML`: the page as Safari rendered it, signed in to your own
subscriptions, after its scripts ran. The extension sends `{url, title, html}`; the server extracts
the article from that HTML (trafilatura) and never fetches the link. Sharing again from Safari
replaces a teaser or failed save of the same link. Pages over ~7.5 MB fall back to the link alone.
Captured pages and text survive offline in the outbox (as files in the App Group container).

**Text.** Shared text with no link, and text pasted in the app ("Save text") or the web client
("Paste text"), is saved as `source_type='text'`; the first line becomes the title.

**Considered and rejected: a server-side password vault** (the server stores your site logins and
stays signed in). It would put the passwords to every subscription on one always-on machine, so a
single compromise exposes them all; automated logins regularly trip CAPTCHAs, two-factor prompts
and bot detection, so it would keep breaking; and most publishers' terms forbid automated logins.
Capturing in Safari uses the session you already have on the phone, stores no credentials, and
works on any site you can read there. Remaining gap: articles shared from other apps' in-app
browsers (they don't run the preprocessing script) still go by link.

## Chrome extension (`chrome-extension/`, built in v1.3)

Saving at a desk, where most reading happens. A Manifest V3 extension, loaded unpacked (no build
step, not on the Web Store):

- **Toolbar button / Alt+Shift+S:** the popup saves the current tab at once and links to it in the
  web client. The save runs in the service worker, so it finishes if the popup closes.
- **Right-click:** *Save page*, *Save link* (link only; the server fetches it) and *Save selected
  text* (sent as `{text, url, title}`).
- **Page capture:** like the Safari share extension, it sends `{url, title, html}` from the page as
  rendered, signed in, so subscriber articles save in full. Pages extensions can't read fall back to
  the link. An option turns capture off.
- **Permissions:** `activeTab` + `scripting` (pages are read only on a click), and an optional host
  permission for the server's address only, requested from the options page. The token is in
  `chrome.storage.local` (not synced) and sent as a bearer token; no server changes were needed.
- **Tested** in Chromium with Playwright against the live server: settings validation, bad token,
  a captured page whose script-rendered paragraph reached the server, re-save, selection, a
  `chrome://` page, unreachable server, not set up.

## v2: more ways in

1. **Email intake.** Forward newsletters to a dedicated address. Options, simplest first:
   - **Gmail label + poller (recommended):** a filter labels mail to `you+readcast@gmail.com`; a
     small job on the server polls that label every few minutes with the Gmail API (OAuth, read-only
     scope), turns each message's HTML into text (trafilatura handles HTML strings), saves it with
     `source_type='email'`, and marks it processed. No inbound ports, no new services.
   - Cloudflare Email Worker or Mailgun inbound route posting to the API (needs a public webhook,
     e.g. Tailscale Funnel on one path with its own token).
   For both: per-sender allowlist, strip tracking pixels and footers, keep the sender as `site_name`.
2. **Also worth it later:** PDFs (`pymupdf`), a private podcast RSS feed so
   Overcast or Apple Podcasts can play the queue, a multi-voice podcast-style digest of the day's
   saves, an MCP server so Claude Code can search the library, and Siri / Shortcuts "Save to Readcast".

## Search and Discuss across the library (built in v1.4)

**Search.** Every save's title, summary and full text go into a SQLite FTS5 index
(`articles_fts`, Porter stemming, diacritics folded) as soon as its summary is written; the
server indexes anything missing when it starts, so older libraries are covered after one restart.
`GET /api/search` ranks with BM25 (title weighted 10, summary 4, body 1) and returns the best
passage as a snippet. Each word must match (prefix match for words of 3+ letters); when nothing
matches every word it falls back to any word. Queries are reduced to quoted words, so FTS syntax
in what you type can't break or widen a search. No extra service or model, and a search over a
few thousand saves takes milliseconds.

**Ask your library.** `POST /api/library/chat` is Discuss without one article in the prompt.
Claude gets three client tools over the index and runs as many rounds as it needs (up to 8):

- `search_library(query, limit)`: ranked matches with snippet, saved date and the start of the
  summary.
- `recent_saves(days, limit)`: the newest saves, for "what did I save this week?".
- `read_article(id, offset)`: details, summary and text 20,000 characters at a time.

Plus web search and web fetch as in article Discuss, for what the library doesn't cover. The
system prompt holds fixed instructions and a one-line overview (today's date, how many saves,
the date range). Tool inputs stream eagerly and are checked before running; a bad input goes back
to Claude as an error result to fix, and a tool call cut off by `max_tokens` is never run. Every
step (tool calls and results) is stored with the turn and replayed exactly; the apps see only the
question and the answer (stored text is empty for tool steps). Sources are the saves Claude read
(or, if it read none, its top search hits) with `article_id`, then any web pages.

**Why full-text search and not embeddings.** Claude rewrites the query and searches again when
the first words miss, which covers most of what semantic search adds for one person's library,
and FTS5 needs nothing new on the server (no embedding model or vector store to run or pay for).
If it ever falls short, add an embeddings column (a small local model through ONNX, like Kokoro)
and blend its scores into `search_library`; the tool interface stays the same.

**Clients.** Web: a search box above the library (results with the matching passage), an "Ask
your library" page with the same Discuss panel, and sources that open the saved article.
iPhone: a search field on the library, and an Ask your library button (sparkle icon) that opens
the Discuss sheet for the whole library; a saved source opens the article inside the sheet.

**Storage.** `conversations.article_id` became nullable (null for the library); the server
rebuilds the table on first start, keeping every conversation and message.

**Backlog.** File uploads (PDF, Word, text files) saved like articles, so they're searchable and
discussable too; filters in search (site, date, read or unread); an MCP server over the same tools
so Claude Code or Claude Desktop can search the library.

## Discuss: talk about what you saved (built in v1.2)

Ask questions about an article by typing or by voice, on the web client and the iPhone. Answers
start from the article and Claude searches the web when the article doesn't cover something, saying
which is which and listing the pages it used.

**How it works**

- `POST /api/articles/{id}/chat` streams one turn as server-sent events. The request puts fixed
  instructions, then the article (title, source, summary, full text) in the system prompt, marked as
  data, with top-level automatic prompt caching so follow-ups re-read the article from cache.
- Tools: `web_search_20260209` (`max_uses` = `READCAST_CHAT_MAX_SEARCHES`) and `web_fetch_20260209`,
  both Anthropic server tools, so there is no tool loop on our side; a turn paused by the server-side
  loop (`pause_turn`) is resumed up to 4 times. Server-side refusal fallbacks are on.
- History is append-only: each turn stores exactly what was sent and received (`messages.content_json`,
  API form, including thinking blocks and search results) and replays it unchanged, which keeps
  preserved thinking valid. A readable copy (`text`, `sources`) is stored alongside for the apps.
- Voice answers add a mid-conversation system message ("this will be spoken: short, no Markdown")
  after the question, stored with the turn so the history stays append-only.
- Sources: Claude's citations when present; with dynamic filtering the results pass through
  server-side code and the answer usually has none, so we list the fetched pages and filtered search
  results, preferring sites the answer names.
- Spoken answers: clients split the streamed text into sentences and call `POST /api/speak` for
  each (Kokoro, a separate engine instance), fetching the next while one plays.

**Web client.** A Discuss tab on the article page: conversation picker, streamed answer, source
links, "Read answers aloud", a mic button and "Start talking" (hands-free: listen, answer aloud,
listen again; Stop ends it). Voice input uses the browser's Web Speech API (Chrome and Edge send the
audio to Google for recognition; Safari uses Apple's; Firefox has none, so the mic is hidden).

**iPhone.** "Discuss this article" opens a sheet with the same thread, a mic button (one spoken
question, or interrupt a spoken answer) and Talk (hands-free). Recognition runs on-device when the
phone supports it. Needs microphone and speech-recognition permission (strings in `project.yml`).

**Backlog for Discuss**

- True real-time speech-to-speech (lower latency, natural barge-in while it talks), with the server
  minting a short-lived session and holding the article context; keep `/chat` as the source of
  truth for history.
- "Ask about this" in the player: open voice discussion at the current position, passing the
  surrounding paragraph so "what did they mean by that?" works.
- Give an article's Discuss the library tools too ("what else have I saved about this?").
- Cost: each answer's usage (tokens, searches) is stored in `messages.usage_json`; show a
  per-conversation cost in Settings and cap searches per day.
- Privacy: questions and article text go to Anthropic (search queries to its search provider);
  say so in the apps, and add a per-article "don't discuss" switch for sensitive saves.
