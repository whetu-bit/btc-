"""阶段 0 健康检查测试（标准库 unittest + FastAPI TestClient）。

约束（见 AGENTS.md §3.1 测试生命周期与清理规范）：
- 进程内完成：不启动真实服务器、不占端口、不打开浏览器。
- 运行期隔离：DB_PATH / LOG_DIR 指向临时目录；不读写 data/app.pid、data/stop.token；
  测试结束后恢复被修改的环境变量，避免污染其它测试模块。
- 临时资源在 tearDownModule 中统一清理（成功/失败/异常均执行）。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

_TMPDIR = tempfile.TemporaryDirectory(prefix="btc_test_")
_TMP_ROOT = Path(_TMPDIR.name)
_TEST_DB = _TMP_ROOT / "test.db"
_TEST_LOG_DIR = _TMP_ROOT / "logs"

# 必须在导入 app.* 之前设置，避免触碰真实数据库与真实日志
_ENV_KEYS = ("DB_PATH", "LOG_DIR")
_ENV_BACKUP: dict[str, str | None] = {k: os.environ.get(k) for k in _ENV_KEYS}
os.environ["DB_PATH"] = str(_TEST_DB)
os.environ["LOG_DIR"] = str(_TEST_LOG_DIR)

from fastapi.testclient import TestClient  # noqa: E402

from app.config import settings  # noqa: E402
from app.main import app  # noqa: E402

_PID_FILE = BASE_DIR / "data" / "app.pid"
_TOKEN_FILE = BASE_DIR / "data" / "stop.token"
_REAL_LOG = BASE_DIR / "logs" / "app.log"


def _snapshot(path: Path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


class HealthApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self._pid_before = _snapshot(_PID_FILE)
        self._token_before = _snapshot(_TOKEN_FILE)
        self._real_log_before = _snapshot(_REAL_LOG)
        # 作为上下文管理器进入，触发 lifespan -> 初始化隔离的临时数据库
        self._ctx = TestClient(app)
        self.client = self._ctx.__enter__()

    def tearDown(self) -> None:
        try:
            self._ctx.__exit__(None, None, None)
        finally:
            self.assertEqual(self._pid_before, _snapshot(_PID_FILE), "测试修改了 data/app.pid")
            self.assertEqual(self._token_before, _snapshot(_TOKEN_FILE), "测试修改了 data/stop.token")
            self.assertEqual(self._real_log_before, _snapshot(_REAL_LOG), "测试写入了真实 logs/app.log")

    def test_health_ok(self) -> None:
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["database"]["ok"])
        self.assertEqual(Path(body["database"]["path"]), _TEST_DB)

    def test_index_served_as_html(self) -> None:
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/html", resp.headers.get("content-type", ""))

    def test_admin_shutdown_rejects_non_local_client(self) -> None:
        resp = self.client.post("/admin/shutdown", headers={"X-Stop-Token": settings.stop_token})
        self.assertEqual(resp.status_code, 403)

    def test_uses_isolated_db_and_log(self) -> None:
        self.assertEqual(settings.db_path, _TEST_DB)
        self.assertEqual(settings.log_dir, _TEST_LOG_DIR)
        self.assertTrue(_TEST_LOG_DIR.exists())


def tearDownModule() -> None:
    # 1) 先关闭并移除日志 handler，否则 Windows 下临时日志文件仍被占用，清理目录会失败
    import logging
    root_logger = logging.getLogger()
    for h in list(root_logger.handlers):
        try:
            h.flush()
        except Exception:
            pass
        try:
            h.close()
        except Exception:
            pass
        root_logger.removeHandler(h)

    # 2) 复位 setup_logging 的幂等标记，避免影响其它测试模块重新配置日志
    try:
        from app.utils import logger as _app_logger
        _app_logger._CONFIGURED = False
    except Exception:
        pass

    # 3) 恢复环境变量，避免污染其它测试模块
    for k, v in _ENV_BACKUP.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

    # 4) 清理临时目录（成功/失败/异常都会执行到此处）
    _TMPDIR.cleanup()


if __name__ == "__main__":
    unittest.main()