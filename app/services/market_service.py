"""行情采集服务：REST 历史同步 + WS 实时更新 + 断线重连 + 缺口补齐 + 去重。

设计约束（ARCHITECTURE 第六节）：
- 每个 (market, interval) 一个独立采集通道，互不阻塞。
- REST 负责历史与收盘校正；WS 负责当前未收盘 K 线。
- 断线后指数退避重连，重连成功后立即 REST 补拉缺口。
- 任何失败都必须把状态标记为 missing，前端显示"数据缺失"，绝不伪造。
"""
from __future__ import annotations

import asyncio
import json
import os
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable

import websockets

from app.dao.db import Database
from app.dao.kline_dao import ChannelStateDao, KlineDao
from app.models.entities import INTERVAL_MS, INTERVALS, MARKETS, SYMBOL, Kline
from app.providers.market.base import MarketProvider, MarketProviderError

logger = logging.getLogger(__name__)

# 启动时每周期拉取的初始历史根数
INITIAL_SYNC_BARS = 500

# 运行期 REST 增量同步间隔（秒），按周期不同
SYNC_INTERVAL_SEC = {
    "15m": 300,
    "1h": 600,
    "4h": 900,
    "1d": 1800,
}

WS_MAX_BACKOFF = 60.0
WS_BASE_BACKOFF = 1.0
WS_OPEN_TIMEOUT = 20.0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _parse_ws_kline(market: str, interval: str, source: str, payload: dict) -> Kline | None:
    """把 Binance WS kline 事件转成 Kline；非法负载返回 None（不抛异常）。"""
    try:
        k = payload["k"]
        return Kline(
            market=market,
            symbol=k["s"],
            interval=interval,
            open_time=int(k["t"]),
            close_time=int(k["T"]),
            open=float(k["o"]),
            high=float(k["h"]),
            low=float(k["l"]),
            close=float(k["c"]),
            volume=float(k["v"]),
            quote_volume=float(k["q"]),
            trade_count=int(k["n"]),
            taker_buy_base=float(k["V"]),
            taker_buy_quote=float(k["Q"]),
            is_closed=bool(k["x"]),
            source=source,
        )
    except (KeyError, TypeError, ValueError):
        return None


