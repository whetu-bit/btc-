"""M4 市场综合分析测试 worker（子进程隔离执行）。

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
    tmp = tempfile.TemporaryDirectory(prefix="btc_analysis_test_")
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
            INTERVAL_MS, Kline, DerivativeSnapshot, DerivativeStatus,
        )
        from app.services.analysis_service import (
            analyze, CONCLUSION_BULLISH, CONCLUSION_BEARISH,
            CONCLUSION_RANGE, CONCLUSION_INSUFFICIENT,
            DIM_TREND, DIM_MOMENTUM, DIM_VOLUME, DIM_DERIVATIVE, DIM_DIVERGENCE,
            KIND_OBJECTIVE, KIND_INFERENCE,
        )
        from app.services.indicator_service import compute_indicators
        from app.services.divergence_service import detect_divergences

        database = Database(tmp_path / "test.db")
        database.init()
        kline_dao = KlineDao(database)
        result["db_path"] = str(tmp_path / "test.db")
        result["log_dir"] = str(tmp_path / "logs")

        BASE_TS = 1_700_000_000_000
        NOW_MS = BASE_TS + 2000 * INTERVAL_MS["15m"]

        def mk(i, close, *, high=None, low=None, volume=10.0, taker_buy=6.0, closed=True, market="spot"):
            ot = BASE_TS + i * INTERVAL_MS["15m"]
            h = high if high is not None else close + 1.0
            l = low if low is not None else close - 1.0
            return Kline(
                market=market, symbol="BTCUSDT", interval="15m",
                open_time=ot, close_time=ot + INTERVAL_MS["15m"] - 1,
                open=close, high=h, low=l, close=close,
                volume=volume, quote_volume=close * volume, trade_count=5,
                taker_buy_base=taker_buy, taker_buy_quote=taker_buy * close,
                is_closed=closed, source="test",
            )

        def build(closes, *, highs=None, lows=None, volumes=None, takers=None, closed_upto=None, market="spot"):
            ks = []
            for i, c in enumerate(closes):
                h = highs[i] if highs else None
                l = lows[i] if lows else None
                v = volumes[i] if volumes else 10.0
                tb = takers[i] if takers else 6.0
                closed = True if closed_upto is None else (i <= closed_upto)
                ks.append(mk(i, c, high=h, low=l, volume=v, taker_buy=tb, closed=closed, market=market))
            return ks

        def run_analysis(ks, *, market="spot", derivatives=None, now_ms=NOW_MS):
            pts = compute_indicators(ks)
            divs = detect_divergences(ks, pts, market=market, symbol="BTCUSDT", interval="15m")
            return analyze(
                market=market, symbol="BTCUSDT", interval="15m",
                klines=ks, points=pts, divergences=divs,
                derivatives=derivatives, now_ms=now_ms,
            )

        def make_derivatives(*, oi_val=1000.0, funding=0.0001, lsr=1.0,
                             ts_offset_ms=0, missing_metrics=()):
            ts = NOW_MS - ts_offset_ms
            metrics = {}
            def entry(metric, value, extra=None):
                if metric in missing_metrics:
                    return {
                        "metric_type": metric, "source": "test",
                        "status_kind": "request_error", "missing": True,
                        "last_success_at": None, "last_error": "boom",
                        "ts": ts, "value": value,
                    }
                e = {
                    "metric_type": metric, "source": "test",
                    "status_kind": "ok", "missing": False,
                    "last_success_at": "2024-01-01T00:00:00+00:00",
                    "last_error": None, "ts": ts, "value": value,
                }
                if extra:
                    e.update(extra)
                return e
            metrics["open_interest"] = entry("open_interest", oi_val, {"value_usd": oi_val * 100})
            metrics["funding_rate"] = entry("funding_rate", funding, {"next_funding_time": ts})
            metrics["global_long_short_account_ratio"] = entry(
                "global_long_short_account_ratio", lsr, {"ratio_scope": "account"})
            metrics["top_long_short_account_ratio"] = entry(
                "top_long_short_account_ratio", lsr, {"ratio_scope": "account"})
            metrics["top_long_short_position_ratio"] = entry(
                "top_long_short_position_ratio", lsr, {"ratio_scope": "position"})
            return {"market": "futures", "symbol": "BTCUSDT", "missing_any": False, "metrics": metrics}

        cases = []

        # 1. 空数据 -> 信号不足，8 要素齐全
        def case_empty():
            r = run_analysis([])
            assert r["conclusion"] == CONCLUSION_INSUFFICIENT, r["conclusion"]
            el = r["elements"]
            for key in ("trend", "bullish_evidence", "bearish_evidence",
                        "potential_divergence", "risks", "support_resistance",
                        "observations", "invalidation"):
                assert key in el, f"缺少要素 {key}"
            assert r["missing_count"] >= 1, "应有缺失说明"
            assert any("K 线" in m["item"] for m in r["missing"]), r["missing"]

        # 2. 强势上涨 -> 偏多，趋势/动量/量能证据为多，支撑阻力有数值依据
        def case_bullish():
            closes = [100.0 + i * 1.5 for i in range(120)]
            ks = build(closes)
            r = run_analysis(ks)
            assert r["conclusion"] == CONCLUSION_BULLISH, (r["conclusion"], r["score"])
            el = r["elements"]
            assert el["trend"]["direction"] == "bullish", el["trend"]
            assert len(el["bullish_evidence"]) > len(el["bearish_evidence"])
            sr = el["support_resistance"]
            assert sr["ref_price"] is not None
            assert sr["supports"], "上涨趋势中应存在下方支撑区"
            for z in sr["supports"]:
                assert z["low"] <= z["high"] <= sr["ref_price"], z
                assert z["touch_count"] >= 1
                assert z["evidence"], "支撑区必须带数据依据"

        # 3. 强势下跌 -> 偏空
        def case_bearish():
            closes = [200.0 - i * 1.5 for i in range(120)]
            ks = build(closes)
            r = run_analysis(ks)
            assert r["conclusion"] == CONCLUSION_BEARISH, (r["conclusion"], r["score"])
            el = r["elements"]
            assert el["trend"]["direction"] == "bearish", el["trend"]
            assert el["support_resistance"]["resistances"], "下跌趋势中应存在上方压力区"

        # 4. 震荡横盘 -> 震荡或信号不足，不强行偏多偏空
        def case_range():
            # 对称震荡：正弦波围绕固定均值来回，首尾等高、无净斜率
            import math
            # 多相位叠加的震荡：不同周期叠加，避免单一正弦在窗口两端恰好是极值
            # 造成 CVD/OBV 首尾净位移偏高。taker 与短期相位反向，模拟真实的主动买卖交替。
            closes = [100.0 + math.sin(i * 2 * math.pi / 20.0) * 2.0
                      + math.sin(i * 2 * math.pi / 7.0) * 0.8 for i in range(121)]
            takers = [6.0 - math.sin(i * 2 * math.pi / 7.0) * 1.5 for i in range(121)]
            ks = build(closes, takers=takers)
            r = run_analysis(ks)

            # 震荡行情的判定不应与强趋势同等强度：
            # 1) 趋势维度净方向应接近 0（无趋势斜率）；
            # 2) 动量维度应存在冲突（多空证据并存，consistency 低）；
            # 3) 综合净分绝对值应显著低于强趋势用例。
            dims = {d["dimension"]: d for d in r["score"]["dimensions"]}
            if "trend" in dims:
                assert abs(dims["trend"]["net_direction"]) < 0.2, dims["trend"]
            if "momentum" in dims:
                assert dims["momentum"]["conflict"] is True, dims["momentum"]
            assert abs(r["score"]["net_score"]) < 0.6, r["score"]

        # 5. 缺失数据不当作中性：缺失项必须保留原因并降低置信度
        def case_missing_preserved():
            # 现货：衍生品不适用 -> 不记为缺失、不因它降低置信度
            closes = [100.0 + i * 1.5 for i in range(120)]
            ks = build(closes)
            r_spot = run_analysis(ks, derivatives=None)
            assert not any("衍生品" in m["item"] for m in r_spot["missing"]), r_spot["missing"]
            dims = {d["dimension"] for d in r_spot["score"]["dimensions"]}
            assert DIM_DERIVATIVE not in dims, dims
            # 永续：真实缺失（derivatives=None）仍须保留缺失说明
            r_fut = run_analysis(ks, market="futures", derivatives=None)
            assert any("衍生品" in m["item"] for m in r_fut["missing"]), r_fut["missing"]
            # 现货置信度应高于同数据下永续缺失时的置信度
            assert r_spot["confidence"] >= r_fut["confidence"], (
                r_spot["confidence"], r_fut["confidence"])

        # 6. 衍生品新鲜度：过期数据不参与，且记为缺失
        def case_deriv_stale():
            closes = [100.0 + i * 1.5 for i in range(120)]
            ks = build(closes)
            stale = make_derivatives(ts_offset_ms=20 * 60 * 60 * 1000)  # 20 小时前
            r = run_analysis(ks, market="futures", derivatives=stale)
            assert any("Open Interest" == m["item"] and "过期" in m["reason"]
                       for m in r["missing"]), r["missing"]
            assert any("Funding Rate" == m["item"] and "过期" in m["reason"]
                       for m in r["missing"]), r["missing"]
            # 过期数据不应作为证据进入衍生品维度
            deriv_ev = [e for e in r["evidence"] if e["dimension"] == DIM_DERIVATIVE]
            assert deriv_ev == [], deriv_ev

        # 7. 衍生品新鲜：资金费率极端 -> 产生反向证据
        def case_deriv_fresh_extreme():
            closes = [100.0 + i * 1.5 for i in range(120)]
            ks = build(closes)
            fresh = make_derivatives(funding=0.002, lsr=2.0)
            r = run_analysis(ks, market="futures", derivatives=fresh)
            deriv_ev = [e for e in r["evidence"] if e["dimension"] == DIM_DERIVATIVE]
            assert deriv_ev, "新鲜衍生品应产生证据"
            assert any(e["direction"] == "bearish" and "资金费率" in e["title"] for e in deriv_ev), deriv_ev
            assert any("多头占优" in e["title"] for e in deriv_ev), deriv_ev

        # 8. 衍生品部分缺失：missing metric 保留原因
        def case_deriv_partial_missing():
            closes = [100.0 + i * 1.5 for i in range(120)]
            ks = build(closes)
            d = make_derivatives(missing_metrics=("open_interest", "top_long_short_account_ratio"))
            r = run_analysis(ks, market="futures", derivatives=d)
            assert any(m["item"] == "Open Interest" and "缺失" in m["reason"] for m in r["missing"]), r["missing"]
            assert any(m["item"] == "top_long_short_account_ratio" for m in r["missing"]), r["missing"]

        # 9. 现货与永续隔离：现货不读取衍生品维度
        def case_market_isolation():
            closes = [100.0 + i * 1.5 for i in range(120)]
            spot_ks = build(closes, market="spot")
            fut_ks = build(closes, market="futures")
            r_spot = run_analysis(spot_ks, market="spot", derivatives=None)
            r_fut = run_analysis(fut_ks, market="futures", derivatives=make_derivatives())
            assert r_spot["market"] == "spot" and r_fut["market"] == "futures"
            spot_dims = {d["dimension"] for d in r_spot["score"]["dimensions"]}
            assert DIM_DERIVATIVE not in spot_dims, spot_dims

        # 10. 背离为修正项：存在背离时进入 potential_divergence，且标注为推断
        def case_divergence_modifier():
            closes = [100.0 + i * 1.2 for i in range(20)] + [122.8 - i * 0.8 for i in range(12)] + \
                     [113.2 + i * 0.7 for i in range(18)] + [125.1 - i * 0.9 for i in range(12)]
            vols = ([40.0] * 20) + ([10.0] * 12) + ([2.0] * 18) + ([10.0] * 12)
            takers = ([35.0] * 20) + ([2.0] * 12) + ([0.1] * 18) + ([1.0] * 12)
            ks = build(closes, volumes=vols, takers=takers)
            r = run_analysis(ks)
            pd = r["elements"]["potential_divergence"]
            assert pd["count"] >= 1, pd
            assert pd["items"], pd
            for item in pd["items"]:
                assert item["kind"] == KIND_INFERENCE, item

        # 11. 客观 vs 推断区分：evidence 有 kind，risks/observations/invalidation 有 kind
        def case_objective_vs_inference():
            closes = [100.0 + i * 1.5 for i in range(120)]
            ks = build(closes)
            r = run_analysis(ks)
            for e in r["evidence"]:
                assert e["kind"] in (KIND_OBJECTIVE, KIND_INFERENCE), e
                assert "basis" in e and isinstance(e["basis"], dict), e
            el = r["elements"]
            for item in el["risks"] + el["observations"] + el["invalidation"]:
                assert item["kind"] in (KIND_OBJECTIVE, KIND_INFERENCE), item
                assert "basis" in item, item

        # 12. 失效条件必须有数值依据（偏多结论时给出跌破价位）
        def case_invalidation_numeric():
            closes = [100.0 + i * 1.5 for i in range(120)]
            ks = build(closes)
            r = run_analysis(ks)
            inv = r["elements"]["invalidation"]
            assert inv, "应有失效条件"
            has_numeric = False
            for item in inv:
                b = item.get("basis") or {}
                for k in ("invalidate_below", "invalidate_above"):
                    if isinstance(b.get(k), (int, float)):
                        has_numeric = True
            assert has_numeric, f"失效条件缺少数值依据: {inv}"

        # 13. 评分不是简单投票：同维度冲突证据相互抵消（一致性下降）
        def case_conflict_handling():
            # 趋势偏多但 RSI 超买（动量偏空）-> 维度间冲突，净分低于单纯按多空票数
            closes = [100.0 + i * 2.0 for i in range(120)]  # 强涨 => RSI 超买
            ks = build(closes)
            r = run_analysis(ks)
            dims = {d["dimension"]: d for d in r["score"]["dimensions"]}
            # 动量维度方向应为 bearish（RSI 超买）
            if DIM_MOMENTUM in dims:
                assert dims[DIM_MOMENTUM]["net_direction"] <= 0.0, dims[DIM_MOMENTUM]
            # 评分结构包含维度明细与一致性
            for d in r["score"]["dimensions"]:
                assert "consistency" in d and "weight" in d and "score" in d, d
            assert "thresholds" in r["score"]

        # 14. 未收盘 K 线不参与结构与趋势判定
        def case_unclosed_excluded():
            closes = [100.0 + i * 1.5 for i in range(120)]
            ks = build(closes, closed_upto=len(closes) - 2)
            r = run_analysis(ks)
            assert r["objective"]["closed_kline_count"] == len(closes) - 1, r["objective"]
            last_ot = ks[-1].open_time
            assert r["objective"]["latest_closed_open_time"] != last_ot, "未收盘 K 线被当作已收盘"

        # 15. API 契约与只读性
        def case_api_contract():
            from fastapi.testclient import TestClient
            from app.main import app
            with TestClient(app) as c:
                r = c.get("/api/market/analysis", params={"market": "spot", "interval": "15m"})
                assert r.status_code == 200, r.text
                b = r.json()
                assert b["conclusion"] == CONCLUSION_INSUFFICIENT
                assert "elements" in b and "score" in b and "missing" in b
                r = c.get("/api/market/analysis", params={"market": "bad", "interval": "15m"})
                assert r.status_code == 400
                r = c.get("/api/market/analysis", params={"market": "spot", "interval": "2h"})
                assert r.status_code == 400
            before = kline_dao.count("spot", "BTCUSDT", "15m")
            with TestClient(app) as c:
                c.get("/api/market/analysis", params={"market": "spot", "interval": "15m", "limit": 50})
            assert kline_dao.count("spot", "BTCUSDT", "15m") == before, "端点不应写库"

        # 16. 有数据时 API 返回完整 8 要素与四类结论之一
        def case_api_with_data():
            from fastapi.testclient import TestClient
            from app.main import app
            closes = [100.0 + i * 1.5 for i in range(120)]
            ks = build(closes)
            kline_dao.upsert_many(ks)
            with TestClient(app) as c:
                r = c.get("/api/market/analysis", params={"market": "spot", "interval": "15m", "limit": 300})
                assert r.status_code == 200, r.text
                b = r.json()
                assert b["conclusion"] in (CONCLUSION_BULLISH, CONCLUSION_BEARISH,
                                           CONCLUSION_RANGE, CONCLUSION_INSUFFICIENT)
                el = b["elements"]
                for key in ("trend", "bullish_evidence", "bearish_evidence",
                            "potential_divergence", "risks", "support_resistance",
                            "observations", "invalidation"):
                    assert key in el, f"缺少要素 {key}"
                assert isinstance(b["evidence"], list) and b["evidence"]
                assert isinstance(b["missing"], list)

        # 17. 趋势摘要综合：反映均线结构 + 价格斜率
        def case_trend_summary_synthesized():
            closes = [100.0 + i * 1.5 for i in range(120)]
            ks = build(closes)
            r = run_analysis(ks)
            trend = r["elements"]["trend"]
            assert "均线" in trend["text"] or "价格" in trend["text"], trend
            comps = trend.get("components") or []
            assert len(comps) >= 2, trend
            # 强趋势下均线与斜率一致偏多，不应标分歧
            assert trend.get("conflict") is False, trend
            assert trend["direction"] == "bullish", trend

        # 18. 趋势分歧：均线结构与价格斜率方向矛盾时标注「趋势分歧」并展示依据
        def case_trend_divergence_conflict():
            # 长期缓慢上行（EMA20 上穿 EMA50，均线结构偏多），
            # 但最近 20 根明显下行（价格斜率偏空）-> 趋势分歧
            closes = [300.0 - i * 1.5 for i in range(100)] + [151.0 + i * 0.2 for i in range(21)]
            ks = build(closes)
            r = run_analysis(ks)
            trend = r["elements"]["trend"]
            assert trend.get("conflict") is True, trend
            assert trend["text"] == "趋势分歧", trend
            comps = trend.get("components") or []
            dirs = {c["direction"] for c in comps}
            assert "bullish" in dirs and "bearish" in dirs, comps
            basis = trend.get("basis") or {}
            assert "ma" in basis and "slope" in basis, basis
            assert trend["direction"] == "neutral", trend
        _run_case("empty", case_empty, cases)
        _run_case("trend_summary_synthesized", case_trend_summary_synthesized, cases)
        _run_case("trend_divergence_conflict", case_trend_divergence_conflict, cases)
        _run_case("bullish", case_bullish, cases)
        _run_case("bearish", case_bearish, cases)
        _run_case("range", case_range, cases)
        _run_case("missing_preserved", case_missing_preserved, cases)
        _run_case("deriv_stale", case_deriv_stale, cases)
        _run_case("deriv_fresh_extreme", case_deriv_fresh_extreme, cases)
        _run_case("deriv_partial_missing", case_deriv_partial_missing, cases)
        _run_case("market_isolation", case_market_isolation, cases)
        _run_case("divergence_modifier", case_divergence_modifier, cases)
        _run_case("objective_vs_inference", case_objective_vs_inference, cases)
        _run_case("invalidation_numeric", case_invalidation_numeric, cases)
        _run_case("conflict_handling", case_conflict_handling, cases)
        _run_case("unclosed_excluded", case_unclosed_excluded, cases)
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