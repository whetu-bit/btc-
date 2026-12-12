"""应用启动入口：写 pid 文件、启动 uvicorn，并提供本机优雅关闭入口。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import uvicorn  # noqa: E402

from app.config import settings  # noqa: E402


def main() -> int:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.pid_file.write_text(str(os.getpid()), encoding="utf-8")
    settings.stop_token_file.write_text(settings.stop_token, encoding="utf-8")

    config = uvicorn.Config(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.reload,
        log_level=settings.log_level.lower(),
    )
    server = uvicorn.Server(config)

    # 供 /admin/shutdown 设置，触发 server.should_exit
    from app import runtime

    runtime.bind_server(server)

    try:
        server.run()
    finally:
        runtime.unbind_server()
        for f in (settings.pid_file, settings.stop_token_file):
            try:
                if f.exists():
                    f.unlink()
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())