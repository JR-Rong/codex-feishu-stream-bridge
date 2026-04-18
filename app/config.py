from __future__ import annotations

import os
from dataclasses import dataclass


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


@dataclass(frozen=True)
class Settings:
    feishu_app_id: str
    feishu_app_secret: str
    feishu_domain: str
    feishu_stream_mode: str
    feishu_reply_in_thread: bool
    feishu_require_mention: bool
    openai_api_key: str
    openai_base_url: str
    codex_model: str
    update_interval_sec: float
    request_timeout_sec: float
    log_level: str


def load_settings() -> Settings:
    feishu_app_id = os.getenv("FEISHU_APP_ID", "").strip()
    feishu_app_secret = os.getenv("FEISHU_APP_SECRET", "").strip()
    openai_api_key = os.getenv("OPENAI_API_KEY", "").strip()

    if not feishu_app_id:
        raise RuntimeError("Missing FEISHU_APP_ID")
    if not feishu_app_secret:
        raise RuntimeError("Missing FEISHU_APP_SECRET")
    if not openai_api_key:
        raise RuntimeError("Missing OPENAI_API_KEY")

    stream_mode = os.getenv("FEISHU_STREAM_MODE", "cardkit").strip().lower()
    if stream_mode not in {"cardkit", "patch"}:
        raise RuntimeError("FEISHU_STREAM_MODE must be one of: cardkit, patch")

    return Settings(
        feishu_app_id=feishu_app_id,
        feishu_app_secret=feishu_app_secret,
        feishu_domain=os.getenv("FEISHU_DOMAIN", "feishu").strip(),
        feishu_stream_mode=stream_mode,
        feishu_reply_in_thread=_bool_env("FEISHU_REPLY_IN_THREAD", True),
        feishu_require_mention=_bool_env("FEISHU_REQUIRE_MENTION", False),
        openai_api_key=openai_api_key,
        openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        codex_model=os.getenv("CODEX_MODEL", "gpt-5.2-codex").strip(),
        update_interval_sec=_float_env("STREAM_UPDATE_INTERVAL_SEC", 0.4),
        request_timeout_sec=_float_env("REQUEST_TIMEOUT_SEC", 60.0),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
    )
