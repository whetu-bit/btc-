"""Phase 2C 背离检测测试 worker（子进程隔离执行）。

不联网、不写运行期文件、不启服务、不开浏览器。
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
    tmp = tempfile.TemporaryDirectory(prefix="btc_div_test_")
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
        from app.models.entities import (
            DIV_BEARISH, DIV_BULLISH, DIV_STATUS_CONFIRMED, DIV_STATUS_PENDING,
            INTERVAL_MS, Kline,
        )
        from app.services.divergence_service import detect_divergences
        from app.services.indicator_service import compute_indicators

        database = Database(tmp_path / "test.db")
        database.init()
        kline_dao = KlineDao(database)
        result["db_path"] = str(tmp_path / "test.db")
        result["log_dir"] = str(tmp_path / "logs")

        BASE_TS = 1_700_000_000_000

        def mk(i, close, *, high=None, low=None, volume=10.0, taker_buy=6.0, closed=True):
            ot = BASE_TS + i * INTERVAL_MS["15m"]
            h = high if high is not None else close + 1.0
            l = low if low is not None else close - 1.0
            return Kline(
                market="spot", symbol="BTCUSDT", interval="15m",
                open_time=ot, close_time=ot + INTERVAL_MS["15m"] - 1,
                open=close, high=h, low=l, close=close,
                volume=volume, quote_volume=close * volume, trade_count=5,
                taker_buy_base=taker_buy, taker_buy_quote=taker_buy * close,
                is_closed=closed, source="test",
            )

        def build(closes, *, highs=None, lows=None, volumes=None, takers=None, closed_upto=None):
            ks = []
            for i, c in enumerate(closes):
                h = highs[i] if highs else None
                l = lows[i] if lows else None
                v = volumes[i] if volumes else 10.0
                tb = takers[i] if takers else 6.0
                closed = True if closed_upto is None else (i <= closed_upto)
                ks.append(mk(i, c, high=h, low=l, volume=v, taker_buy=tb, closed=closed))
            return ks

        def detect(ks):
            pts = compute_indicators(ks)
            return detect_divergences(ks, pts, market="spot", symbol="BTCUSDT", interval="15m"), pts

        cases = []

        # 1. 空 / 单根 / 数据不足 -> 无信号，不报错
        def case_empty_and_short():
            for ks in ([], [mk(0, 100.0)], [mk(i, 100.0 + i) for i in range(5)]):
                sig, _ = detect(ks)
                assert sig == [], sig

        # 2. 纯上涨无背离 -> 无信号（过滤误报）
        def case_no_divergence_uptrend():
            closes = [100.0 + i for i in range(120)]
            ks = build(closes)
            sig, _ = detect(ks)
            top = [s for s in sig if s.div_type == DIV_BEARISH]
            assert top == [], f"单调上涨不应出现顶背离: {[ (s.indicator, s.p1_time, s.p2_time) for s in top ]}"

        # 3. 典型顶背离：价格两个高点抬高，但 RSI/MACD 高点降低
        #    构造：先强涨到高点1（RSI 高），回落后再涨到更高价（但涨幅温和 -> RSI 更低）
        def case_bearish_divergence():
            closes = []
            # 段1：快速上涨 20 根，制造高 RSI
            for i in range(20):
                closes.append(100.0 + i * 1.2)
            # 段2：回落 12 根
            for i in range(12):
                closes.append(122.8 - i * 0.8)
            # 段3：缓涨 18 根，价格创新高但动量弱
            for i in range(18):
                closes.append(113.2 + i * 0.7)
            # 段4：回落，给第二高点右侧确认
            for i in range(12):
                closes.append(125.1 - i * 0.9)
            ks = build(closes)
            sig, pts = detect(ks)
            # 顶背离应出现（RSI 或 MACD）
            top = [s for s in sig if s.div_type == DIV_BEARISH]
            assert top, "应识别出顶背离"
            assert any(s.indicator in ("rsi", "macd", "cvd", "obv") for s in top), [s.indicator for s in top]
            s = top[0]
            assert s.p2_price > s.p1_price, (s.p1_price, s.p2_price)
            assert s.p2_indicator < s.p1_indicator, (s.p1_indicator, s.p2_indicator)
            assert s.status in (DIV_STATUS_PENDING, DIV_STATUS_CONFIRMED)
            assert s.p1_time < s.p2_time

        # 4. 典型底背离：价格两个低点降低，但指标低点抬高
        def case_bullish_divergence():
            closes = []
            # 段1：快速下跌，制造低 RSI
            for i in range(20):
                closes.append(200.0 - i * 1.2)
            # 段2：反弹 12 根
            for i in range(12):
                closes.append(177.2 + i * 0.8)
            # 段3：缓跌 18 根，价格创新低但动能弱
            for i in range(18):
                closes.append(186.8 - i * 0.7)
            # 段4：回升
            for i in range(12):
                closes.append(174.9 + i * 0.9)
            ks = build(closes)
            sig, pts = detect(ks)
            bot = [s for s in sig if s.div_type == DIV_BULLISH]
            assert bot, "应识别出底背离"
            assert any(s.indicator in ("rsi", "macd", "cvd", "obv") for s in bot), [s.indicator for s in bot]
            s = bot[0]
            assert s.p2_price < s.p1_price, (s.p1_price, s.p2_price)
            assert s.p2_indicator > s.p1_indicator, (s.p1_indicator, s.p2_indicator)

        # 5. 未收盘 K 线不参与拐点判定（无未来数据泄漏 / 不重绘）
        def case_unclosed_excluded():
            closes = [100.0 + i * 1.2 for i in range(20)] + [122.8 - i * 0.8 for i in range(12)] + \
                     [113.2 + i * 0.7 for i in range(18)] + [125.1 - i * 0.9 for i in range(12)]
            ks = build(closes, closed_upto=len(closes) - 2)  # 最后一根未收盘
            sig, _ = detect(ks)
            last_ot = ks[-1].open_time
            for s in sig:
                assert s.p1_time != last_ot, "未收盘 K 线被用作 p1 拐点"
                assert s.p2_time != last_ot, "未收盘 K 线被用作 p2 拐点"
            # 拐点必须有右侧 PIVOT_RIGHT 根；最后 3 根内不应出现 p2
            ot_map = {k.open_time: i for i, k in enumerate(ks)}
            for s in sig:
                assert ot_map[s.p2_time] <= len(ks) - 4, "p2 太靠近末尾，右侧未确认"

        # 6. 确认状态：pending 与 confirmed 区分正确
        def case_confirm_status():
            # 顶背离后价格跌破第二高点（后续 K 线 low < p2 high）=> confirmed
            closes = [100.0 + i * 1.5 for i in range(20)] + [128.5 - i * 1.2 for i in range(12)] + \
                     [114.1 + i * 1.0 for i in range(18)] + [131.1 - i * 3.0 for i in range(12)]
            ks = build(closes)
            sig, _ = detect(ks)
            top = [s for s in sig if s.div_type == DIV_BEARISH]
            assert top, "应识别出顶背离"
            s = top[0]
            assert s.status == DIV_STATUS_CONFIRMED, s.status
            assert s.confirmed_at is not None and s.confirmed_at > s.p2_time
            assert s.confirm_price is not None

        # 7. 重复信号去重：同 (indicator, p1, p2, type) 不重复
        def case_no_duplicate():
            closes = [100.0 + i * 1.2 for i in range(20)] + [122.8 - i * 0.8 for i in range(12)] + \
                     [113.2 + i * 0.7 for i in range(18)] + [125.1 - i * 0.9 for i in range(12)]
            ks = build(closes)
            sig, _ = detect(ks)
            keys = [(s.indicator, s.p1_time, s.p2_time, s.div_type) for s in sig]
            assert len(keys) == len(set(keys)), "存在重复信号"

        # 8. 市场/周期隔离：现货与永续分别检测，互不混淆
        def case_market_isolation():
            closes = [100.0 + i * 1.2 for i in range(20)] + [122.8 - i * 0.8 for i in range(12)] + \
                     [113.2 + i * 0.7 for i in range(18)] + [125.1 - i * 0.9 for i in range(12)]
            spot = build(closes)
            fut = [Kline(market="futures", symbol="BTCUSDT", interval="15m",
                         open_time=k.open_time, close_time=k.close_time,
                         open=k.open, high=k.high, low=k.low, close=k.close,
                         volume=k.volume, quote_volume=k.quote_volume,
                         trade_count=k.trade_count, taker_buy_base=k.taker_buy_base,
                         taker_buy_quote=k.taker_buy_quote, is_closed=k.is_closed, source="t")
                   for k in spot]
            s1 = detect_divergences(spot, compute_indicators(spot), market="spot", symbol="BTCUSDT", interval="15m")
            s2 = detect_divergences(fut, compute_indicators(fut), market="futures", symbol="BTCUSDT", interval="15m")
            assert all(s.market == "spot" for s in s1), "spot 信号混入其他市场"
            assert all(s.market == "futures" for s in s2), "futures 信号混入其他市场"
            assert all(s.interval == "15m" for s in s1 + s2), "周期标记错误"

        # 9. OBV / CVD 背离也能识别（量能类）
        def case_obv_cvd():
            # 价格两个高点抬高，但量能与主动买量在后一个高点明显萎缩
            # -> OBV / CVD 高点降低，构成顶背离
            closes = [100.0 + i * 1.2 for i in range(20)] + [122.8 - i * 0.8 for i in range(12)] + \
                     [113.2 + i * 0.7 for i in range(18)] + [125.1 - i * 0.9 for i in range(12)]
            vols = ([40.0] * 20) + ([10.0] * 12) + ([2.0] * 18) + ([10.0] * 12)
            # 段3 主动买极低，且段2/3/4 有净主动卖，使 CVD 累计在第二高点低于第一高点
            takers = ([35.0] * 20) + ([2.0] * 12) + ([0.1] * 18) + ([1.0] * 12)
            ks = build(closes, volumes=vols, takers=takers)
            sig, pts = detect(ks)
            inds = {s.indicator for s in sig}
            assert "obv" in inds, f"应识别 OBV 背离, got {inds}"
            assert "cvd" in inds, f"应识别 CVD 背离, got {inds}"
        # 9b. 确认条件收紧：顶背离后仅小幅回落（未跌破颈线）应为 pending
        def case_confirm_needs_structure_break():
            # 顶背离：两个高点抬高 + RSI 降低
            closes = [100.0 + i * 1.2 for i in range(20)] + [122.8 - i * 0.8 for i in range(12)] + \
                     [113.2 + i * 0.7 for i in range(18)]
            # 第二高点后仅小幅回落，未跌破两拐点区间最低点（颈线）
            closes += [125.1 - i * 0.15 for i in range(10)]
            ks = build(closes)
            sig, _ = detect(ks)
            top = [s for s in sig if s.div_type == DIV_BEARISH]
            assert top, "应识别出顶背离"
            # 颈线 = 两拐点区间最低价；仅小幅回落不该确认
            for s in top:
                assert s.status == DIV_STATUS_PENDING, (
                    f"未跌破颈线不应确认，got {s.status} (p1={s.p1_time}, p2={s.p2_time})")

        # 9c. 确认条件：顶背离后跌破颈线应确认
        def case_confirm_on_neckline_break():
            closes = [100.0 + i * 1.2 for i in range(20)] + [122.8 - i * 0.8 for i in range(12)] + \
                     [113.2 + i * 0.7 for i in range(18)] + [125.1 - i * 3.5 for i in range(12)]
            ks = build(closes)
            sig, _ = detect(ks)
            top = [s for s in sig if s.div_type == DIV_BEARISH]
            assert top, "应识别出顶背离"
            confirmed = [s for s in top if s.status == DIV_STATUS_CONFIRMED]
            assert confirmed, f"跌破颈线应确认，got {[(s.status) for s in top]}"

        # 9d. 累计型指标对起点不敏感：平移 OBV/CVD 累计起点不改变背离判定
        def case_cumulative_start_invariance():
            # OBV/CVD 是累计量：在序列前面追加若干根 K 线会改变累计初值，
            # 但不应改变后续形态的背离判定（区间极差归一化与起点无关）。
            base_closes = [100.0 + i * 1.2 for i in range(20)] + [122.8 - i * 0.8 for i in range(12)] + \
                          [113.2 + i * 0.7 for i in range(18)] + [125.1 - i * 0.9 for i in range(12)]
            base_vols = ([40.0] * 20) + ([10.0] * 12) + ([2.0] * 18) + ([10.0] * 12)
            base_takers = ([35.0] * 20) + ([2.0] * 12) + ([0.1] * 18) + ([1.0] * 12)
            ks_a = build(base_closes, volumes=base_vols, takers=base_takers)
            sig_a, _ = detect(ks_a)
            a_keys = {(s.indicator, s.div_type) for s in sig_a if s.indicator in ("obv", "cvd")}

            # 前面追加 10 根：价格平稳、净主动卖，使 OBV/CVD 累计初值大幅偏移
            prefix_n = 10
            pre_closes = [base_closes[0] - 5.0 + i * 0.1 for i in range(prefix_n)]
            pre_vols = [500.0] * prefix_n
            pre_takers = [100.0] * prefix_n
            ks_b = build(pre_closes + base_closes, volumes=pre_vols + base_vols,
                         takers=pre_takers + base_takers)
            sig_b, _ = detect(ks_b)
            b_keys = {(s.indicator, s.div_type) for s in sig_b if s.indicator in ("obv", "cvd")}

            # 追加前缀改变了累计初值（时间戳整体平移），但背离形态判定不应改变
            # 故按 (指标, 方向) 比较，不比较绝对时间戳
            missing = a_keys - b_keys
            assert not missing, f"累计起点变化导致背离消失: {missing}"
            assert a_keys, "基准序列应至少检出一条 OBV/CVD 背离"
        # 9e. MACD 柱接近零时不应因除以近零值而异常放大（专项）
        def case_macd_near_zero_ratio():
            from app.services.divergence_service import _indicator_delta_ratio
            # 第一个拐点值接近零，第二个拐点明显变化；区间极差归一化应给出 0~1 的合理值
            s = [0.0001, 0.4, 0.9, 1.5, 0.5]
            r = _indicator_delta_ratio("macd", s, 0, 4)
            assert 0.0 < r <= 1.0, f"MACD 近零归一化应落在 (0,1]，got {r}"
            # 旧口径 abs(ind2-ind1)/abs(ind1) 在 ind1=0.0001 时会得到约 5000；
            # 新口径必须显著小于该值，证明未再受近零影响
            naive = abs(0.5 - 0.0001) / abs(0.0001)
            assert r < naive / 100.0, f"仍受近零放大影响: r={r}, naive={naive}"
            # 区间内 MACD 无波动时返回 0，不构成背离
            assert _indicator_delta_ratio("macd", [1.0, 1.0, 1.0], 0, 2) == 0.0
            # 对照：RSI 仍采用相对百分比口径（有界指标，不受影响）
            rsi_r = _indicator_delta_ratio("rsi", [20.0, 30.0, 40.0, 35.0, 25.0], 0, 4)
            assert abs(rsi_r - 0.25) < 1e-9, rsi_r
        # 10. API 契约与只读性
        def case_api_contract():
            from fastapi.testclient import TestClient
            from app.main import app
            with TestClient(app) as c:
                r = c.get("/api/market/divergences", params={"market": "spot", "interval": "15m"})
                assert r.status_code == 200, r.text
                b = r.json()
                assert b["missing"] is True
                assert b["signals"] == []
                assert b["count"] == 0
                assert "note" in b and "status_counts" in b
                assert b["status_counts"] == {"pending": 0, "confirmed": 0}
                r = c.get("/api/market/divergences", params={"market": "bad", "interval": "15m"})
                assert r.status_code == 400
                r = c.get("/api/market/divergences", params={"market": "spot", "interval": "2h"})
                assert r.status_code == 400
            before = kline_dao.count("spot", "BTCUSDT", "15m")
            with TestClient(app) as c:
                c.get("/api/market/divergences", params={"market": "spot", "interval": "15m", "limit": 50})
            assert kline_dao.count("spot", "BTCUSDT", "15m") == before, "端点不应写库"

        # 11. 有数据时 API 返回完整信号字段
        def case_api_with_data():
            from fastapi.testclient import TestClient
            from app.main import app
            closes = [100.0 + i * 1.2 for i in range(20)] + [122.8 - i * 0.8 for i in range(12)] + \
                     [113.2 + i * 0.7 for i in range(18)] + [125.1 - i * 0.9 for i in range(12)]
            ks = build(closes)
            kline_dao.upsert_many(ks)
            with TestClient(app) as c:
                r = c.get("/api/market/divergences", params={"market": "spot", "interval": "15m", "limit": 300})
                assert r.status_code == 200, r.text
                b = r.json()
                assert b["missing"] is False
                assert b["count"] >= 1, b
                s = b["signals"][0]
                for field in ("market", "symbol", "interval", "indicator", "div_type",
                              "status", "strength", "p1_time", "p1_price", "p1_indicator",
                              "p2_time", "p2_price", "p2_indicator",
                              "confirmed_at", "confirm_price", "price_low", "price_high"):
                    assert field in s, field
                assert s["p1_time"] < s["p2_time"]
                assert s["status"] in ("pending", "confirmed")
                assert s["strength"] in ("weak", "medium", "strong")
                # 按 p2_time 升序
                times = [x["p2_time"] for x in b["signals"]]
                assert times == sorted(times), "signals 必须按时间升序"

        _run_case("empty_and_short", case_empty_and_short, cases)
        _run_case("no_divergence_uptrend", case_no_divergence_uptrend, cases)
        _run_case("bearish_divergence", case_bearish_divergence, cases)
        _run_case("bullish_divergence", case_bullish_divergence, cases)
        _run_case("unclosed_excluded", case_unclosed_excluded, cases)
        _run_case("confirm_status", case_confirm_status, cases)
        _run_case("no_duplicate", case_no_duplicate, cases)
        _run_case("market_isolation", case_market_isolation, cases)
        _run_case("obv_cvd", case_obv_cvd, cases)
        _run_case("confirm_needs_structure_break", case_confirm_needs_structure_break, cases)
        _run_case("confirm_on_neckline_break", case_confirm_on_neckline_break, cases)
        _run_case("cumulative_start_invariance", case_cumulative_start_invariance, cases)
        _run_case("macd_near_zero_ratio", case_macd_near_zero_ratio, cases)
        _run_case("api_contract", case_api_contract, cases)
        _run_case("api_with_data", case_api_with_data, cases)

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