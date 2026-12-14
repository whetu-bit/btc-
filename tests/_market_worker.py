"""行情阶段测试的独立子进程执行器。

设计（与 _health_worker.py 同构）：
- 子进程内隔离 DB_PATH / LOG_DIR 到临时目录，不写真实 data/、logs/。
- 用 FastAPI TestClient，不启动真实服务器、不占端口、不打开浏览器。
- 不访问网络：Provider 全部用假实现（FakeProvider），WS 解析用纯函数测试。
- 结束时恢复 handler、删除临时目录。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _isolate_env(tmp_root: Path) -> None:
    os.environ["DB_PATH"] = str(tmp_root / "test.db")
    os.environ["LOG_DIR"] = str(tmp_root / "logs")
    os.environ["MARKET_DISABLE_LIVE"] = "1"


def _snapshot_root_handlers() -> list:
    return list(logging.getLogger().handlers)


def _restore_root_handlers(original: list) -> None:
    root = logging.getLogger()
    for h in [x for x in list(root.handlers) if x not in original]:
        try:
            h.flush(); h.close()
        except Exception:
            pass
        root.removeHandler(h)
    for h in original:
        if h not in root.handlers:
            root.addHandler(h)


def _run_case(name: str, fn, cases: list) -> None:
    try:
        fn()
        cases.append({"name": name, "ok": True})
    except Exception as exc:
        cases.append({"name": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"})


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    tmp = tempfile.TemporaryDirectory(prefix="btc_mkt_test_")
    tmp_root = Path(tmp.name)
    orig_handlers = _snapshot_root_handlers()
    result: dict = {"ok": False, "cases": [], "errors": []}

    try:
        _isolate_env(tmp_root)
        if str(BASE_DIR) not in sys.path:
            sys.path.insert(0, str(BASE_DIR))

        from app.config import settings  # noqa: E402
        from app.dao.db import Database  # noqa: E402
        from app.dao.kline_dao import ChannelStateDao, KlineDao  # noqa: E402
        from app.models.entities import INTERVAL_MS, Kline  # noqa: E402
        from app.providers.market.base import MarketProvider, MarketProviderError  # noqa: E402
        from app.services.market_service import (  # noqa: E402
            MarketChannel, MarketService, _parse_ws_kline,
        )

        db_path = Path(settings.db_path)
        assert str(tmp_root) in str(db_path), f"DB 未隔离: {db_path}"

        database = Database(db_path)
        database.init()
        kline_dao = KlineDao(database)
        state_dao = ChannelStateDao(database)
        cases: list = []

        def mk(open_time: int, close: float = 100.0, is_closed: bool = True,
               interval: str = "15m", market: str = "spot") -> Kline:
            return Kline(
                market=market, symbol="BTCUSDT", interval=interval,
                open_time=open_time,
                close_time=open_time + INTERVAL_MS[interval] - 1,
                open=100.0, high=close + 1, low=close - 1, close=close,
                volume=10.0, quote_volume=1000.0, trade_count=5,
                taker_buy_base=4.0, taker_buy_quote=400.0,
                is_closed=is_closed, source="test",
            )

        # ---------- 1. 去重 ----------
        def case_dedup():
            t = 1_700_000_000_000
            n1 = kline_dao.upsert_many([mk(t), mk(t + INTERVAL_MS["15m"])])
            assert n1 == 2
            # 同一 open_time 再次 upsert：条数不变（唯一键生效）
            kline_dao.upsert_many([mk(t, close=105.0)])
            assert kline_dao.count("spot", "BTCUSDT", "15m") == 2
            rows = kline_dao.query("spot", "BTCUSDT", "15m", limit=10)
            assert rows[0].close == 105.0, rows[0].close

        # ---------- 2. 未收盘 -> 收盘 ----------
        def case_close_stale():
            t = 1_700_000_000_000 + 10 * INTERVAL_MS["15m"]
            kline_dao.upsert_many([mk(t, is_closed=False)])
            rows = kline_dao.query("spot", "BTCUSDT", "15m", limit=1)
            assert rows[-1].is_closed is False
            # now_ms 超过 close_time 后应标为已收盘
            affected = kline_dao.close_stale(
                "spot", "BTCUSDT", "15m", t + INTERVAL_MS["15m"] + 1
            )
            assert affected >= 1
            rows = kline_dao.query("spot", "BTCUSDT", "15m", limit=1)
            assert rows[-1].is_closed is True

        # ---------- 3. latest_open_time ----------
        def case_latest_open_time():
            latest = kline_dao.latest_open_time("spot", "BTCUSDT", "15m")
            assert latest is not None and latest > 0
            assert kline_dao.latest_open_time("futures", "BTCUSDT", "15m") is None

        # ---------- 4. WS 解析：合法 / 非法 ----------
        def case_ws_parse_valid():
            payload = {"e": "kline", "k": {
                "s": "BTCUSDT", "t": 1000, "T": 1999, "o": "1.0", "h": "2.0",
                "l": "0.5", "c": "1.5", "v": "10", "q": "15", "n": 3,
                "V": "6", "Q": "9", "x": False,
            }}
            k = _parse_ws_kline("spot", "15m", "test", payload)
            assert k is not None
            assert k.open_time == 1000 and k.close == 1.5
            assert k.is_closed is False
            assert k.market == "spot" and k.interval == "15m"

        def case_ws_parse_invalid():
            for bad in ({}, {"k": {}}, {"k": {"s": "X"}}, {"k": {"t": "not-int"}}):
                assert _parse_ws_kline("spot", "15m", "test", bad) is None

        # ---------- 5. ChannelState ----------

        # ---------- 4b. REST is_closed 语义（回归：曾把未收盘错标为已收盘）----------
        def case_rest_is_closed_semantics():
            from app.providers.market.binance_spot import BinanceSpotProvider
            prov = BinanceSpotProvider()
            now = int(time.time() * 1000)
            interval_ms = INTERVAL_MS["15m"]
            # 构造三行：[已收盘, 已收盘, 未收盘]
            closed_end = now - 2 * interval_ms
            open_end = now - 60 * 1000  # 一分钟前开始，肯定未收盘
            row_closed = [0, "1", "2", "0.5", "1.5", "10", str(closed_end), "15", 3, "6", "9", "0"]
            row_open = [0, "1", "2", "0.5", "1.5", "10", str(open_end + 900000), "15", 3, "6", "9", "0"]
            k1 = prov._parse("15m", row_closed)
            assert k1.is_closed is True, "close_time 已过应标记已收盘"
            k2 = prov._parse("15m", row_open)
            assert k2.is_closed is False, "close_time 未到应标记未收盘"
            asyncio.run(prov.aclose())

        # ---------- 4c. REST 未收盘行后续可被 WS 覆盖 ----------
        def case_open_kline_can_be_updated():
            t = 1_700_000_100_000
            kline_dao.upsert_many([mk(t, close=100.0, is_closed=False)])
            kline_dao.upsert_many([mk(t, close=101.0, is_closed=False)])
            rows = kline_dao.query("spot", "BTCUSDT", "15m", limit=500)
            hit = [r for r in rows if r.open_time == t]
            assert len(hit) == 1, "未收盘行应被覆盖而非新增"
            assert hit[0].close == 101.0, hit[0].close
        def case_channel_state():
            state_dao.upsert("spot", "15m", connected=True, source="test",
                             last_ws_at="2026-01-01T00:00:00+00:00",
                             last_kline_open_time=123)
            row = state_dao.get("spot", "15m")
            assert row is not None and row["connected"] is True
            assert row["last_kline_open_time"] == 123
            state_dao.upsert("spot", "15m", connected=False, source="test",
                             missing=True, last_error="boom")
            row = state_dao.get("spot", "15m")
            assert row["connected"] is False and row["missing"] is True
            assert row["last_error"] == "boom"
            # last_kline_open_time 应被 COALESCE 保留
            assert row["last_kline_open_time"] == 123

        # ---------- 6. 缺口补齐（FakeProvider） ----------
        class FakeProvider(MarketProvider):
            name = "fake"
            market = "futures"

            def __init__(self, base: int):
                self.base = base
                self.calls: list = []

            @property
            def ws_url(self) -> str:
                return "ws://localhost/fake"

            def ws_stream(self, interval: str, symbol: str = "BTCUSDT") -> str:
                return "x"

            async def fetch_klines(self, interval, *, limit=300,
                                   start_time=None, end_time=None):
                self.calls.append({"limit": limit, "start": start_time})
                now = start_time or self.base
                return [mk(now + i * INTERVAL_MS[interval], interval=interval,
                           market="futures")
                        for i in range(min(limit, 5))]

            async def aclose(self):
                pass

        def case_gap_fill():
            prov = FakeProvider(1_700_000_000_000)
            ch = MarketChannel(provider=prov, kline_dao=kline_dao,
                               state_dao=state_dao, interval="15m")
            # 无数据时应走 initial_sync
            asyncio.run(ch._gap_fill())
            assert prov.calls, "FakeProvider 未被调用"
            cnt = kline_dao.count("futures", "BTCUSDT", "15m")
            assert cnt > 0, f"initial_sync 后应写入数据, got {cnt}"
            # 再调用一次：从 latest+interval 开始
            prov.calls.clear()
            asyncio.run(ch._gap_fill())
            if prov.calls:
                assert prov.calls[0]["start"] is not None

        # ---------- 7. WS 前端订阅广播 ----------
        def case_ws_fanout():
            svc = MarketService(database)

            async def exercise():
                queue = svc.subscribe_klines("spot", "15m")
                sample = mk(1_700_100_000_000, close=123.5, is_closed=False)
                svc.publish_kline(sample)
                event = await asyncio.wait_for(queue.get(), timeout=1)
                assert event["type"] == "kline"
                assert event["market"] == "spot" and event["interval"] == "15m"
                assert event["kline"]["close"] == 123.5
                svc.unsubscribe_klines("spot", "15m", queue)
                assert ("spot", "15m") not in svc._subscribers

            asyncio.run(exercise())

        # ---------- 8. API 契约 ----------
        def case_api():
            from fastapi.testclient import TestClient
            from app.main import app
            with TestClient(app) as c:
                r = c.get("/api/market/symbols")
                assert r.status_code == 200, r.text
                body = r.json()
                assert body["symbol"] == "BTCUSDT"
                assert set(body["markets"]) == {"spot", "futures"}
                assert set(body["intervals"]) == {"15m", "1h", "4h", "1d"}

                r = c.get("/api/market/klines", params={"market": "spot", "interval": "15m", "limit": 10})
                assert r.status_code == 200, r.text
                d = r.json()
                assert d["market"] == "spot" and d["interval"] == "15m"
                assert isinstance(d["klines"], list)
                assert "missing" in d and "source" in d

                r = c.get("/api/market/klines", params={"market": "bad", "interval": "15m"})
                assert r.status_code == 400

                r = c.get("/api/market/klines", params={"market": "spot", "interval": "2h"})
                assert r.status_code == 400

                r = c.get("/api/market/klines", params={"market": "spot", "interval": "1h", "limit": 0})
                assert r.status_code == 422  # FastAPI Query(ge=1) 校验

                r = c.get("/api/market/status")
                assert r.status_code == 200
                assert "channels" in r.json()

                with c.websocket_connect("/api/ws/market?market=spot&interval=15m") as ws:
                    event = ws.receive_json()
                    assert event["type"] == "connected"
                    assert event["market"] == "spot"
                    assert event["interval"] == "15m"

                    # Publish from the TestClient's event-loop thread so the same
                    # asyncio.Queue used by the endpoint receives the event safely.
                    from app.main import market_service
                    sample = Kline(
                        market="spot",
                        symbol="BTCUSDT",
                        interval="15m",
                        open_time=1_700_100_000_000,
                        close_time=1_700_100_899_999,
                        open=100.0,
                        high=124.0,
                        low=99.0,
                        close=123.5,
                        volume=10.0,
                        quote_volume=1235.0,
                        trade_count=5,
                        taker_buy_base=4.0,
                        taker_buy_quote=494.0,
                        is_closed=False,
                        source="test",
                    )
                    c.portal.call(market_service.publish_kline, sample)
                    pushed = ws.receive_json()
                    assert pushed["type"] == "kline"
                    assert pushed["market"] == "spot"
                    assert pushed["interval"] == "15m"
                    assert pushed["kline"]["close"] == 123.5
                    assert pushed["kline"]["is_closed"] is False

        # ---------- 7b. 后台增量同步不得因未预期异常静默退出（S2 回归） ----------
        def case_periodic_sync_survives_unexpected_error():
            import app.services.market_service as ms

            async def exercise():
                prov = FakeProvider(1_700_000_000_000)
                ch = MarketChannel(provider=prov, kline_dao=kline_dao,
                                   state_dao=state_dao, interval="15m")
                calls = {"n": 0}

                async def boom_gap_fill():
                    calls["n"] += 1
                    raise RuntimeError("boom-not-provider-error")

                ch._gap_fill = boom_gap_fill  # 注入非 MarketProviderError

                orig = ms.SYNC_INTERVAL_SEC.get("15m")
                ms.SYNC_INTERVAL_SEC["15m"] = 0.01  # 快速多轮，避免 300s 等待
                try:
                    task = asyncio.create_task(ch._periodic_sync())
                    for _ in range(300):
                        if calls["n"] >= 2:
                            break
                        await asyncio.sleep(0.01)
                    ch._stop.set()
                    try:
                        await asyncio.wait_for(task, timeout=5)
                    except asyncio.TimeoutError:
                        task.cancel()
                        raise AssertionError("_periodic_sync 未能在 stop 后退出")
                    assert not task.cancelled(), "后台同步任务被取消而非正常退出"
                    assert calls["n"] >= 2, f"异常后未继续下一轮，calls={calls['n']}"
                    state = state_dao.get("futures", "15m")
                    assert state is not None and state["missing"] is True, "异常后应标记 missing"
                    assert ch.last_error and "RuntimeError" in ch.last_error, ch.last_error
                finally:
                    ms.SYNC_INTERVAL_SEC["15m"] = orig

            asyncio.run(exercise())
        # ---------- 8. MarketService 生命周期（不联网） ----------
        def case_service_lifecycle_offline():
            # 只验证 start/stop 对通道对象的创建与清理；不真正连 WS
            svc = MarketService(database)
            svc._build()
            assert len(svc._channels) == 8, len(svc._channels)
            for p in svc._providers:
                asyncio.run(p.aclose())
            svc._channels.clear()
            svc._providers.clear()

        _run_case("kline_dedup_and_upsert", case_dedup, cases)
        _run_case("kline_close_stale", case_close_stale, cases)
        _run_case("kline_latest_open_time", case_latest_open_time, cases)
        _run_case("ws_parse_valid", case_ws_parse_valid, cases)
        _run_case("ws_parse_invalid", case_ws_parse_invalid, cases)
        _run_case("rest_is_closed_semantics", case_rest_is_closed_semantics, cases)
        _run_case("open_kline_can_be_updated", case_open_kline_can_be_updated, cases)
        _run_case("channel_state_upsert", case_channel_state, cases)
        _run_case("gap_fill", case_gap_fill, cases)
        _run_case("periodic_sync_survives_unexpected_error", case_periodic_sync_survives_unexpected_error, cases)
        _run_case("ws_fanout", case_ws_fanout, cases)
        _run_case("api_contract", case_api, cases)
        _run_case("service_lifecycle_offline", case_service_lifecycle_offline, cases)

        result["cases"] = cases
        result["db_path"] = str(db_path)
        result["log_dir"] = str(settings.log_dir)
        result["ok"] = all(c["ok"] for c in cases)
    except Exception as exc:
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        result["traceback"] = traceback.format_exc()
    finally:
        _restore_root_handlers(orig_handlers)
        try:
            tmp.cleanup()
        except Exception as exc:
            result["ok"] = False
            result.setdefault("errors", []).append(f"cleanup: {exc}")

    sys.stdout.write("RESULT_JSON:" + json.dumps(result, ensure_ascii=False))
    sys.stdout.flush()
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
