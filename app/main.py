"""FastAPI 应用入口：阶段 0 仅提供健康检查与前端空壳。"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import runtime
from app.config import BASE_DIR, settings
from app.api.market import router as market_router
from app.api.ws import router as ws_router
from app.dao.db import Database
from app.services.derivative_service import DerivativeService
from app.services.market_service import MarketService
from app.utils.logger import get_logger, setup_logging

setup_logging(settings.log_dir, settings.log_level, settings.log_retention_days)
logger = get_logger(__name__)

database = Database(settings.db_path)
market_service = MarketService(database)
derivative_service = DerivativeService(
    database,
    api_key=settings.binance_api_key,
    poll_stats_sec=settings.deriv_poll_stats_sec,
    poll_funding_sec=settings.deriv_poll_funding_sec,
    period=settings.deriv_period,
)
STARTED_AT = time.time()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("启动 %s，监听 %s:%s", settings.app_name, settings.host, settings.port)
    database.init()
    await market_service.start()
    await derivative_service.start()
    try:
        yield
    finally:
        await derivative_service.stop()
        await market_service.stop()
        database.checkpoint()
        logger.info("应用已停止，资源已释放")


app = FastAPI(
    title=settings.app_name,
    version="0.2.0",
    description="BTC AI 行情研究助手 - 阶段 1：行情采集与 K 线展示",
    lifespan=lifespan,
)


@app.get("/health")
def health() -> dict:
    db = database.health()
    return {
        "status": "ok" if db.get("ok") else "degraded",
        "app": settings.app_name,
        "version": app.version,
        "uptime_seconds": round(time.time() - STARTED_AT, 1),
        "database": db,
    }


@app.post("/admin/shutdown", include_in_schema=False)
def admin_shutdown(request: Request) -> dict:
    client_host = request.client.host if request.client else ""
    if client_host not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(status_code=403, detail="local only")
    token = request.headers.get("X-Stop-Token", "")
    if token != settings.stop_token:
        raise HTTPException(status_code=403, detail="invalid token")
    ok = runtime.request_shutdown()
    if not ok:
        raise HTTPException(status_code=503, detail="server not ready")
    logger.info("收到优雅关闭请求，开始释放资源")
    return {"status": "shutting_down"}

app.include_router(market_router)
app.include_router(ws_router)

web_dir = BASE_DIR / "web"
app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(str(web_dir / "index.html"))