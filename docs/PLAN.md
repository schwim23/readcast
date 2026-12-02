# Readcast v1 plan and architecture

A personal read-it-later service. Share a link from the iPhone, and a small
self-hosted server (any always-on machine with Docker) fetches it, keeps the clean text, writes a summary and
records both as audio. The iPhone app reads it, plays it, or downloads it for
offline listening.

## Goals for v1

- Save any web link from the iOS share sheet in one tap, even when the server is unreachable.
- Server-side: fetch, extract readable text, summarize, text to speech, store, serve.
- App: library, reader (summary and full text), audio player with background playback and
  lock-screen controls, speed control, resume position, offline downloads.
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

### Backend (`backend/`, Python 3.12, FastAPI)

| Module | Job |
|---|---|
| `main.py` | HTTP API, bearer-token auth, starts the worker |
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
| `ShareExtension` | Pulls the URL out of the share (URL or text with a link), POSTs it with a 12 s timeout, falls back to the outbox |
| `Shared/` | Models, API client, App Group config (server URL in shared defaults, token in the Keychain), outbox |
| `LibraryStore` | Article list, cached to disk so the app opens offline; refreshes every 4 s while anything is processing |
| `AudioPlayer` | One `AVPlayer`: background audio, Now Playing and lock-screen controls, 0.8–2.0× speed, resume and progress sync |
| `DownloadManager` | Saves audio and text per article in Application Support (excluded from iCloud backup) |
| Views | Library (Unread / All / Offline), article (summary, full text, listen buttons), mini player, settings, add link |

## Data flow for one link

1. **Share.** The extension sends `POST /api/articles {url, title}`. The server normalizes the URL
   (drops `utm_*` and similar, fragments, trailing slashes); a link already saved is returned, not
   duplicated, and a failed one is retried. New rows start as `queued` and wake the worker.
2. **Fetch** (`fetching`). Up to 5 redirects, each hop re-checked by the URL guard; 8 MB cap; PDFs
   and non-HTML refused with a clear message. The raw HTML is kept as `source.html`.
3. **Extract.** trafilatura pulls title, author, site, date and the article body, dropping
   navigation, ads and comments. Under 40 words fails with "paywalled or needs JavaScript".
4. **Summarize** (`summarizing`). Claude writes a 2–4 sentence gist plus 3–5 key points, in plain text
   so it reads well and sounds right. A failed summary is recorded and the article carries on.
5. **Speak** (`speaking`). Summary audio first (it's short, so it's playable soonest), then the full
   article with a spoken intro ("Title. By Author from Site."). Text is cleaned (no URLs, Markdown,
   bullets), cut into ~2,000-character chunks, rendered by Piper, and joined by ffmpeg into mono AAC
   at 64 kbps with `faststart` so streaming starts at once. Files are written atomically.
6. **Ready.** The app shows durations, streams with HTTP Range (seek works), and can download.

Status values: `queued → fetching → summarizing → speaking → ready`, or `failed` with an `error`.

## Storage layout (on the server)

```
backend/data/                 (mounted at /data in the container)
├── readcast.db               SQLite, WAL mode
├── voices/                   Piper voice models (downloaded on first start)
│   └── en_US-lessac-medium.onnx(.json)
└── articles/<id>/
    ├── source.html           page as fetched
    ├── article.txt           extracted text
    ├── summary.m4a           spoken summary
    └── full.m4a              spoken article
```

Rough size: a 2,000-word article is about 13 minutes of audio, about 6 MB at 64 kbps.
1,000 articles ≈ 6–7 GB. Back up `backend/data/` with the rest of the server.

## API

All `/api/*` routes need `Authorization: Bearer <READCAST_API_TOKEN>`.

| Method and path | Purpose |
|---|---|
| `GET /health` | No auth. Version, TTS engine, summarizer |
| `POST /api/articles` | Save `{url, title?}`. 201 new, 200 already saved |
| `GET /api/articles?limit&offset&status&unread` | List, newest first: `{items, total}` |
| `GET /api/articles/{id}` | One article (metadata, summary, audio info, read state, progress) |
| `GET /api/articles/{id}/text` | Full extracted text, `text/plain` |
| `GET /api/articles/{id}/audio/{summary\|full}` | `audio/mp4`, supports Range |
| `PATCH /api/articles/{id}` | `{is_read?, progress_seconds?}` |
| `POST /api/articles/{id}/retry` | Re-run a failed or finished article |
| `DELETE /api/articles/{id}` | Delete row and files |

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

**Speech: Piper, `en_US-lessac-medium`, on the server.** Free, private (no text leaves your
machine), and fast on CPU (roughly 10–30× real
time on a modern x86 box). **Optional: edge-tts** (`READCAST_TTS_ENGINE=edge`): more natural voices and free, but the article text goes to
Microsoft. Both write per-chunk files that ffmpeg joins, so switching is one setting.

**Extraction: trafilatura**: best precision of the Python extractors on news and
blog pages.

## Failure handling

