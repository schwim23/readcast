<p align="center">
  <img src="assets/logo/readcast-logo.svg" width="160" alt="Readcast logo">
</p>

<h1 align="center">Readcast</h1>

A personal read-it-later app that turns saved articles into natural-sounding audio, and lets you
talk with Claude about what you saved, on your iPhone or in a browser.

Share a page from Safari (or any app) to Readcast. A small self-hosted server keeps the clean text,
writes a short summary with Claude, and reads both the summary and the full article aloud with a
natural local voice (Kokoro). Read, listen, download for offline, or open **Discuss** to ask
questions about the article by typing or by voice. Search finds anything you've saved, and **Ask
your library** discusses everything at once ("what have I read about solid-state batteries?").

```
iPhone share sheet ─┐                                             your server (Docker)
Readcast iPhone app ├─(HTTPS + token or session, via Tailscale)──► ├─ capture or fetch + extract (trafilatura)
Web browser, Chrome ┘                                             ├─ summarize (Claude)
                                                                  ├─ speak (Kokoro TTS → .m4a)
                                                                  ├─ search index (SQLite FTS5)
                                                                  ├─ Discuss one article or the whole library (Claude + web search)
                                                                  └─ store + serve (SQLite + files, web client)
```

## Screenshots

The web client, with a few demo articles.

**Listen to an article or its summary**

<img src="docs/screenshots/article.png" width="720" alt="An article about how the Moon formed, with its summary on screen and the full-article audio playing">

**Discuss it with Claude**

<img src="docs/screenshots/discuss.png" width="560" alt="A question about the article in the Discuss tab, with Claude's answer below it">

**Your library**

<img src="docs/screenshots/library.png" width="720" alt="The library, listing four unread articles with their listening times">

## Features

**Saving**
- Share sheet: from Safari, Readcast sends the page as you see it, so articles on sites you
  subscribe to save in full instead of as a paywall teaser. From other apps it takes the link, or
  text with no link as a note. Shares wait in an outbox when the server is unreachable.
