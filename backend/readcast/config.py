"""Runtime settings, read from environment variables (prefix READCAST_).

ANTHROPIC_API_KEY keeps its standard name so the Anthropic SDK finds it on
its own; it is never read or logged here.
"""

from __future__ import annotations

from datetime import time
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="READCAST_", env_file=".env", extra="ignore")

    # Shared secret the iOS app sends as "Authorization: Bearer <token>".
    api_token: str = Field(min_length=16)

    # Git commit the server was built from, set by the Docker build and shown by /health.
    commit: str = "unknown"

    # Everything persistent lives under here (SQLite db, article folders, voices).
    data_dir: Path = Path("/data")

    # Text to speech. "kokoro" (default) and "piper" run fully on the server; Kokoro
    # sounds natural, Piper is lighter but robotic. "edge" uses Microsoft's free
    # neural voices and sends the text to Microsoft, so it is opt-in.
    tts_engine: Literal["kokoro", "piper", "edge"] = "kokoro"
    kokoro_voice: str = "af_heart"  # e.g. am_michael, bf_emma, af_bella; see docs
    kokoro_speed: float = Field(default=1.0, ge=0.5, le=2.0)
    piper_voice: str = "en_US-lessac-medium"
    piper_length_scale: float = 1.0  # < 1 is faster speech, > 1 slower
    edge_voice: str = "en-US-AriaNeural"
    audio_bitrate: str = "64k"  # AAC, mono; plenty for speech
    tts_chunk_chars: int = 2000

    # Summaries. "anthropic" needs ANTHROPIC_API_KEY; "none" skips summaries.
    summarizer: Literal["anthropic", "none"] = "anthropic"
    summary_model: str = "claude-opus-5-5"
    summary_effort: Literal["low", "medium", "high"] = "low"

    # Discuss: chat about an article with Claude (needs ANTHROPIC_API_KEY), with web
    # search for what the article doesn't cover. "none" turns it off.
    chat: Literal["anthropic", "none"] = "anthropic"
    chat_model: str = "claude-opus-5-5"
    chat_effort: Literal["low", "medium", "high"] = "low"
    chat_max_searches: int = Field(default=5, ge=0, le=20)  # web searches per answer

    # Crawling.
    allow_private_urls: bool = False  # True lets the server fetch LAN addresses
    fetch_timeout_seconds: float = 20.0
    max_download_bytes: int = 8 * 1024 * 1024
    max_article_chars: int = 400_000
    user_agent: str = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
    )

    # Web client: how long a browser stays signed in, and whether the cookie is HTTPS-only.
    # Keep secure on; browsers still accept it on http://localhost for development.
    web_session_days: int = Field(default=90, ge=1, le=400)
    web_cookie_secure: bool = True

    # MikeCast: save each day's MikeCast briefing (mikecast.io) as an article, from
    # mikecast_time in mikecast_tz, retrying until it is published or the window closes.
    mikecast_enabled: bool = False
    mikecast_time: time = time(7, 30)
    mikecast_tz: str = "America/New_York"
    mikecast_window_hours: float = Field(default=4.0, gt=0, le=20)
    mikecast_retry_minutes: float = Field(default=15.0, ge=1)
    mikecast_base_url: str = "https://mikecast.io"

    # Background worker.
    worker_enabled: bool = True
    worker_poll_seconds: float = 5.0

    @field_validator("api_token")
    @classmethod
    def _no_placeholder(cls, v: str) -> str:
        if v.startswith("change-me"):
            raise ValueError("Set READCAST_API_TOKEN to a real random value (openssl rand -hex 32)")
        return v

    @property
    def db_path(self) -> Path:
        return self.data_dir / "readcast.db"

    @property
    def articles_dir(self) -> Path:
        return self.data_dir / "articles"

    @property
    def voices_dir(self) -> Path:
        return self.data_dir / "voices"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
