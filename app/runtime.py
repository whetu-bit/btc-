"""运行期共享状态：uvicorn Server 实例绑定，供优雅关闭使用。"""
from __future__ import annotations

from typing import Optional

_server: Optional[object] = None


def bind_server(server: object) -> None:
    global _server
    _server = server


def unbind_server() -> None:
    global _server
    _server = None


def get_server() -> Optional[object]:
    return _server


def request_shutdown() -> bool:
    server = _server
    if server is None:
        return False
    server.should_exit = True
    return True