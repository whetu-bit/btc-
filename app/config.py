"""统一配置加载：.env + 默认值。"""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env() -> None:
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)


_load_env()


def _get_bool(key: str, default: bool) -> bool:
    raw = os.getenv(key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _get_int(key: str, default: int) -> int:
    raw = os.getenv(key)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    app_name: str
    host: str
    port: int
    reload: bool
    timezone: str
    log_level: str
    log_retention_days: int
    data_dir: Path
    log_dir: Path
    db_path: Path
    pid_file: Path
    stop_token_file: Path
    stop_token: str
    binance_api_key: str
    deriv_poll_stats_sec: int
    deriv_poll_funding_sec: int
    deriv_period: str

    @property
    def db_url(self) -> str:
        return f"sqlite:///{self.db_path}"


def load_settings() -> Settings:
    data_dir = BASE_DIR / "data"
    log_dir = Path(os.getenv("LOG_DIR", str(BASE_DIR / "logs")))
    data_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    db_path = Path(os.getenv("DB_PATH", str(data_dir / "btc_research.db")))
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path
    return Settings(
        app_name=os.getenv("APP_NAME", "BTC Research"),
        host=os.getenv("HOST", "127.0.0.1"),
        port=_get_int("PORT", 8000),
        reload=_get_bool("RELOAD", False),
        timezone=os.getenv("TZ", "Asia/Shanghai"),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        log_retention_days=_get_int("LOG_RETENTION_DAYS", 14),
        data_dir=data_dir,
        log_dir=log_dir,
        db_path=db_path,
        pid_file=data_dir / "app.pid",
        stop_token_file=data_dir / "stop.token",
        stop_token=os.getenv("STOP_TOKEN") or secrets.token_hex(16),
        binance_api_key=os.getenv("BINANCE_API_KEY", "").strip(),
        deriv_poll_stats_sec=max(30, _get_int("DERIV_POLL_STATS_SEC", 300)),
        deriv_poll_funding_sec=max(15, _get_int("DERIV_POLL_FUNDING_SEC", 60)),
        deriv_period=(os.getenv("DERIV_PERIOD", "5m").strip() or "5m"),
    )


settings = load_settings()