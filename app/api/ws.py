"""前端实时行情 WebSocket 路由。"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.models.entities import INTERVALS, MARKETS
from app.services.market_service import MarketService

router = APIRouter()


def get_service() -> MarketService:
    from app.main import market_service
    return market_service


@router.websocket("/api/ws/market")
async def market_websocket(websocket: WebSocket, market: str, interval: str) -> None:
    """订阅指定市场和周期的实时 K 线更新。"""
    if market not in MARKETS or interval not in INTERVALS:
        await websocket.close(code=1008)
        return

    service = get_service()
    await websocket.accept()
    queue = service.subscribe_klines(market, interval)
    channel = next(
        (
            item for item in service.channels_snapshot()
            if item["market"] == market and item["interval"] == interval
        ),
        {},
    )

    try:
        await websocket.send_json({
            "type": "connected",
            "market": market,
            "interval": interval,
            "upstream_connected": bool(channel.get("connected")),
            "missing": bool(channel.get("missing", True)),
        })
        while True:
            try:
                message = await asyncio.wait_for(queue.get(), timeout=25)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "heartbeat"})
                continue
            await websocket.send_json(message)
    except WebSocketDisconnect:
        pass
    finally:
        service.unsubscribe_klines(market, interval, queue)
