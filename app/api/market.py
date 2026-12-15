"""行情 API：K 线查询与采集状态。只做参数校验与调用编排。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.models.entities import INTERVALS, MARKETS, SYMBOL
from app.services.market_service import MarketService

router = APIRouter(prefix="/api/market", tags=["market"])


def get_service() -> MarketService:
    from app.main import market_service  # 延迟导入，避免循环
    return market_service


def get_derivative_service():
    from app.main import derivative_service  # 延迟导入，避免循环
    return derivative_service


@router.get("/symbols")
def list_symbols() -> dict:
    return {"symbol": SYMBOL, "markets": list(MARKETS), "intervals": list(INTERVALS)}


@router.get("/klines")
def get_klines(
    market: str = Query(..., description="spot 或 futures"),
    interval: str = Query(..., description="15m / 1h / 4h / 1d"),
    limit: int = Query(300, ge=1, le=1000),
    end_time: int | None = Query(None, description="毫秒 epoch，可选"),
) -> dict:
    if market not in MARKETS:
        raise HTTPException(status_code=400, detail=f"market 必须是 {list(MARKETS)}")
    if interval not in INTERVALS:
        raise HTTPException(status_code=400, detail=f"interval 必须是 {list(INTERVALS)}")

    svc = get_service()
    klines = svc.query_klines(market, interval, limit=limit, end_time=end_time)
    state = None
    for ch in svc.channels_snapshot():
        if ch["market"] == market and ch["interval"] == interval:
            state = ch
            break

    # 数据缺失判定：无数据，或通道明确 missing
    missing = not klines or bool(state and state.get("missing"))
    return {
        "market": market,
        "symbol": SYMBOL,
        "interval": interval,
        "count": len(klines),
        "missing": missing,
        "source": (state or {}).get("source") or (klines[-1].source if klines else None),
        "last_ws_at": (state or {}).get("last_ws_at"),
        "last_rest_at": (state or {}).get("last_rest_at"),
        "last_error": (state or {}).get("last_error"),
        "klines": [
            {
                "open_time": k.open_time,
                "close_time": k.close_time,
                "open": k.open,
                "high": k.high,
                "low": k.low,
                "close": k.close,
                "volume": k.volume,
                "is_closed": k.is_closed,
                "source": k.source,
            }
            for k in klines
        ],
    }


@router.get("/status")
def get_status() -> dict:
    svc = get_service()
    channels = svc.channels_snapshot()
    any_missing = any(c.get("missing") for c in channels)
    return {
        "ok": not any_missing,
        "symbol": SYMBOL,
        "channels": channels,
    }


@router.get("/indicators")
def get_indicators(
    market: str = Query(..., description="spot 或 futures"),
    interval: str = Query(..., description="15m / 1h / 4h / 1d"),
    limit: int = Query(300, ge=1, le=1000),
) -> dict:
    """技术指标序列：RSI(6/14/24)、MACD、OBV、量均、K 线级 CVD。

    只读取已存储的 K 线，不触发新的采集；数据不足的点返回 null，不伪造。
    """
    if market not in MARKETS:
        raise HTTPException(status_code=400, detail=f"market 必须是 {list(MARKETS)}")
    if interval not in INTERVALS:
        raise HTTPException(status_code=400, detail=f"interval 必须是 {list(INTERVALS)}")

    from app.services.indicator_service import compute_indicators, compute_summary

    svc = get_service()
    # 多取预热根数，保证返回窗口内指标完整
    klines = svc.query_klines(market, interval, limit=min(1000, limit + 64))
    points = compute_indicators(klines)
    points = points[-limit:]
    summary = compute_summary(points)
    return {
        "market": market,
        "symbol": SYMBOL,
        "interval": interval,
        "missing": not klines,
        "status": summary["status"],
        "warmup_bars": summary["warmup_bars"],
        "latest": summary["latest"],
        "precision": "kline",
        "points": [p.as_dict() for p in points],
    }


@router.get("/divergences")
def get_divergences(
    market: str = Query(..., description="spot 或 futures"),
    interval: str = Query(..., description="15m / 1h / 4h / 1d"),
    limit: int = Query(300, ge=1, le=1000),
) -> dict:
    """价格与 RSI / MACD / OBV / CVD 的顶底背离。

    只读取已存储的 K 线计算；信号为形态类"潜在信号"，不构成交易建议。
    pending 表示第二拐点已确认但价格尚未确认，confirmed 表示已被后续价格确认。
    """
    if market not in MARKETS:
        raise HTTPException(status_code=400, detail=f"market 必须是 {list(MARKETS)}")
    if interval not in INTERVALS:
        raise HTTPException(status_code=400, detail=f"interval 必须是 {list(INTERVALS)}")

    from app.services.divergence_service import detect_divergences
    from app.services.indicator_service import compute_indicators

    svc = get_service()
    klines = svc.query_klines(market, interval, limit=min(1000, limit + 64))
    points = compute_indicators(klines)
    signals = detect_divergences(
        klines, points, market=market, symbol=SYMBOL, interval=interval,
    )
    # 只返回窗口内的信号（p2 落在本次查询区间内）
    if klines:
        earliest = klines[0].open_time
        signals = [s for s in signals if s.p2_time >= earliest]

    counts = {"pending": 0, "confirmed": 0}
    for s in signals:
        counts[s.status] = counts.get(s.status, 0) + 1

    return {
        "market": market,
        "symbol": SYMBOL,
        "interval": interval,
        "missing": not klines,
        "count": len(signals),
        "status_counts": counts,
        "note": "背离为形态类潜在信号，不构成确定性多空结论，也不构成交易建议。",
        "signals": [s.as_dict() for s in signals],
    }


@router.get("/derivatives")
def get_derivatives() -> dict:
    """衍生品快照：OI / Funding Rate / 三种多空比。

    各 metric 独立状态，互不影响；单 metric 失败时 missing=true 并保留
    上次成功时间，不伪造数据。
    """
    svc = get_derivative_service()
    return svc.snapshot()


@router.get("/analysis")
def get_analysis(
    market: str = Query(..., description="spot 或 futures"),
    interval: str = Query(..., description="15m / 1h / 4h / 1d"),
    limit: int = Query(300, ge=1, le=1000),
) -> dict:
    """市场综合分析（M4，纯规则，不依赖 AI）。

    只读取已存储的行情/指标/背离/衍生品数据，不写库、不联网、不调用 AI。
    输出 8 要素 + 四类结论，区分客观数据与推断，保留缺失原因，支撑阻力与失效条件均有数值依据。
    现货分析不传衍生品快照（现货与永续数据严格隔离）。
    """
    if market not in MARKETS:
        raise HTTPException(status_code=400, detail=f"market 必须是 {list(MARKETS)}")
    if interval not in INTERVALS:
        raise HTTPException(status_code=400, detail=f"interval 必须是 {list(INTERVALS)}")

    from app.services.analysis_service import analyze
    from app.services.divergence_service import detect_divergences
    from app.services.indicator_service import compute_indicators

    svc = get_service()
    # 多取预热根数，保证指标与背离窗口完整
    klines = svc.query_klines(market, interval, limit=min(1000, limit + 64))
    points = compute_indicators(klines)
    divergences = detect_divergences(
        klines, points, market=market, symbol=SYMBOL, interval=interval,
    )
    if klines:
        earliest = klines[0].open_time
        divergences = [s for s in divergences if s.p2_time >= earliest]

    # 现货与永续严格隔离：仅永续市场读取衍生品快照
    derivatives = None
    if market == "futures":
        try:
            derivatives = get_derivative_service().snapshot()
        except Exception:  # noqa: BLE001
            derivatives = None

    return analyze(
        market=market, symbol=SYMBOL, interval=interval,
        klines=klines, points=points, divergences=divergences,
        derivatives=derivatives,
    )