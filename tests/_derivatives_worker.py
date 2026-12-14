"""Phase 2A 衍生品测试 worker（子进程隔离执行）。

约束：
- 不联网：Provider 用 FakeProvider，全部指标数据本地构造。
- 不写运行期文件：DB 与日志走临时目录。
- 不启服务、不开浏览器。
- 结果以 RESULT_JSON 单行输出到 stdout。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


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
    tmp = tempfile.TemporaryDirectory(prefix="btc_deriv_test_")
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
        from app.dao.derivative_dao import DerivativeDao
        from app.models.entities import (
            DERIV_STATUS_EMPTY_CYCLE,
            DERIV_STATUS_NO_API_KEY,
            DERIV_STATUS_OK,
            DERIV_STATUS_REQUEST_ERROR,
            SYMBOL,
        )
        from app.providers.market.derivatives import (
            DerivativeProvider,
            DerivativeRequestError,
        )
        from app.services.derivative_service import DerivativeService

        database = Database(tmp_path / "test.db")
        database.init()
        dao = DerivativeDao(database)
        result["db_path"] = str(tmp_path / "test.db")
        result["log_dir"] = str(tmp_path / "logs")

        TS1 = 1_700_000_000_000
        TS2 = TS1 + 300_000

        class FakeProvider(DerivativeProvider):
            name = "fake"
            market = "futures"

            def __init__(self, *, has_key=False):
                self._has_key = has_key
                self.calls = {
                    "oi": 0,
                    "funding": 0,
                    "ls": {},
                }
                self.fail = set()
                self.empty = set()

            def has_api_key(self):
                return self._has_key

            async def fetch_open_interest(self, *, period, limit=2):
                self.calls["oi"] += 1
                if "open_interest" in self.fail:
                    raise DerivativeRequestError("fake OI fail")
                if "open_interest" in self.empty:
                    return []
                return [
                    {"ts": TS1, "value": 20000.0, "value_usd": 150000000.0},
                    {"ts": TS2, "value": 20500.0, "value_usd": 152000000.0},
                ]

            async def fetch_funding_rate(self):
                self.calls["funding"] += 1
                if "funding_rate" in self.fail:
                    raise DerivativeRequestError("fake funding fail")
                return {
                    "ts": TS2,
                    "value": 0.00038,
                    "next_funding_time": TS2,
                    "mark_price": 47000.0,
                    "index_price": 46990.0,
                    "quote_time": TS2 - 1000,
                }

            async def fetch_long_short_ratio(self, metric_type, *, period, limit=2):
                self.calls["ls"][metric_type] = self.calls["ls"].get(metric_type, 0) + 1
                if metric_type in self.fail:
                    raise DerivativeRequestError(f"fake {metric_type} fail")
                if metric_type in self.empty:
                    return []
                return [
                    {"ts": TS1, "value": 1.5, "long_account": 0.6, "short_account": 0.4},
                    {"ts": TS2, "value": 1.7, "long_account": 0.63, "short_account": 0.37},
                ]

            async def aclose(self):
                pass

        cases = []

        def case_normal():
            prov = FakeProvider(has_key=True)
            svc = DerivativeService(
                database, provider=prov,
                poll_stats_sec=999, poll_funding_sec=999, period="5m",
            )
            asyncio.run(svc._poll_stats_once())
            asyncio.run(svc._poll_funding_once())
            for metric in (
                "open_interest",
                "global_long_short_account_ratio",
                "top_long_short_account_ratio",
                "top_long_short_position_ratio",
                "funding_rate",
            ):
                rows = dao.latest(metric, market="futures", symbol=SYMBOL, limit=5)
                assert rows, f"{metric} 未落库"
                assert rows[0].ts == TS2, f"{metric} 最新 ts 应为 TS2，实际 {rows[0].ts}"
                assert rows[0].source == "fake"
            oi = dao.latest("open_interest", market="futures", symbol=SYMBOL, limit=1)[0]
            assert oi.value == 20500.0
            assert oi.extra.get("value_usd") == 152000000.0
            fund = dao.latest("funding_rate", market="futures", symbol=SYMBOL, limit=1)[0]
            assert fund.value == 0.00038
            assert fund.extra.get("next_funding_time") == TS2

        def case_metric_isolation():
            prov = FakeProvider(has_key=True)
            prov.fail.add("global_long_short_account_ratio")
            svc = DerivativeService(database, provider=prov, poll_stats_sec=999, poll_funding_sec=999)
            asyncio.run(svc._poll_stats_once())
            statuses = {s.metric_type: s for s in dao.status_all(market="futures")}
            assert statuses["global_long_short_account_ratio"].status_kind == DERIV_STATUS_REQUEST_ERROR
            assert statuses["global_long_short_account_ratio"].missing is True
            assert statuses["top_long_short_account_ratio"].status_kind == DERIV_STATUS_OK
            assert statuses["top_long_short_account_ratio"].missing is False
            assert statuses["open_interest"].status_kind == DERIV_STATUS_OK

        def case_empty_cycle():
            prov = FakeProvider(has_key=True)
            prov.empty.add("open_interest")
            svc = DerivativeService(database, provider=prov, poll_stats_sec=999, poll_funding_sec=999)
            asyncio.run(svc._poll_stats_once())
            statuses = {s.metric_type: s for s in dao.status_all(market="futures")}
            assert statuses["open_interest"].status_kind == DERIV_STATUS_EMPTY_CYCLE
            assert statuses["open_interest"].missing is False
            assert statuses["open_interest"].last_success_at is not None

        def case_no_api_key():
            prov = FakeProvider(has_key=False)
            svc = DerivativeService(database, provider=prov, poll_stats_sec=999, poll_funding_sec=999)
            asyncio.run(svc._poll_stats_once())
            statuses = {s.metric_type: s for s in dao.status_all(market="futures")}
            assert statuses["top_long_short_account_ratio"].status_kind == DERIV_STATUS_NO_API_KEY
            assert statuses["top_long_short_position_ratio"].status_kind == DERIV_STATUS_NO_API_KEY
            assert statuses["global_long_short_account_ratio"].status_kind == DERIV_STATUS_OK
            assert prov.calls["ls"].get("top_long_short_account_ratio") is None

        def case_dedup():
            prov = FakeProvider(has_key=True)
            svc = DerivativeService(database, provider=prov, poll_stats_sec=999, poll_funding_sec=999)
            asyncio.run(svc._poll_stats_once())
            before = dao.count("open_interest", market="futures", symbol=SYMBOL)
            asyncio.run(svc._poll_stats_once())
            after = dao.count("open_interest", market="futures", symbol=SYMBOL)
            assert before == after == 2, f"OI 去重失败 before={before} after={after}"

        def case_ratio_scope():
            prov = FakeProvider(has_key=True)
            svc = DerivativeService(database, provider=prov, poll_stats_sec=999, poll_funding_sec=999)
            asyncio.run(svc._poll_stats_once())
            for metric in (
                "global_long_short_account_ratio",
                "top_long_short_account_ratio",
                "top_long_short_position_ratio",
            ):
                rows = dao.latest(metric, market="futures", symbol=SYMBOL, limit=1)
                assert rows
                scope = rows[0].extra.get("ratio_scope")
                if metric == "top_long_short_position_ratio":
                    assert scope == "position"
                else:
                    assert scope == "account"

        _run_case("normal_collect", case_normal, cases)
        _run_case("metric_isolation", case_metric_isolation, cases)
        _run_case("empty_cycle_vs_error", case_empty_cycle, cases)
        _run_case("no_api_key_isolated", case_no_api_key, cases)
        _run_case("dedup_same_ts", case_dedup, cases)
        _run_case("ratio_scope_distinct", case_ratio_scope, cases)

        result["cases"] = cases
        result["ok"] = all(c["ok"] for c in cases)
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        result["traceback"] = traceback.format_exc()
    finally:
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
