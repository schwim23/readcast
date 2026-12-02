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
docker compose up -d --build
docker compose logs -f        # first start downloads the Piper voice (~60 MB) once
curl http://127.0.0.1:8080/health
```

You should see `{"ok":true,...,"tts_engine":"piper","summarizer":"anthropic"}`.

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

Test from your Mac or another device on your tailnet:

```bash
curl https://your-server.<your-tailnet>.ts.net/health
curl -H "Authorization: Bearer <token>" https://your-server.<your-tailnet>.ts.net/api/articles
```

## 4. Try a save from the command line

```bash
TOKEN=<token>; BASE=https://your-server.<your-tailnet>.ts.net
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"url":"https://www.anthropic.com/news"}' $BASE/api/articles
curl -s -H "Authorization: Bearer $TOKEN" $BASE/api/articles | python3 -m json.tool | head -40
```

## Updating

```bash
cd ~/readcast && git pull && cd backend && docker compose up -d --build
```

## Settings worth knowing (`.env`)

| Variable | Default | Notes |
|---|---|---|
| `READCAST_API_TOKEN` | (required) | 16+ characters; the app needs the same value |
| `ANTHROPIC_API_KEY` | empty | Needed for summaries |
| `READCAST_SUMMARIZER` | `anthropic` | `none` skips summaries |
| `READCAST_SUMMARY_MODEL` | `claude-opus-5-5` | e.g. `claude-sonnet-5-5`, `claude-haiku-5-5` |
| `READCAST_TTS_ENGINE` | `piper` | `edge` = Microsoft voices, sends text to Microsoft |
| `READCAST_PIPER_VOICE` | `en_US-lessac-medium` | Any Piper voice name; downloaded on next start |
| `READCAST_PIPER_LENGTH_SCALE` | `1.0` | Below 1 speaks faster (the app also has a speed control) |
| `READCAST_EDGE_VOICE` | `en-US-AriaNeural` | Used only with `edge` |
| `READCAST_ALLOW_PRIVATE_URLS` | `false` | `true` lets it fetch pages on your LAN |

## Running without Docker (development)

```bash
cd backend
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
sudo apt install ffmpeg                  # or: brew install ffmpeg
pytest                                   # 33 tests, no network or keys needed
export READCAST_API_TOKEN=$(openssl rand -hex 32) READCAST_DATA_DIR=./data
python -m readcast.voices ensure
uvicorn readcast.main:app --reload --port 8080
```

## Backups

Everything lives in `~/readcast/backend/data/`. Include it in your server's backups.
