"""健康检查测试的独立子进程执行器。

由 tests/test_health.py 通过 subprocess 启动。
- 子进程内使用 FastAPI TestClient，不启动真实服务器、不占端口、不打开浏览器。
- 自行隔离 DB_PATH / LOG_DIR 到本次临时目录。
- 日志 handler 只清理本次 setup_logging 创建的，并恢复进入前的原有 handler。
- 不读写 data/app.pid、data/stop.token。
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


def _isolate_env(tmp_root: Path) -> None:
    os.environ["DB_PATH"] = str(tmp_root / "test.db")
    os.environ["LOG_DIR"] = str(tmp_root / "logs")
    # 阶段 1 起 app.main 的 lifespan 会启动行情采集；健康测试禁止真实联网。
    os.environ["MARKET_DISABLE_LIVE"] = "1"


def _snapshot_root_handlers() -> list:
    return list(logging.getLogger().handlers)


def _restore_root_handlers(original: list) -> None:
    """只移除本次新增的 handler 并关闭；把原有 handler 装回；不动其他模块资源。"""
    root = logging.getLogger()
    created = [h for h in list(root.handlers) if h not in original]
    for h in created:
        try:
            h.flush()
        except Exception:
            pass
        try:
            h.close()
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

    tmp = tempfile.TemporaryDirectory(prefix="btc_test_")
    tmp_root = Path(tmp.name)
    orig_handlers = _snapshot_root_handlers()
    result: dict = {"ok": False, "cases": [], "errors": []}

    try:
        _isolate_env(tmp_root)
        if str(BASE_DIR) not in sys.path:
            sys.path.insert(0, str(BASE_DIR))

        from fastapi.testclient import TestClient  # noqa: E402
        from app.config import settings  # noqa: E402
        from app.main import app  # noqa: E402

        db_path = Path(settings.db_path)
        log_dir = Path(settings.log_dir)

        cases: list = []

        def case_health_ok():
            with TestClient(app) as c:
                r = c.get("/health")
                assert r.status_code == 200, f"status={r.status_code}"
                b = r.json()
                assert b["status"] == "ok", f"status={b['status']}"
                assert b["database"]["ok"] is True, b["database"]
                assert Path(b["database"]["path"]) == db_path, b["database"]["path"]

        def case_index_html():
            with TestClient(app) as c:
                r = c.get("/")
                assert r.status_code == 200, f"status={r.status_code}"
                assert "text/html" in r.headers.get("content-type", "")

        def case_shutdown_403():
            with TestClient(app) as c:
                r = c.post("/admin/shutdown", headers={"X-Stop-Token": settings.stop_token})
                assert r.status_code == 403, f"status={r.status_code}"

        def case_isolated_paths():
            assert Path(settings.db_path) == db_path
            assert Path(settings.log_dir) == log_dir
            assert log_dir.exists(), "临时日志目录未创建"

        _run_case("health_ok", case_health_ok, cases)
        _run_case("index_served_as_html", case_index_html, cases)
        _run_case("admin_shutdown_rejects_non_local_client", case_shutdown_403, cases)
        _run_case("uses_isolated_db_and_log", case_isolated_paths, cases)

        result["cases"] = cases
        result["db_path"] = str(db_path)
        result["log_dir"] = str(log_dir)
        # PID/Token 的一致性统一由主测试进程的前后快照校验（tests/test_health.py）。
        # 此处不做存在性判断：用户可能正在运行本项目，这两个文件本就应该存在。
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
