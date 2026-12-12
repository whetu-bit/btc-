"""阶段 0 健康检查测试（标准库 unittest + FastAPI TestClient）。

约束（见 AGENTS.md 测试清理规范）：
- 后台进程内完成，不启动真实服务器、不打开浏览器、不占用端口。
- 不读写 data/app.pid、data/stop.token，避免影响正在运行的主程序。
- 数据库指向临时文件，测试结束即清理。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

_TMPDIR = tempfile.TemporaryDirectory(prefix="btc_test_")
_TEST_DB = Path(_TMPDIR.name) / "test.db"

# 必须在导入 app.* 之前设置，避免使用真实数据库
os.environ["DB_PATH"] = str(_TEST_DB)

from fastapi.testclient import TestClient  # noqa: E402

from app.config import settings  # noqa: E402
from app.main import app  # noqa: E402

_PID_FILE = BASE_DIR / "data" / "app.pid"
_TOKEN_FILE = BASE_DIR / "data" / "stop.token"


def _snapshot(path: Path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


class HealthApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self._pid_before = _snapshot(_PID_FILE)
        self._token_before = _snapshot(_TOKEN_FILE)
        # 作为上下文管理器进入，触发 lifespan -> 初始化隔离的临时数据库
        self._ctx = TestClient(app)
        self.client = self._ctx.__enter__()

    def tearDown(self) -> None:
        # 无论成功/失败都退出上下文，释放资源
        try:
            self._ctx.__exit__(None, None, None)
        finally:
            # 断言测试未触碰主程序的 pid / token 文件
            self.assertEqual(self._pid_before, _snapshot(_PID_FILE), "测试修改了 data/app.pid")
            self.assertEqual(self._token_before, _snapshot(_TOKEN_FILE), "测试修改了 data/stop.token")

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

    def test_uses_isolated_db(self) -> None:
        self.assertEqual(settings.db_path, _TEST_DB)


def tearDownModule() -> None:
    _TMPDIR.cleanup()


if __name__ == "__main__":
    unittest.main()