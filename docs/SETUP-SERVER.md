# Set up the backend server

The backend runs on any always-on machine that can run Docker: a Linux box at home, a Mac mini,
a NAS, or a small cloud VM. It needs:

- Docker with the compose plugin
- A few GB of free disk (audio is roughly 6–7 MB per article, so 1,000 articles ≈ 6–7 GB)
- An internet connection, so it can fetch pages and call the summary API
- A way for your phone to reach it over HTTPS. [Tailscale](https://tailscale.com) is the
  recommended route and is what this guide uses; see "Without Tailscale" below for the alternative.

The examples use `your-server` as the machine's name; substitute your own.

## 1. Get the code and configure it

```bash
git clone https://github.com/schwim23/readcast.git ~/readcast
cd ~/readcast/backend
cp .env.example .env
openssl rand -hex 32          # paste this as READCAST_API_TOKEN in .env
nano .env                     # add ANTHROPIC_API_KEY (or set READCAST_SUMMARIZER=none)
chmod 600 .env
```

## 2. Start it

```bash
READCAST_COMMIT=$(git describe --always --dirty) docker compose up -d --build
docker compose logs -f        # first start downloads the Kokoro voice model (~350 MB) once
curl http://127.0.0.1:8080/health
```

You should see `{"ok":true,...,"tts_engine":"kokoro","summarizer":"anthropic","chat":"anthropic"}`.

The container runs as UID 1000. If `docker compose logs` shows a permission error on `/data`, run
`sudo chown -R 1000:1000 ~/readcast/backend/data`.

## 3. Publish it to your tailnet over HTTPS

One-time, in the Tailscale admin console (DNS page): turn on **MagicDNS** and **HTTPS Certificates**.

Then on the server:

```bash
sudo tailscale serve --bg 8080
tailscale serve status        # shows https://your-server.<your-tailnet>.ts.net
```

`--bg` keeps it running across reboots. This only reaches devices on your tailnet; it is not
Funnel and nothing is opened to the internet.

### Without Tailscale

Any HTTPS reverse proxy with a valid certificate works (for example Caddy in front of port 8080),
because iOS requires HTTPS. In that case the API token is the only thing protecting the service,
so keep it long and secret. The compose file binds to `127.0.0.1`, so run the proxy on the same
machine or change that binding.

## 4. Open it in a browser

On any device on your tailnet, open `https://your-server.<your-tailnet>.ts.net/` and paste the
API token once to sign in. You get the same library, reader and player as the iPhone app: save
links, read summaries and full text, play either audio at 0.8–2×, and pick up where you left off.
The browser keeps a session cookie for 90 days (`READCAST_WEB_SESSION_DAYS`); Sign out clears it,
and changing `READCAST_API_TOKEN` signs out every browser.

Test the API from your Mac or another device on your tailnet:

```bash
curl https://your-server.<your-tailnet>.ts.net/health
curl -H "Authorization: Bearer <token>" https://your-server.<your-tailnet>.ts.net/api/articles
```

## 5. Try a save from the command line

```bash
TOKEN=<token>; BASE=https://your-server.<your-tailnet>.ts.net
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"url":"https://www.anthropic.com/news"}' $BASE/api/articles
curl -s -H "Authorization: Bearer $TOKEN" $BASE/api/articles | python3 -m json.tool | head -40
```

## Updating

```bash
cd ~/readcast && git pull && cd backend
READCAST_COMMIT=$(git describe --always --dirty) docker compose up -d --build
curl http://127.0.0.1:8080/health     # "commit" should match: git describe --always
```

`READCAST_COMMIT` records which commit the image was built from. If you leave it out, everything
still works and `/health` says `"commit":"unknown"`.

Database changes apply on start. The first start with search (v1.4) also indexes every article
already saved, in the background; it takes seconds even for a large library.

### Changing the voice

Set `READCAST_TTS_ENGINE` / `READCAST_KOKORO_VOICE` in `.env`, run `docker compose up -d`, then
re-record what you've already saved (from the stored text; nothing is fetched again):

```bash
docker compose exec readcast python -m readcast.revoice --all     # or: ... revoice ID ID
```

Upgrading from a version that used Piper: an `.env` copied from the old example says
`READCAST_TTS_ENGINE=piper`; change it to `kokoro` to get the natural voice.

### Daily MikeCast briefing

Readcast can save each morning's [MikeCast](https://mikecast.io) briefing as an article, so it
gets a summary, audio and Discuss like anything else you save. Turn it on in `.env` and restart:

```bash
echo READCAST_MIKECAST_ENABLED=true >> .env && docker compose up -d
```

From 7:30 AM New York time it saves that day's issue, trying again every 15 minutes until it's out
(the window closes at 11:30). Each day is saved once. To save an issue by hand, or a past one:

```bash
docker compose exec readcast python -m readcast.mikecast                     # today
docker compose exec readcast python -m readcast.mikecast --date 2026-12-08   # a given day
```

The running server picks it up within a few seconds.

## Settings worth knowing (`.env`)

| Variable | Default | Notes |
|---|---|---|
| `READCAST_API_TOKEN` | (required) | 16+ characters; the app needs the same value |
| `ANTHROPIC_API_KEY` | empty | Needed for summaries |
| `READCAST_SUMMARIZER` | `anthropic` | `none` skips summaries |
| `READCAST_SUMMARY_MODEL` | `claude-opus-5-5` | e.g. `claude-sonnet-5-5`, `claude-haiku-5-5` |
| `READCAST_TTS_ENGINE` | `kokoro` | `piper` = lighter but robotic; `edge` = Microsoft voices, sends text to Microsoft |
| `READCAST_KOKORO_VOICE` | `af_heart` | e.g. `am_michael`, `bf_emma`, `af_bella` |
| `READCAST_KOKORO_SPEED` | `1.0` | 0.5–2.0 (the apps also have a speed control) |
| `READCAST_CHAT` | `anthropic` | `none` turns off Discuss (chat about an article) |
| `READCAST_CHAT_MODEL` | `claude-opus-5-5` | Model for Discuss |
| `READCAST_CHAT_EFFORT` | `low` | `medium`/`high` think longer (slower, costs more) |
| `READCAST_CHAT_MAX_SEARCHES` | `5` | Web searches allowed per answer (0 = article only) |
| `READCAST_PIPER_VOICE` | `en_US-lessac-medium` | Used only with `piper` |
| `READCAST_PIPER_LENGTH_SCALE` | `1.0` | Below 1 speaks faster (the app also has a speed control) |
| `READCAST_EDGE_VOICE` | `en-US-AriaNeural` | Used only with `edge` |
| `READCAST_ALLOW_PRIVATE_URLS` | `false` | `true` lets it fetch pages on your LAN |
| `READCAST_WEB_SESSION_DAYS` | `90` | How long a browser stays signed in to the web client |
| `READCAST_WEB_COOKIE_SECURE` | `true` | Keep on; browsers still accept it on `http://localhost` |
| `READCAST_MIKECAST_ENABLED` | `false` | `true` saves each day's MikeCast briefing as an article |
| `READCAST_MIKECAST_TIME` | `07:30` | When to start looking for the day's issue |
| `READCAST_MIKECAST_TZ` | `America/New_York` | Time zone for that time |
| `READCAST_MIKECAST_RETRY_MINUTES` | `15` | How often to try again while the issue isn't out |
| `READCAST_MIKECAST_WINDOW_HOURS` | `4` | How long after the start time to keep trying |

## Running without Docker (development)

```bash
cd backend
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
sudo apt install ffmpeg                  # or: brew install ffmpeg
pytest                                   # 58 tests, no network or keys needed
export READCAST_API_TOKEN=$(openssl rand -hex 32) READCAST_DATA_DIR=./data
python -m readcast.voices ensure
uvicorn readcast.main:app --reload --port 8080
```

## Backups

Everything lives in `~/readcast/backend/data/`. Include it in your server's backups.