- Paste a link or text in the app or the web client.
- Daily newsletter: optionally saves each morning's [MikeCast](https://mikecast.io) briefing at
  7:30 AM New York time, with its summary, audio and Discuss like any other article. See
  [docs/SETUP-SERVER.md](docs/SETUP-SERVER.md#daily-mikecast-briefing).
- Chrome extension for your desktop browser: a toolbar button (or Alt+Shift+S) saves the page as
  you see it, and right-click saves a link or selected text. See
  [chrome-extension/README.md](chrome-extension/README.md).

**Reading and listening**
- Library with Unread / All / Offline filters (web: Unread / All / In progress); mark read, retry,
  delete.
- Article view with Summary and full Article tabs.
- Natural speech from Kokoro, an open model that runs on your server (free, private; Piper and
  Microsoft Edge voices are optional). Summary and full-article audio.
- Player with 0.8x to 2x speed, skip back 15 s / forward 30 s, and lock-screen and media-key
  controls. The full article resumes where you left off, and that position syncs between the phone
  and browsers.
- Offline downloads of audio and text on the iPhone.

**Discuss**
- Ask questions about an article and get answers that start from the article; Claude searches the
  web for what it doesn't cover and lists its sources.
- By text, or by voice: ask one question out loud, or start a hands-free conversation that answers
  aloud in the same voice and listens again. In a browser, voice needs one with speech recognition
  (Chrome, Edge or Safari; not Firefox). Conversations are saved on the server per article, so
  they're shared between devices.

**Search and Ask your library**
- Search box over everything you've saved: titles, summaries and full text, with word stemming
  (search "charging" finds "charge") and the matching passage shown under each result. Older
  saves are indexed the first time the server starts with this version.
- Ask your library: Discuss across all your saves at once, by text or voice. Claude searches your
  library (a few different searches when the first misses), reads the saves that matter, connects
  them, and names them as sources you can tap to open; it checks the web only when your saves
  don't cover the question. Good for "what did I save this week?", "what do my saves say about
  rate cuts?" or "summarize everything I've read about the Knicks".

**Web client**
- Everything above except offline downloads, in any browser on your tailnet at
  `https://your-server.<tailnet>.ts.net/`. Sign in with the API token; the sign-in lasts 90 days.

**Status:** the server, web client and Chrome extension are tested (unit tests plus browser tests
against a live server). The iPhone app, including the v1.2 code, builds in Xcode and runs on an
iPhone; it has no automated tests.

Email intake, PDF and file uploads (which search and Ask your library will cover too) and a podcast
feed are planned; see [docs/PLAN.md](docs/PLAN.md) for the
architecture, model and voice choices, and the backlog.

## Where the backend runs

Any always-on machine that can run Docker: a Linux box, a Mac mini, a NAS or a small cloud VM.
It needs about 2 GB for the Docker image and voice model, plus room for audio: about 0.5 MB per minute of
speech (64 kbps AAC), so a few MB for a typical article. It also needs an internet connection.
Your phone reaches it over HTTPS; [Tailscale](https://tailscale.com) is the recommended way,
so nothing is exposed to the internet.

## Repo layout

| Path | What it is |
|---|---|
| `backend/` | Python FastAPI service, worker pipeline, web client (`readcast/static/web/`), Dockerfile, compose file, tests |
| `ios/` | SwiftUI app and share extension (XcodeGen `project.yml`) |
| `chrome-extension/` | Chrome extension for saving from a desktop browser (load unpacked; no build step) |
| `docs/PLAN.md` | Architecture, data flow, API, storage, model choices, v2 roadmap, backlog |
| `docs/SETUP-SERVER.md` | Running the backend on your own machine, reached via Tailscale; changing the voice; chat settings |
| `docs/SETUP-XCODE.md` | Building and installing the app on your iPhone; testing sharing, page capture and Discuss |
| `assets/logo/` | Logo, app icon and favicon sources (SVG); `scripts/render_logo.py` renders the PNGs |

## Quickstart

The typical split: the backend runs on an always-on machine (a home Linux box, say), and you
build the iOS app in Xcode on your Mac. The two only meet through your phone, over Tailscale.

1. **Server:** follow [docs/SETUP-SERVER.md](docs/SETUP-SERVER.md)
   (`.env`, `docker compose up -d --build`, `sudo tailscale serve --bg 8080`).
2. **Browser:** open `https://your-server.<tailnet>.ts.net/` and paste the token.
3. **Chrome (optional):** load `chrome-extension/` unpacked at `chrome://extensions`, then enter
   the same URL and token; see [chrome-extension/README.md](chrome-extension/README.md).
4. **iPhone:** follow [docs/SETUP-XCODE.md](docs/SETUP-XCODE.md)
   (`xcodegen`, set your Team ID, run on device), then enter your
   `https://your-server.<tailnet>.ts.net` URL and token in Settings.

## Keys and secrets you need

| Name | Where it goes | How to get it |
|---|---|---|
| `READCAST_API_TOKEN` | `backend/.env`, the app's Settings, the web sign-in, and the Chrome extension's options | `openssl rand -hex 32` |
| `ANTHROPIC_API_KEY` | `backend/.env` | console.anthropic.com. Used for summaries and Discuss (optional: `READCAST_SUMMARIZER=none` and `READCAST_CHAT=none` turn them off) |
| Apple Team ID | `ios/Signing.xcconfig` | Xcode > Settings > Accounts |

The voice needs no key: the Kokoro model (about 340 MB) downloads on first start and is checked
against pinned SHA-256 hashes. On the iPhone, talking in Discuss asks for Microphone and Speech
Recognition permission; speech is recognized on the device when it supports that.

Secrets stay in gitignored files (`backend/.env`, `ios/Signing.xcconfig`). The token is
stored in the iOS Keychain.

## Development

```bash
cd backend
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt   # needs ffmpeg on PATH for the audio tests
python -m pytest -q                   # 75 tests; no network or API key needed
```

After changing the voice settings, re-render existing audio from `backend/` with
`docker compose exec readcast python -m readcast.revoice --all`
(see [docs/SETUP-SERVER.md](docs/SETUP-SERVER.md)).
