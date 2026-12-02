<p align="center">
  <img src="assets/logo/readcast-logo.svg" width="160" alt="Readcast logo">
</p>

<h1 align="center">Readcast</h1>

A personal read-it-later app that turns saved articles into audio.

Share a link from Safari (or any app) to the Readcast iPhone app. A small self-hosted
service crawls the page, keeps the clean text, writes a short summary with Claude, and
renders both the summary and the full article to speech. The app lets you read the text, stream the audio, or download it for
offline listening.

```
iPhone share sheet ──► Readcast app ──(HTTPS + token, via Tailscale)──► your server
                                                                   ├─ fetch + extract (trafilatura)
                                                                   ├─ summarize (Claude)
                                                                   ├─ speak (Piper TTS → .m4a)
                                                                   └─ store + serve (SQLite + files)
```

## What's in v1

- Share extension: share a URL (or text containing one) straight to Readcast; links
  queue in an outbox if the server is unreachable and send next time the app opens.
- Library with Unread / All / Offline filters, swipe to mark read, retry or delete.
- Article view with Summary and full Article tabs.
- Player with summary or full audio, 0.8x to 2x speed, lock screen controls, and
  resume from where you left off (progress syncs to the server).
- Offline downloads of audio and text, with storage management in Settings.

Text and email intake are planned for v2, and talking with Claude about what you saved (text in
the app or a browser, and live voice) is on the backlog; see [docs/PLAN.md](docs/PLAN.md).

## Where the backend runs

Any always-on machine that can run Docker: a Linux box, a Mac mini, a NAS or a small cloud VM.
It needs a few GB of disk (about 6–7 MB of audio per article) and an internet connection.
Your phone reaches it over HTTPS; [Tailscale](https://tailscale.com) is the recommended way,
so nothing is exposed to the internet.

## Repo layout

| Path | What it is |
|---|---|
| `backend/` | Python FastAPI service, worker pipeline, Dockerfile, compose file, tests |
| `ios/` | SwiftUI app and share extension (XcodeGen `project.yml`) |
| `docs/PLAN.md` | Architecture, data flow, API, storage, model choices, v2 roadmap, backlog |
| `docs/SETUP-SERVER.md` | Running the backend on your own machine, reached via Tailscale |
| `assets/logo/` | Logo, app icon and favicon sources (SVG); `scripts/render_logo.py` renders the PNGs |
| `docs/SETUP-XCODE.md` | Building and installing the app on your iPhone |

## Quickstart

The typical split: the backend runs on an always-on machine (a home Linux box, say), and you
build the iOS app in Xcode on your Mac. The two only meet through your phone, over Tailscale.

1. **Server:** follow [docs/SETUP-SERVER.md](docs/SETUP-SERVER.md)
   (`.env`, `docker compose up -d --build`, `tailscale serve --bg 8080`).
2. **iPhone:** follow [docs/SETUP-XCODE.md](docs/SETUP-XCODE.md)
   (`xcodegen`, set your Team ID, run on device), then enter your
   `https://your-server.<tailnet>.ts.net` URL and token in Settings.

## Keys and secrets you need

| Name | Where it goes | How to get it |
|---|---|---|
| `READCAST_API_TOKEN` | `backend/.env` and the app's Settings | `openssl rand -hex 32` |
| `ANTHROPIC_API_KEY` | `backend/.env` | console.anthropic.com (optional; set `READCAST_SUMMARIZER=none` to skip summaries) |
| Apple Team ID | `ios/Signing.xcconfig` | Xcode > Settings > Accounts |

Secrets stay in gitignored files (`backend/.env`, `ios/Signing.xcconfig`). The token is
stored in the iOS Keychain.

## Development

```bash
cd backend
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt   # needs ffmpeg on PATH for the audio tests
python -m pytest -q
```
