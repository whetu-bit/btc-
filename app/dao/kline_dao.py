"""K 线 DAO：SQL 只出现在这一层。

去重靠唯一键；冲突时的更新规则（见 _UPSERT_CLOSED 的 WHERE）：
- 原记录未收盘  -> 允许更新（WS 实时刷新同一根）
- 新记录已收盘  -> 允许更新（REST 收盘校正，以官方为准）
- 原记录已收盘且新记录未收盘 -> 不更新（防止未收盘数据覆盖已确认历史）
"""
from __future__ import annotations

import sqlite3
from typing import Iterable, Sequence

from app.dao.db import Database
from app.models.entities import Kline

_UPSERT_CLOSED = """
INSERT INTO kline (
    market, symbol, interval, open_time, close_time,
    open, high, low, close, volume, quote_volume, trade_count,
    taker_buy_base, taker_buy_quote, is_closed, source, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
ON CONFLICT(market, symbol, interval, open_time) DO UPDATE SET
    close_time   = excluded.close_time,
    open         = excluded.open,
    high         = excluded.high,
    low          = excluded.low,
    close        = excluded.close,
    volume       = excluded.volume,
    quote_volume = excluded.quote_volume,
    trade_count  = excluded.trade_count,
    taker_buy_base  = excluded.taker_buy_base,
    taker_buy_quote = excluded.taker_buy_quote,
    is_closed    = excluded.is_closed,
    source       = excluded.source,
    updated_at   = datetime('now')
WHERE kline.is_closed = 0 OR excluded.is_closed = 1
"""

_SELECT_RANGE = """
SELECT market, symbol, interval, open_time, close_time,
       open, high, low, close, volume, quote_volume, trade_count,
       taker_buy_base, taker_buy_quote, is_closed, source
FROM kline
WHERE market = ? AND symbol = ? AND interval = ?
  {extra}
ORDER BY open_time DESC
LIMIT ?
"""

_MAX_OPEN_TIME = """
SELECT MAX(open_time) AS m FROM kline
WHERE market = ? AND symbol = ? AND interval = ?
"""

_CLOSE_STALE = """
UPDATE kline SET is_closed = 1, updated_at = datetime('now')
WHERE market = ? AND symbol = ? AND interval = ?
  AND is_closed = 0 AND close_time < ?
"""


def _row_to_kline(row: sqlite3.Row) -> Kline:
    return Kline(
        market=row["market"],
        symbol=row["symbol"],
        interval=row["interval"],
        open_time=int(row["open_time"]),
        close_time=int(row["close_time"]),
        open=float(row["open"]),
        high=float(row["high"]),
        low=float(row["low"]),
        close=float(row["close"]),
        volume=float(row["volume"]),
        quote_volume=float(row["quote_volume"]),
        trade_count=int(row["trade_count"]),
        taker_buy_base=float(row["taker_buy_base"]),
        taker_buy_quote=float(row["taker_buy_quote"]),
        is_closed=bool(row["is_closed"]),
        source=row["source"],
    )


class KlineDao:
    def __init__(self, database: Database) -> None:
        self._db = database

    def upsert_many(self, klines: Iterable[Kline]) -> int:
        """批量写入/更新。返回处理的条数（不等于新增条数）。"""
        rows = [
            (
                k.market, k.symbol, k.interval, k.open_time, k.close_time,
                k.open, k.high, k.low, k.close, k.volume, k.quote_volume,
                k.trade_count, k.taker_buy_base, k.taker_buy_quote,
                int(k.is_closed), k.source,
            )
            for k in klines
        ]
        if not rows:
            return 0
        with self._db.connection() as conn:
            conn.execute("BEGIN")
            try:
                conn.executemany(_UPSERT_CLOSED, rows)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return len(rows)

    def latest_open_time(self, market: str, symbol: str, interval: str) -> int | None:
        with self._db.connection() as conn:
            row = conn.execute(_MAX_OPEN_TIME, (market, symbol, interval)).fetchone()
        if row is None or row["m"] is None:
            return None
        return int(row["m"])

    def query(
        self,
        market: str,
        symbol: str,
        interval: str,
        *,
        limit: int,
        end_time: int | None = None,
    ) -> list[Kline]:
        """取最近 limit 根，按 open_time 升序返回。"""
        extra = ""
        params: list = [market, symbol, interval]
        if end_time is not None:
            extra = "AND open_time <= ?"
            params.append(int(end_time))
        params.append(int(limit))
        sql = _SELECT_RANGE.format(extra=extra)
        with self._db.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        klines = [_row_to_kline(r) for r in rows]
        klines.reverse()
        return klines

    def close_stale(self, market: str, symbol: str, interval: str, now_ms: int) -> int:
        """把所有 close_time < now_ms 的未收盘 K 线标记为已收盘。返回受影响行数。"""
        with self._db.connection() as conn:
            cur = conn.execute(_CLOSE_STALE, (market, symbol, interval, int(now_ms)))
            return cur.rowcount or 0

    def count(self, market: str, symbol: str, interval: str) -> int:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM kline WHERE market=? AND symbol=? AND interval=?",
                (market, symbol, interval),
            ).fetchone()
        return int(row["c"]) if row else 0


class ChannelStateDao:
    """采集状态：来源、更新时间、缺失标记。"""

    _UPSERT = """
INSERT INTO market_channel_state (
    market, interval, connected, last_ws_at, last_rest_at,
    last_kline_open_time, last_error, missing, source, reconnects, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
ON CONFLICT(market, interval) DO UPDATE SET
    connected   = excluded.connected,
    last_ws_at  = COALESCE(excluded.last_ws_at, market_channel_state.last_ws_at),
    last_rest_at= COALESCE(excluded.last_rest_at, market_channel_state.last_rest_at),
    last_kline_open_time = COALESCE(excluded.last_kline_open_time,
                                    market_channel_state.last_kline_open_time),
    last_error  = excluded.last_error,
    missing     = excluded.missing,
    source      = excluded.source,
    reconnects  = excluded.reconnects,
    updated_at  = datetime('now')
"""

    def __init__(self, database: Database) -> None:
        self._db = database

    def upsert(
        self,
        market: str,
        interval: str,
        *,
        connected: bool,
        source: str,
        last_ws_at: str | None = None,
        last_rest_at: str | None = None,
        last_kline_open_time: int | None = None,
        last_error: str | None = None,
        missing: bool = False,
        reconnects: int = 0,
    ) -> None:
        with self._db.connection() as conn:
            conn.execute(
                self._UPSERT,
                (
                    market, interval, int(connected), last_ws_at, last_rest_at,
                    last_kline_open_time, last_error, int(missing), source, int(reconnects),
                ),
            )

    def all(self) -> list[dict]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM market_channel_state ORDER BY market, interval"
            ).fetchall()
        out: list[dict] = []
        for r in rows:
            out.append({
                "market": r["market"],
                "interval": r["interval"],
                "connected": bool(r["connected"]),
                "last_ws_at": r["last_ws_at"],
                "last_rest_at": r["last_rest_at"],
                "last_kline_open_time": r["last_kline_open_time"],
                "last_error": r["last_error"],
                "missing": bool(r["missing"]),
                "source": r["source"],
                "reconnects": int(r["reconnects"]),
            })
        return out

    def get(self, market: str, interval: str) -> dict | None:
        for row in self.all():
            if row["market"] == market and row["interval"] == interval:
                return row
        return None