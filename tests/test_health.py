"""阶段 0 健康检查测试。

设计（见 AGENTS.md §3.1 / §3.2）：
- 健康检查在**独立子进程**（tests/_health_worker.py）中执行：子进程内用 FastAPI
  TestClient，不启动真实服务器、不占端口、不打开浏览器。
- 主测试进程**不导入 app.***，因此 app.config.settings / app.main.database 等
  模块级对象不会被临时路径污染，后续测试模块不受影响。
- 子进程自行隔离 DB_PATH / LOG_DIR 到临时目录，并只清理本次创建的日志 handler。
- 主进程校验：子进程全部用例通过、真实 logs/app.log 未被写、data/app.pid 与
  data/stop.token 未被改动、环境变量未被修改、临时目录已清理。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
WORKER = Path(__file__).resolve().parent / "_health_worker.py"
PID_FILE = BASE_DIR / "data" / "app.pid"
TOKEN_FILE = BASE_DIR / "data" / "stop.token"
REAL_LOG = BASE_DIR / "logs" / "app.log"

_ENV_KEYS = ("DB_PATH", "LOG_DIR")


def _snapshot(path: Path):
    try:
        st = path.stat()
        return path.read_bytes(), st.st_mtime_ns
    except FileNotFoundError:
        return None


def _temp_dirs() -> set[str]:
    try:
        return {str(p) for p in Path(tempfile.gettempdir()).glob("btc_test_*") if p.is_dir()}
    except OSError:
        return set()


class HealthApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._pid_before = _snapshot(PID_FILE)
        cls._token_before = _snapshot(TOKEN_FILE)
        cls._log_before = _snapshot(REAL_LOG)
        cls._env_before = {k: os.environ.get(k) for k in _ENV_KEYS}
        cls._tmp_before = _temp_dirs()

        env = os.environ.copy()
        for k in _ENV_KEYS:
            env.pop(k, None)
        cls._proc = subprocess.run(
            [sys.executable, str(WORKER)],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            env=env,
        )
        cls._stdout = cls._proc.stdout or ""
        cls._stderr = cls._proc.stderr or ""
        cls._result = cls._parse_result(cls._stdout)

    @staticmethod
    def _parse_result(stdout: str) -> dict:
        for line in reversed(stdout.splitlines()):
            line = line.strip()
            if line.startswith("RESULT_JSON:"):
                return json.loads(line[len("RESULT_JSON:"):])
        return {"ok": False, "errors": ["RESULT_JSON not found in worker output"]}

    # ---- 子进程结果断言 ----
    def test_worker_exit_code_ok(self) -> None:
        self.assertEqual(
            self._proc.returncode, 0,
            f"worker exit={self._proc.returncode}\nSTDOUT:\n{self._stdout}\nSTDERR:\n{self._stderr}",
        )

    def test_all_worker_cases_pass(self) -> None:
        self.assertTrue(self._result.get("ok"), f"worker result={self._result}")
        cases = self._result.get("cases", [])
        self.assertEqual(len(cases), 4, f"cases={cases}")
        failed = [c for c in cases if not c.get("ok")]
        self.assertEqual(failed, [], f"failed cases={failed}")

    def test_worker_used_isolated_paths(self) -> None:
        self.assertIn("btc_test_", self._result.get("db_path", ""))
        self.assertIn("btc_test_", self._result.get("log_dir", ""))
        self.assertNotEqual(Path(self._result.get("db_path", "")), BASE_DIR / "data" / "btc_research.db")

    # ---- 主进程未被污染 ----
    def test_app_modules_not_imported_in_main_process(self) -> None:
        self.assertNotIn("app.config", sys.modules, "主测试进程不应导入 app.config")
        self.assertNotIn("app.main", sys.modules, "主测试进程不应导入 app.main")

    def test_environment_variables_unchanged(self) -> None:
        after = {k: os.environ.get(k) for k in _ENV_KEYS}
        self.assertEqual(self._env_before, after, "测试修改了 DB_PATH / LOG_DIR")

    def test_pid_and_token_untouched(self) -> None:
        self.assertEqual(self._pid_before, _snapshot(PID_FILE), "测试修改了 data/app.pid")
        self.assertEqual(self._token_before, _snapshot(TOKEN_FILE), "测试修改了 data/stop.token")

    def test_real_log_untouched(self) -> None:
        self.assertEqual(self._log_before, _snapshot(REAL_LOG), "测试写入了真实 logs/app.log")

    def test_no_temp_dirs_left(self) -> None:
        leaked = _temp_dirs() - self._tmp_before
        self.assertEqual(leaked, set(), f"遗留临时目录: {leaked}")


if __name__ == "__main__":
    unittest.main()