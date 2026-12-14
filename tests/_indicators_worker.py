"""Phase 2B 技术指标测试 worker（子进程隔离执行）。

约束：不联网、不写运行期文件、不启服务、不开浏览器。
结果以 RESULT_JSON 单行输出到 stdout。
"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import traceback
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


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


def _run_case(name, fn, cases):
    entry = {"name": name, "ok": False, "error": None}
    try:
        fn()
        entry["ok"] = True
    except Exception as exc:  # noqa: BLE001
        entry["error"] = f"{type(exc).__name__}: {exc}"
        entry["traceback"] = traceback.format_exc()
    cases.append(entry)


def main() -> int:
    result = {"ok": False, "cases": [], "errors": [], "db_path": "", "log_dir": ""}
    tmp = tempfile.TemporaryDirectory(prefix="btc_ind_test_")
    orig_handlers = _snapshot_root_handlers()
    try:
        tmp_path = Path(tmp.name)
        os.environ["DB_PATH"] = str(tmp_path / "test.db")
        os.environ["LOG_DIR"] = str(tmp_path / "logs")
        os.environ["MARKET_DISABLE_LIVE"] = "1"
        os.environ.pop("BINANCE_API_KEY", None)
        for mod in list(sys.modules):
            if mod.startswith("app."):
                sys.modules.pop(mod, None)

        from app.dao.db import Database
        from app.dao.kline_dao import KlineDao
        from app.models.entities import INTERVAL_MS, Kline
        from app.services.indicator_service import (
            WARMUP_BARS, _macd, _obv, _rsi, _volume_ma, compute_indicators, compute_summary,
        )

        database = Database(tmp_path / "test.db")
        database.init()
        kline_dao = KlineDao(database)
        result["db_path"] = str(tmp_path / "test.db")
        result["log_dir"] = str(tmp_path / "logs")

        BASE_TS = 1_700_000_000_000

        def mk(i, close, volume=10.0, taker_buy=6.0, closed=True):
            ot = BASE_TS + i * INTERVAL_MS["15m"]
            return Kline(
                market="spot", symbol="BTCUSDT", interval="15m",
                open_time=ot, close_time=ot + INTERVAL_MS["15m"] - 1,
                open=close, high=close + 1, low=close - 1, close=close,
                volume=volume, quote_volume=close * volume, trade_count=5,
                taker_buy_base=taker_buy, taker_buy_quote=taker_buy * close,
                is_closed=closed, source="test",
            )

        cases = []

        # 1. 空与不足历史
        def case_empty_and_short():
            assert compute_indicators([]) == []
            one = compute_indicators([mk(0, 100.0)])
            assert one[0].rsi14 is None, one[0].rsi14
            assert one[0].macd_dif is None
            assert one[0].volume_ma20 is None
            # 数据不足时 summary 状态必须为 insufficient，不得伪造
            s = compute_summary(one)
            assert s["status"] == "insufficient_history", s["status"]
            assert s["latest"] is not None

        # 2. RSI 边界：只涨=100，只跌=0，横盘=50
        def case_rsi_edges():
            up = [float(i) for i in range(1, 60)]
            down = [float(60 - i) for i in range(1, 60)]
            flat = [100.0] * 40
            assert abs(_rsi(up, 14)[-1] - 100.0) < 1e-9
            assert abs(_rsi(down, 14)[-1] - 0.0) < 1e-9
            assert abs(_rsi(flat, 14)[-1] - 50.0) < 1e-9
            # 周期不足时前 period 根必须为 None
            r = _rsi([float(i) for i in range(1, 20)], 14)
            assert all(v is None for v in r[:14]), r[:14]

        # 3. RSI 已知数值（Wilder 口径手算对照）
        def case_rsi_known_value():
            # 14 根：前 7 涨 1，后 7 跌 1 => avg_gain=0.5, avg_loss=0.5 => RSI=50
            closes = [100.0]
            for _ in range(7):
                closes.append(closes[-1] + 1.0)
            for _ in range(7):
                closes.append(closes[-1] - 1.0)
            v = _rsi(closes, 14)[14]
            assert abs(v - 50.0) < 1e-9, v

        # 4. MACD：常数序列全 0；上涨序列 DIF > DEA > 0 结构
        def case_macd():
            const = [100.0] * 60
            d, e, h = _macd(const)
            assert abs(d[-1]) < 1e-9 and abs(e[-1]) < 1e-9 and abs(h[-1]) < 1e-9, (d[-1], e[-1], h[-1])
            rising = [100.0 + i for i in range(60)]
            d2, e2, h2 = _macd(rising)
            assert d2[-1] > 0, d2[-1]
            assert abs(h2[-1] - (d2[-1] - e2[-1]) * 2.0) < 1e-9
            # 前 25 根 DIF 必须为 None（不足慢线）
            assert all(v is None for v in d2[:25]), d2[:25]

        # 5. OBV：涨加量、跌减量、平不变
        def case_obv():
            ks = [mk(0, 100.0, 10), mk(1, 101.0, 20), mk(2, 99.0, 30), mk(3, 99.0, 40)]
            o = _obv(ks)
            assert o == [0.0, 20.0, -10.0, -10.0], o

        # 6. 量均
        def case_volume_ma():
            vols = [float(i + 1) for i in range(25)]
            v = _volume_ma(vols, 20)
            assert v[:19] == [None] * 19, v[:19]
            assert abs(v[19] - (sum(range(1, 21)) / 20)) < 1e-9, v[19]
            assert abs(v[24] - (sum(range(6, 26)) / 20)) < 1e-9, v[24]

        # 7. CVD：delta 公式与累计；现货/永续独立
        def case_cvd():
            ks = [mk(0, 100.0, 10.0, 6.0), mk(1, 101.0, 20.0, 5.0), mk(2, 99.0, 30.0, 20.0)]
            pts = compute_indicators(ks)
            assert [round(p.delta, 6) for p in pts] == [2.0, -10.0, 10.0], [p.delta for p in pts]
            assert [round(p.cvd, 6) for p in pts] == [2.0, -8.0, 2.0], [p.cvd for p in pts]
            # 永续序列独立累计：不继承现货累计值
            fut = [Kline(market="futures", symbol="BTCUSDT", interval="15m",
                         open_time=k.open_time, close_time=k.close_time,
                         open=k.open, high=k.high, low=k.low, close=k.close,
                         volume=k.volume, quote_volume=k.quote_volume,
                         trade_count=k.trade_count, taker_buy_base=k.taker_buy_base,
                         taker_buy_quote=k.taker_buy_quote, is_closed=True, source="test")
                   for k in ks]
            fpts = compute_indicators(fut)
            assert [round(p.cvd, 6) for p in fpts] == [2.0, -8.0, 2.0], [p.cvd for p in fpts]

        # 8. 预热充分后状态为 ok
        def case_ready_status():
            ks = [mk(i, 100.0 + (i % 7) - 3) for i in range(WARMUP_BARS + 40)]
            pts = compute_indicators(ks)
            s = compute_summary(pts)
            assert s["status"] == "ok", s["status"]
            assert s["latest"]["rsi14"] is not None
            assert s["latest"]["macd_dea"] is not None
            assert s["latest"]["volume_ma20"] is not None

        # 9. API 契约（含历史不足路径）
        def case_api_contract():
            from fastapi.testclient import TestClient
            from app.main import app
            with TestClient(app) as c:
                # 空库：200 且明确 insufficient，不报错
                r = c.get("/api/market/indicators", params={"market": "spot", "interval": "15m", "limit": 10})
                assert r.status_code == 200, r.text
                b = r.json()
                assert b["missing"] is True
                assert b["status"] == "insufficient_history"
                assert b["points"] == []
                assert b["precision"] == "kline"
                assert "warmup_bars" in b
                # 参数校验
                r = c.get("/api/market/indicators", params={"market": "bad", "interval": "15m"})
                assert r.status_code == 400
                r = c.get("/api/market/indicators", params={"market": "spot", "interval": "2h"})
                assert r.status_code == 400
                r = c.get("/api/market/indicators", params={"market": "spot", "interval": "15m", "limit": 0})
                assert r.status_code == 422

        # 10. 有数据时 API 返回完整序列且字段齐全
        def case_api_with_data():
            from fastapi.testclient import TestClient
            from app.main import app
            ks = [mk(i, 100.0 + (i % 11) - 5) for i in range(120)]
            kline_dao.upsert_many(ks)
            with TestClient(app) as c:
                r = c.get("/api/market/indicators", params={"market": "spot", "interval": "15m", "limit": 100})
                assert r.status_code == 200, r.text
                b = r.json()
                assert b["missing"] is False
                assert b["status"] == "ok", b["status"]
                assert len(b["points"]) == 100, len(b["points"])
                p0 = b["points"][0]
                for field in ("open_time", "close", "rsi6", "rsi14", "rsi24",
                              "macd_dif", "macd_dea", "macd_hist",
                              "volume_ma20", "obv", "delta", "cvd"):
                    assert field in p0, field
                # 返回的是最近 limit 根，按时间升序
                times = [p["open_time"] for p in b["points"]]
                assert times == sorted(times), "points 必须升序"
                assert times[-1] == ks[-1].open_time

        # 11. 不写入、不修改 K 线表
        def case_readonly():
            before = kline_dao.count("spot", "BTCUSDT", "15m")
            from fastapi.testclient import TestClient
            from app.main import app
            with TestClient(app) as c:
                c.get("/api/market/indicators", params={"market": "spot", "interval": "15m", "limit": 50})
            after = kline_dao.count("spot", "BTCUSDT", "15m")
            assert before == after, f"{before} -> {after}"

        _run_case("empty_and_short_history", case_empty_and_short, cases)
        _run_case("rsi_edges", case_rsi_edges, cases)
        _run_case("rsi_known_value", case_rsi_known_value, cases)
        _run_case("macd", case_macd, cases)
        _run_case("obv", case_obv, cases)
        _run_case("volume_ma", case_volume_ma, cases)
        _run_case("cvd", case_cvd, cases)
        _run_case("ready_status", case_ready_status, cases)
        _run_case("api_contract", case_api_contract, cases)
        _run_case("api_with_data", case_api_with_data, cases)
        _run_case("readonly", case_readonly, cases)

        result["cases"] = cases
        result["ok"] = all(c["ok"] for c in cases)
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        result["traceback"] = traceback.format_exc()
    finally:
        _restore_root_handlers(orig_handlers)
        try:
            tmp.cleanup()
        except Exception as exc:  # noqa: BLE001
            result["ok"] = False
            result["errors"].append(f"cleanup: {exc}")

    sys.stdout.write("RESULT_JSON:" + json.dumps(result, ensure_ascii=False))
    sys.stdout.flush()
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())