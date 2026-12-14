"""衍生品 DAO（Phase 2A）：OI / Funding Rate / 多空比。

SQL 只出现在这一层。三种多空比按 metric_type 严格分开，互不覆盖；
去重靠唯一键 (metric_type, market, symbol, ts)。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Iterable

from app.dao.db import Database
from app.models.entities import DerivativeSnapshot, DerivativeStatus

_UPSERT_SNAPSHOT = """
INSERT INTO derivative_snapshot (
    metric_type, market, symbol, ts, value, extra_json,
    source, missing, completeness, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
ON CONFLICT(metric_type, market, symbol, ts) DO UPDATE SET
    value        = excluded.value,
    extra_json   = excluded.extra_json,
    source       = excluded.source,
    missing      = excluded.missing,
    completeness = excluded.completeness,
    updated_at   = datetime('now')
"""

_UPSERT_STATUS = """
INSERT INTO derivative_status (
    metric_type, market, status_kind, connected,
    last_success_at, last_error, missing, source, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
ON CONFLICT(metric_type, market) DO UPDATE SET
    status_kind     = excluded.status_kind,
    connected       = excluded.connected,
    last_success_at = COALESCE(excluded.last_success_at, derivative_status.last_success_at),
    last_error      = excluded.last_error,
    missing         = excluded.missing,
    source          = excluded.source,
    updated_at      = datetime('now')
"""

_SELECT_LATEST = """
SELECT metric_type, market, symbol, ts, value, extra_json,
       source, missing, completeness
FROM derivative_snapshot
WHERE metric_type = ? AND market = ? AND symbol = ?
ORDER BY ts DESC
LIMIT ?
"""

_SELECT_LATEST_ALL = """
SELECT s.metric_type, s.market, s.symbol, s.ts, s.value, s.extra_json,
       s.source, s.missing, s.completeness
FROM derivative_snapshot s
JOIN (
    SELECT metric_type, MAX(ts) AS max_ts
    FROM derivative_snapshot
    WHERE market = ? AND symbol = ?
    GROUP BY metric_type
) m ON s.metric_type = m.metric_type AND s.ts = m.max_ts
WHERE s.market = ? AND s.symbol = ?
"""


def _row_to_snapshot(row: sqlite3.Row) -> DerivativeSnapshot:
    extra = {}
    raw = row["extra_json"]
    if raw:
        try:
            extra = json.loads(raw)
        except (TypeError, ValueError):
            extra = {}
    return DerivativeSnapshot(
        metric_type=row["metric_type"],
        market=row["market"],
        symbol=row["symbol"],
        ts=int(row["ts"]),
        value=float(row["value"]),
        extra=extra,
        source=row["source"],
        missing=bool(row["missing"]),
        completeness=row["completeness"],
    )


class DerivativeDao:
    def __init__(self, database: Database) -> None:
        self._db = database

    def upsert_many(self, snapshots: Iterable[DerivativeSnapshot]) -> int:
        rows = []
        for s in snapshots:
            extra_json = json.dumps(s.extra, ensure_ascii=False) if s.extra else None
            rows.append((
                s.metric_type, s.market, s.symbol, int(s.ts), float(s.value),
                extra_json, s.source, int(s.missing), s.completeness,
            ))
        if not rows:
            return 0
        with self._db.connection() as conn:
            conn.execute("BEGIN")
            try:
                conn.executemany(_UPSERT_SNAPSHOT, rows)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return len(rows)

    def latest(self, metric_type: str, *, market: str, symbol: str, limit: int = 1) -> list[DerivativeSnapshot]:
        with self._db.connection() as conn:
            rows = conn.execute(
                _SELECT_LATEST, (metric_type, market, symbol, int(limit))
            ).fetchall()
        return [_row_to_snapshot(r) for r in rows]

    def latest_all(self, *, market: str, symbol: str) -> dict[str, DerivativeSnapshot]:
        with self._db.connection() as conn:
            rows = conn.execute(
                _SELECT_LATEST_ALL, (market, symbol, market, symbol)
            ).fetchall()
        out: dict[str, DerivativeSnapshot] = {}
        for r in rows:
            snap = _row_to_snapshot(r)
            out[snap.metric_type] = snap
        return out

    def count(self, metric_type: str, *, market: str, symbol: str) -> int:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM derivative_snapshot "
                "WHERE metric_type=? AND market=? AND symbol=?",
                (metric_type, market, symbol),
            ).fetchone()
        return int(row["c"]) if row else 0

    # ---------------------------------------------------------- status

    def upsert_status(self, status: DerivativeStatus) -> None:
        with self._db.connection() as conn:
            conn.execute(_UPSERT_STATUS, (
                status.metric_type, status.market, status.status_kind,
                int(status.connected), status.last_success_at, status.last_error,
                int(status.missing), status.source,
            ))

    def status_all(self, market: str = "futures") -> list[DerivativeStatus]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT metric_type, market, status_kind, connected, "
                "last_success_at, last_error, missing, source "
                "FROM derivative_status WHERE market=? ORDER BY metric_type",
                (market,),
            ).fetchall()
        out: list[DerivativeStatus] = []
        for r in rows:
            out.append(DerivativeStatus(
                metric_type=r["metric_type"],
                market=r["market"],
                status_kind=r["status_kind"],
                connected=bool(r["connected"]),
                last_success_at=r["last_success_at"],
                last_error=r["last_error"],
                missing=bool(r["missing"]),
                source=r["source"],
            ))
        return out
