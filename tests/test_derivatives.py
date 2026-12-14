"""Phase 2A 衍生品测试。

与 tests/test_market.py 同构：子进程隔离执行，主进程不导入 app.*，
不联网、不启服务、不打开浏览器、不读写运行期文件。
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
WORKER = Path(__file__).resolve().parent / "_derivatives_worker.py"
PID_FILE = BASE_DIR / "data" / "app.pid"
TOKEN_FILE = BASE_DIR / "data" / "stop.token"
REAL_LOG = BASE_DIR / "logs" / "app.log"
REAL_DB = BASE_DIR / "data" / "btc_research.db"

_ENV_KEYS = ("DB_PATH", "LOG_DIR", "MARKET_DISABLE_LIVE", "BINANCE_API_KEY")


def _snapshot(path: Path):
    try:
        st = path.stat()
        return path.read_bytes(), st.st_mtime_ns
    except FileNotFoundError:
        return None


def _temp_dirs() -> set[str]:
    try:
        root = Path(tempfile.gettempdir())
        return {str(p) for p in root.glob("btc_deriv_test_*") if p.is_dir()}
    except OSError:
        return set()


class DerivativeStageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._pid_before = _snapshot(PID_FILE)
        cls._token_before = _snapshot(TOKEN_FILE)
        cls._log_before = _snapshot(REAL_LOG)
        cls._db_before = _snapshot(REAL_DB)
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
            timeout=300,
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
        return {"ok": False, "errors": ["RESULT_JSON not found"]}

    def test_worker_exit_code_ok(self) -> None:
        self.assertEqual(
            self._proc.returncode, 0,
            f"worker exit={self._proc.returncode}\\nSTDOUT:\\n{self._stdout}\\nSTDERR:\\n{self._stderr}",
        )

    def test_all_cases_pass(self) -> None:
        cases = self._result.get("cases", [])
        self.assertEqual(len(cases), 6, f"cases={cases}")
        failed = [c for c in cases if not c.get("ok")]
        self.assertEqual(failed, [], f"failed cases={failed}")
        self.assertTrue(self._result.get("ok"), f"result={self._result}")

    def test_used_isolated_paths(self) -> None:
        self.assertIn("btc_deriv_test_", self._result.get("db_path", ""))
        self.assertIn("btc_deriv_test_", self._result.get("log_dir", ""))

    def test_main_process_not_polluted(self) -> None:
        self.assertNotIn("app.main", sys.modules)
        self.assertNotIn("app.services.derivative_service", sys.modules)

    def test_env_unchanged(self) -> None:
        after = {k: os.environ.get(k) for k in _ENV_KEYS}
        self.assertEqual(self._env_before, after)

    def test_runtime_files_untouched(self) -> None:
        self.assertEqual(self._pid_before, _snapshot(PID_FILE), "修改了 data/app.pid")
        self.assertEqual(self._token_before, _snapshot(TOKEN_FILE), "修改了 data/stop.token")
        self.assertEqual(self._log_before, _snapshot(REAL_LOG), "写入了 logs/app.log")
        self.assertEqual(self._db_before, _snapshot(REAL_DB), "修改了真实数据库")

    def test_no_temp_dirs_left(self) -> None:
        leaked = _temp_dirs() - self._tmp_before
        self.assertEqual(leaked, set(), f"遗留临时目录: {leaked}")


if __name__ == "__main__":
    unittest.main()