class MarketChannel:
    """单个 (market, interval) 的采集通道。"""

    def __init__(
        self,
        *,
        provider: MarketProvider,
        kline_dao: KlineDao,
        state_dao: ChannelStateDao,
        interval: str,
        on_kline: Callable[[Kline], None] | None = None,
    ) -> None:
        self.provider = provider
        self.kline_dao = kline_dao
        self.state_dao = state_dao
        self.market = provider.market
        self.interval = interval
        self.on_kline = on_kline
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.reconnects = 0
        self.connected = False
        self.last_error: str | None = None

    def _publish_kline(self, kline: Kline) -> None:
        if self.on_kline is None:
            return
        try:
            self.on_kline(kline)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[%s/%s] K 线推送到前端失败: %s", self.market, self.interval, exc)

    # -------------------------------------------------------------- lifecycle

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._run(), name=f"channel-{self.market}-{self.interval}")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=10)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()
                try:
                    await self._task
                except (asyncio.CancelledError, Exception):
                    pass
            self._task = None
        self._persist_state(connected=False, missing=self.last_error is not None)

    # ------------------------------------------------------------------- loop

    async def _run(self) -> None:
        # 1) 首次历史同步；失败也要进入 WS 循环，让状态如实标记 missing
        try:
            await self._initial_sync()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"initial_sync: {exc}"
            logger.warning("[%s/%s] 初始同步失败: %s", self.market, self.interval, exc)
            self._persist_state(connected=False, missing=True)

        # 2) REST 增量同步（后台周期任务）
        sync_task = asyncio.create_task(self._periodic_sync(), name=f"sync-{self.market}-{self.interval}")

        # 3) WS 主循环（带指数退避重连）
        try:
            await self._ws_loop()
        finally:
            sync_task.cancel()
            try:
                await sync_task
            except (asyncio.CancelledError, Exception):
                pass

    # ----------------------------------------------------------- REST sync

    async def _initial_sync(self) -> None:
        rows = await self.provider.fetch_klines(self.interval, limit=INITIAL_SYNC_BARS)
        if rows:
            self.kline_dao.upsert_many(rows)
            self._publish_kline(rows[-1])
            self.kline_dao.close_stale(
                self.market, SYMBOL, self.interval,
                _now_ms() - INTERVAL_MS[self.interval],
            )
        self.last_error = None
        self._persist_state(
            connected=self.connected,
            missing=False,
            last_rest_at=_now_iso(),
            last_kline_open_time=rows[-1].open_time if rows else None,
        )
        logger.info("[%s/%s] 初始同步完成，%d 根", self.market, self.interval, len(rows))

    async def _gap_fill(self) -> None:
        """从库中最大 open_time 之后补拉到当前。"""
        latest = self.kline_dao.latest_open_time(self.market, SYMBOL, self.interval)
        now = _now_ms()
        if latest is None:
            await self._initial_sync()
            return
        # 只补已收盘的缺口；未收盘那根由 WS 负责
        start = latest + INTERVAL_MS[self.interval]
        if start >= now:
            return
        remaining = max(1, min(1000, (now - start) // INTERVAL_MS[self.interval] + 2))
        rows = await self.provider.fetch_klines(
            self.interval, limit=int(remaining), start_time=start,
        )
        if rows:
            self.kline_dao.upsert_many(rows)
            self._publish_kline(rows[-1])
        self.kline_dao.close_stale(
            self.market, SYMBOL, self.interval,
            now - INTERVAL_MS[self.interval],
        )
        self._persist_state(
            connected=self.connected,
            missing=False,
            last_rest_at=_now_iso(),
            last_kline_open_time=rows[-1].open_time if rows else latest,
        )
        if rows:
            logger.info("[%s/%s] 缺口补齐 %d 根", self.market, self.interval, len(rows))

    async def _periodic_sync(self) -> None:
        interval_sec = SYNC_INTERVAL_SEC.get(self.interval, 600)
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval_sec)
                return  # stop 被设置
            except asyncio.TimeoutError:
                pass
            try:
                await self._gap_fill()
            except Exception as exc:  # noqa: BLE001
                # 任何异常都不得让后台增量同步任务静默退出；如实标记缺失并继续下一轮。
                self.last_error = f"rest: {type(exc).__name__}: {exc}"
                logger.warning("[%s/%s] 增量同步失败: %s", self.market, self.interval, exc)
                self._persist_state(connected=self.connected, missing=True)

    # ------------------------------------------------------------------- WS

    async def _ws_loop(self) -> None:
        backoff = WS_BASE_BACKOFF
        while not self._stop.is_set():
            url = f"{self.provider.ws_url}/{self.provider.ws_stream(self.interval)}"
            try:
                async with websockets.connect(
                    url, open_timeout=WS_OPEN_TIMEOUT, ping_interval=20, ping_timeout=20
                ) as ws:
                    self.connected = True
                    self.last_error = None
                    self._persist_state(connected=True, missing=False, last_ws_at=_now_iso())
                    logger.info("[%s/%s] WS 已连接", self.market, self.interval)
                    backoff = WS_BASE_BACKOFF

                    # 重连后立即补齐断线期间缺失
                    try:
                        await self._gap_fill()
                    except MarketProviderError as exc:
                        logger.warning("[%s/%s] 重连补缺失败: %s", self.market, self.interval, exc)

                    await self._ws_receive(ws)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.connected = False
                self.last_error = f"ws: {exc}"
                self.reconnects += 1
                logger.warning(
                    "[%s/%s] WS 断开（%s），%.1fs 后重连（第 %d 次）",
                    self.market, self.interval, exc, backoff, self.reconnects,
                )
                self._persist_state(connected=False, missing=True)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                    return
                except asyncio.TimeoutError:
                    pass
                backoff = min(WS_MAX_BACKOFF, backoff * 2)

        self.connected = False

    async def _ws_receive(self, ws) -> None:
        while not self._stop.is_set():
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=60)
            except asyncio.TimeoutError:
                # 60s 没有任何消息：视为连接异常，触发重连
                raise ConnectionError("WS 60s 无消息")
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", "replace")
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if payload.get("e") != "kline":
                continue
            kline = _parse_ws_kline(self.market, self.interval, self.provider.name, payload)
            if kline is None:
                continue
            try:
                self.kline_dao.upsert_many([kline])
            except Exception as exc:  # noqa: BLE001
                logger.warning("[%s/%s] 写入 WS K 线失败: %s", self.market, self.interval, exc)
                continue
            self._persist_state(
                connected=True,
                missing=False,
                last_ws_at=_now_iso(),
                last_kline_open_time=kline.open_time,
            )
            self._publish_kline(kline)
            if kline.is_closed:
                # 收盘后再做一次 REST 校正，确保与官方一致
                try:
                    await self._correct_last_closed(kline)
                except MarketProviderError as exc:
                    logger.warning("[%s/%s] 收盘校正失败: %s", self.market, self.interval, exc)

    async def _correct_last_closed(self, kline: Kline) -> None:
        rows = await self.provider.fetch_klines(
            self.interval, limit=3, end_time=kline.close_time,
        )
        if rows:
            self.kline_dao.upsert_many(rows)
            self._publish_kline(rows[-1])

    # ---------------------------------------------------------------- state

    def _persist_state(
        self,
        *,
        connected: bool,
        missing: bool,
        last_ws_at: str | None = None,
        last_rest_at: str | None = None,
        last_kline_open_time: int | None = None,
    ) -> None:
        try:
            self.state_dao.upsert(
                self.market,
                self.interval,
                connected=connected,
                source=self.provider.name,
                last_ws_at=last_ws_at,
                last_rest_at=last_rest_at,
                last_kline_open_time=last_kline_open_time,
                last_error=self.last_error,
                missing=missing,
                reconnects=self.reconnects,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[%s/%s] 状态落库失败: %s", self.market, self.interval, exc)

    def snapshot(self) -> dict[str, Any]:
        return {
            "market": self.market,
            "interval": self.interval,
            "connected": self.connected,
            "reconnects": self.reconnects,
            "last_error": self.last_error,
            "source": self.provider.name,
        }


class MarketService:
    """持有全部通道，供 API 与生命周期管理调用。"""

    def __init__(self, database: Database) -> None:
        self._db = database
        self.kline_dao = KlineDao(database)
        self.state_dao = ChannelStateDao(database)
        self._channels: dict[tuple[str, str], MarketChannel] = {}
        self._providers: list[MarketProvider] = []
        self._subscribers: dict[tuple[str, str], set[asyncio.Queue]] = {}
        self._started = False

    def _build(self) -> None:
        from app.providers.market.binance_futures import BinanceFuturesProvider
        from app.providers.market.binance_spot import BinanceSpotProvider

        spot = BinanceSpotProvider()
        fut = BinanceFuturesProvider()
        self._providers = [spot, fut]
        for provider in self._providers:
            for interval in INTERVALS:
                ch = MarketChannel(
                    provider=provider,
                    kline_dao=self.kline_dao,
                    state_dao=self.state_dao,
                    interval=interval,
                    on_kline=self.publish_kline,
                )
                self._channels[(provider.market, interval)] = ch

    async def start(self) -> None:
        if self._started:
            return
        self._build()
        # 测试或纯离线场景可设置 MARKET_DISABLE_LIVE=1，只建通道对象不连网。
        if os.getenv("MARKET_DISABLE_LIVE") == "1":
            self._started = True
            logger.info("MarketService 启动（禁用真实采集）：%d 个通道", len(self._channels))
            return
        for ch in self._channels.values():
            ch.start()
        self._started = True
        logger.info("MarketService 启动：%d 个通道", len(self._channels))

    async def stop(self) -> None:
        if not self._started:
            return
        for ch in self._channels.values():
            await ch.stop()
        for p in self._providers:
            try:
                await p.aclose()
            except Exception:  # noqa: BLE001
                pass
        self._channels.clear()
        self._providers.clear()
        self._subscribers.clear()
        self._started = False
        logger.info("MarketService 已停止")

    # ------------------------------------------------------------ WebSocket

    def subscribe_klines(self, market: str, interval: str) -> asyncio.Queue:
        """注册一个指定市场/周期的前端订阅队列。"""
        key = (market, interval)
        queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._subscribers.setdefault(key, set()).add(queue)
        return queue

    def unsubscribe_klines(
        self, market: str, interval: str, queue: asyncio.Queue
    ) -> None:
        key = (market, interval)
        subscribers = self._subscribers.get(key)
        if not subscribers:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(key, None)

    def publish_kline(self, kline: Kline) -> None:
        """把新 K 线推送给订阅相同市场/周期的前端连接。"""
        subscribers = self._subscribers.get((kline.market, kline.interval), ())
        if not subscribers:
            return
        message = {
            "type": "kline",
            "market": kline.market,
            "interval": kline.interval,
            "published_at": _now_iso(),
            "kline": kline.as_dict(),
        }
        for queue in tuple(subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                logger.warning("前端 K 线订阅队列已满：%s/%s", kline.market, kline.interval)

    # --------------------------------------------------------------- queries

    def query_klines(
        self,
        market: str,
        interval: str,
        *,
        limit: int,
        end_time: int | None = None,
    ) -> list[Kline]:
        return self.kline_dao.query(
            market, SYMBOL, interval, limit=limit, end_time=end_time,
        )

    def channels_snapshot(self) -> list[dict[str, Any]]:
        states = {(s["market"], s["interval"]): s for s in self.state_dao.all()}
        out: list[dict[str, Any]] = []
        for (market, interval) in sorted(self._channels):
            ch = self._channels[(market, interval)]
            base = ch.snapshot()
            st = states.get((market, interval)) or {}
            base.update({
                "missing": st.get("missing", True),
                "last_ws_at": st.get("last_ws_at"),
                "last_rest_at": st.get("last_rest_at"),
                "last_kline_open_time": st.get("last_kline_open_time"),
                "last_error": st.get("last_error") or base.get("last_error"),
            })
            out.append(base)
        return out
