from __future__ import annotations

import os
import shlex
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
    feishu_ack_reaction: str
    codex_model: str | None
    codex_bin: str
    codex_workdir: str
    codex_profile: str | None
    codex_home: str | None
    codex_exec_extra_args: list[str]
    codex_thread_store_file: str
    update_interval_sec: float
    request_timeout_sec: float
    log_level: str


def load_settings() -> Settings:
    feishu_app_id = os.getenv("FEISHU_APP_ID", "").strip()
    feishu_app_secret = os.getenv("FEISHU_APP_SECRET", "").strip()

    if not feishu_app_id:
        raise RuntimeError("Missing FEISHU_APP_ID")
    if not feishu_app_secret:
        raise RuntimeError("Missing FEISHU_APP_SECRET")
    stream_mode = os.getenv("FEISHU_STREAM_MODE", "patch").strip().lower()
    if stream_mode not in {"cardkit", "patch"}:
        raise RuntimeError("FEISHU_STREAM_MODE must be one of: cardkit, patch")

    codex_workdir = os.getenv("CODEX_WORKDIR", "").strip() or os.getcwd()
    codex_profile = os.getenv("CODEX_PROFILE", "").strip() or None
    codex_home = os.getenv("CODEX_HOME", "").strip() or None
    codex_exec_extra_args = shlex.split(os.getenv("CODEX_EXEC_EXTRA_ARGS", ""))
    codex_thread_store_file = (
        os.getenv("CODEX_THREAD_STORE_FILE", "").strip()
        or os.path.join(codex_workdir, ".codex-feishu-thread-store.json")
    )

    return Settings(
        feishu_app_id=feishu_app_id,
        feishu_app_secret=feishu_app_secret,
        feishu_domain=os.getenv("FEISHU_DOMAIN", "feishu").strip(),
        feishu_stream_mode=stream_mode,
        feishu_reply_in_thread=_bool_env("FEISHU_REPLY_IN_THREAD", True),
        feishu_require_mention=_bool_env("FEISHU_REQUIRE_MENTION", False),
        feishu_ack_reaction=os.getenv("FEISHU_ACK_REACTION", "OK").strip() or "OK",
        codex_model=(os.getenv("CODEX_MODEL", "").strip() or None),
        codex_bin=os.getenv("CODEX_BIN", "codex").strip(),
        codex_workdir=codex_workdir,
        codex_profile=codex_profile,
        codex_home=codex_home,
        codex_exec_extra_args=codex_exec_extra_args,
        codex_thread_store_file=codex_thread_store_file,
        update_interval_sec=_float_env("STREAM_UPDATE_INTERVAL_SEC", 0.1),
        request_timeout_sec=_float_env("REQUEST_TIMEOUT_SEC", 60.0),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
    )