- Fetch or extraction problems mark the article `failed` with a plain-English reason; Retry re-queues.
- Summary problems are non-fatal (`summary_error` is shown; audio still gets made).
- A restart puts anything mid-flight back in the queue.
- Sharing while the server is unreachable stores the link in the App Group outbox; the app sends it on
  next open or refresh.

## Testing

`backend/tests/` (pytest, 34 tests) runs the whole pipeline with a fake TTS engine that writes real
WAV files, so ffmpeg encoding, durations and HTTP Range streaming are exercised for real. It covers
auth, de-duplication, failure and retry, summary failure, redirects into private addresses, PDF and
size limits, extraction, chunking and the Claude request shape (with a fake client). CI runs it on
every push (`.github/workflows/backend.yml`).

## v2: more ways in

The table already has `source_type` (`url` now; `text` and `email` next).

1. **Text intake.** `POST /api/articles` accepts `{text, title?}` as an alternative to `url`; the
   pipeline skips fetch and extract. The share extension already accepts text; when the shared text
   has no link, send the text itself. Also covers notes and pasted newsletters.
2. **Email intake.** Forward newsletters to a dedicated address. Options, simplest first:
   - **Gmail label + poller (recommended):** a filter labels mail to `you+readcast@gmail.com`; a
     small job on the server polls that label every few minutes with the Gmail API (OAuth, read-only
     scope), turns each message's HTML into text (trafilatura handles HTML strings), saves it with
     `source_type='email'`, and marks it processed. No inbound ports, no new services.
   - Cloudflare Email Worker or Mailgun inbound route posting to the API (needs a public webhook,
     e.g. Tailscale Funnel on one path with its own token).
   For both: per-sender allowlist, strip tracking pixels and footers, keep the sender as `site_name`.
3. **Also worth it later:** PDFs (`pymupdf`), a private podcast RSS feed so
   Overcast or Apple Podcasts can play the queue, a multi-voice podcast-style digest of the day's
   saves, an MCP server so Claude Code can search the library, and Siri / Shortcuts "Save to Readcast".

## Backlog: talk about what you saved

Ask questions about an article and get answers that start from the article itself, with Claude
researching beyond it when the article doesn't say. Three surfaces, one backend.

**What it does**

- Text Q&A in the app: a "Discuss" tab on the article screen, threaded per article.
- Text Q&A in a browser: the same conversation from a laptop, at a small page the server hosts.
- Live voice discussion in the app: talk about the article hands-free, interrupting naturally.
- Answers say which parts come from the article and which from the web, with links for the latter.

**Sketch of the approach**

1. **Chat endpoint.** `POST /api/articles/{id}/chat {message, conversation_id?}` streams the reply
   (server-sent events). Each turn calls Claude (Opus 5.5 by default, same setting style as
   summaries) with:
   - the article's title, source and full extracted text in the system prompt, marked as data to
     answer from and never as instructions; cached with prompt caching so follow-ups are cheap;
   - the article's summary, so short answers can lean on it;
   - the server-side **web search** and **web fetch** tools, so Claude can look things up, check
     claims and pull in newer information, citing what it used;
   - optionally a `search_library` tool over the user's other saved articles ("what else have I
     saved about this?"), backed by SQLite FTS5.
   Conversations are stored in a new `conversations` / `messages` table keyed by article, and
   `GET /api/articles/{id}/conversations` lists them so any device can pick up a thread.
2. **App, text.** A Discuss tab with a chat view that streams tokens, shows citation links, and keeps
   working offline for reading past conversations (new questions need the server).
3. **Browser, text.** A minimal page served by the backend at `/discuss/{id}` (static HTML + JS
   calling the same endpoint), reachable over Tailscale. It needs its own sign-in: a one-time
   pairing code shown in the app that sets a cookie, so the API token never goes in a URL.
4. **App, live voice.** Two stages:
   - *First version, built from parts we have:* on-device speech recognition (Apple's Speech
     framework) turns the question into text, the chat endpoint streams the answer, and the app
     speaks it sentence by sentence as text arrives (AVSpeechSynthesizer, or Piper audio chunks from
     the server). Tap or voice activity to interrupt. Works with the existing player's audio session,
     and pauses article playback while you talk.
   - *Later:* a true real-time speech-to-speech session for lower latency and natural barge-in, with
     the server minting a short-lived session and holding the article context and tools. Pick the
     provider when this is built; keep the chat endpoint as the source of truth for history.
5. **"Ask about this" while listening.** A button in the player that opens voice discussion at the
   current position, passing the surrounding paragraph so "what did they mean by that?" works.

**Things to decide or watch**

- Cost: web search and long articles add up; cap tool calls per turn and show a per-conversation
  cost in Settings.
- Safety: article text and search results are untrusted. Keep them as data in the prompt, give the
  model no tools that change anything, and don't follow instructions found in either.
- Privacy: questions and article text go to Anthropic (and search queries to its search provider);
  say so in the app, and keep a per-article "don't discuss" switch for sensitive saves.
- Tests: a fake Claude client that returns tool-use turns, so the endpoint, streaming, storage and
  citation rendering are tested without network.
