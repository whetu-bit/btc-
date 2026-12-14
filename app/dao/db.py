"""SQLite 连接管理与初始化（标准库 sqlite3，WAL 模式）。"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.utils.logger import get_logger

logger = get_logger(__name__)

_SCHEMA_VERSION = 3

# 阶段 0 仅建立运行元信息表；业务表在后续阶段按 ARCHITECTURE 第四节添加。
_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_event (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    level      TEXT NOT NULL,
    event      TEXT NOT NULL,
    detail     TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_app_event_created_at ON app_event(created_at);

-- v2: 行情 K 线。唯一键 (market, symbol, interval, open_time) 保证去重。
CREATE TABLE IF NOT EXISTS kline (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    market        TEXT    NOT NULL,
    symbol        TEXT    NOT NULL,
    interval      TEXT    NOT NULL,
    open_time     INTEGER NOT NULL,
    close_time    INTEGER NOT NULL,
    open          REAL    NOT NULL,
    high          REAL    NOT NULL,
    low           REAL    NOT NULL,
    close         REAL    NOT NULL,
    volume        REAL    NOT NULL,
    quote_volume  REAL    NOT NULL,
    trade_count   INTEGER NOT NULL,
    taker_buy_base  REAL  NOT NULL,
    taker_buy_quote REAL  NOT NULL,
    is_closed     INTEGER NOT NULL DEFAULT 0,
    source        TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (market, symbol, interval, open_time)
);

CREATE INDEX IF NOT EXISTS idx_kline_lookup
    ON kline(market, symbol, interval, open_time DESC);

-- v2: 每个 (market, interval) 的采集状态，前端据此显示来源/更新时间/缺失。
CREATE TABLE IF NOT EXISTS market_channel_state (
    market            TEXT    NOT NULL,
    interval          TEXT    NOT NULL,
    connected         INTEGER NOT NULL DEFAULT 0,
    last_ws_at        TEXT,
    last_rest_at      TEXT,
    last_kline_open_time INTEGER,
    last_error        TEXT,
    missing           INTEGER NOT NULL DEFAULT 0,
    source            TEXT    NOT NULL DEFAULT '',
    reconnects        INTEGER NOT NULL DEFAULT 0,
    updated_at        TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (market, interval)
);

-- v3: 衍生品快照（OI / Funding Rate / 多空比），按 metric_type 严格区分。
--   metric_type: open_interest | funding_rate
--              | global_long_short_account_ratio
--              | top_long_short_account_ratio
--              | top_long_short_position_ratio
--   ts 语义：OI / 多空比 = 周期结束时间；funding_rate = next_funding_time
CREATE TABLE IF NOT EXISTS derivative_snapshot (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    metric_type   TEXT    NOT NULL,
    market        TEXT    NOT NULL,
    symbol        TEXT    NOT NULL,
    ts            INTEGER NOT NULL,
    value         REAL    NOT NULL,
    extra_json    TEXT,
    source        TEXT    NOT NULL,
    missing       INTEGER NOT NULL DEFAULT 0,
    completeness  TEXT    NOT NULL DEFAULT 'full',
    updated_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (metric_type, market, symbol, ts)
);

CREATE INDEX IF NOT EXISTS idx_deriv_snapshot_lookup
    ON derivative_snapshot(metric_type, market, symbol, ts DESC);

-- v3: 衍生品采集状态。区分 ok / empty_cycle / request_error / no_api_key。
CREATE TABLE IF NOT EXISTS derivative_status (
    metric_type       TEXT    NOT NULL,
    market            TEXT    NOT NULL,
    status_kind       TEXT    NOT NULL DEFAULT 'ok',
    connected         INTEGER NOT NULL DEFAULT 0,
    last_success_at   TEXT,
    last_error        TEXT,
    missing           INTEGER NOT NULL DEFAULT 0,
    source            TEXT    NOT NULL DEFAULT '',
    updated_at        TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (metric_type, market)
);
"""


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=10000;")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def init(self) -> None:
        if self._initialized:
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            conn.executescript(_SCHEMA_SQL)
            row = conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()
            if row is None:
                conn.execute("INSERT INTO schema_meta(key, value) VALUES('version', ?)", (str(_SCHEMA_VERSION),))
            elif int(row["value"]) < _SCHEMA_VERSION:
                conn.execute("UPDATE schema_meta SET value=? WHERE key='version'", (str(_SCHEMA_VERSION),))
            logger.info("SQLite 初始化完成: %s (schema v%s)", self.db_path, _SCHEMA_VERSION)
        self._initialized = True

    def health(self) -> dict:
        try:
            with self.connection() as conn:
                conn.execute("SELECT 1").fetchone()
                version = conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()
            return {
                "ok": True,
                "path": str(self.db_path),
                "schema_version": version["value"] if version else None,
            }
        except Exception as exc:  # noqa: BLE001
            logger.exception("数据库健康检查失败")
            return {"ok": False, "path": str(self.db_path), "error": str(exc)}

    def checkpoint(self) -> None:
        with self.connection() as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")