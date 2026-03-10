"""
Binance Futures public REST endpoints — no API key required.
Polled every 30 seconds.

Endpoints:
  GET https://fapi.binance.com/fapi/v1/fundingRate
  GET https://fapi.binance.com/fapi/v1/openInterest
  GET https://fapi.binance.com/futures/data/openInterestHist
  GET https://fapi.binance.com/futures/data/globalLongShortAccountRatio
  GET https://fapi.binance.com/futures/data/topLongShortAccountRatio
"""

import asyncio
from typing import Optional, TYPE_CHECKING

import aiohttp

from signals.base_signal import SignalUpdate
from utils.logger import get_logger

if TYPE_CHECKING:
    from signals.signal_aggregator import SignalAggregator

log = get_logger("binance_futures")

BINANCE_FUTURES = "https://fapi.binance.com"
POLL_INTERVAL_SECONDS = 30
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)


async def _get(session: aiohttp.ClientSession, url: str, params: dict) -> Optional[dict | list]:
    try:
        async with session.get(url, params=params, timeout=REQUEST_TIMEOUT) as resp:
            if resp.status != 200:
                log.warning("binance_futures_http_error", status=resp.status, url=url)
                return None
            return await resp.json()
    except asyncio.TimeoutError:
        log.warning("binance_futures_timeout", url=url)
        return None
    except Exception as exc:
        log.warning("binance_futures_request_error", url=url, error=str(exc))
        return None


async def get_funding_rate(session: aiohttp.ClientSession) -> Optional[SignalUpdate]:
    """
    GET /fapi/v1/fundingRate?symbol=BTCUSDT&limit=1
    > +0.0001 (+0.01%) → market overbought, longs pay → bearish
    < -0.00005 (-0.005%) → market oversold, shorts pay → bullish
    """
    data = await _get(
        session,
        f"{BINANCE_FUTURES}/fapi/v1/fundingRate",
        {"symbol": "BTCUSDT", "limit": "1"},
    )
    if not data or not isinstance(data, list) or len(data) == 0:
        return None

    try:
        rate = float(data[0]["fundingRate"])
    except (KeyError, ValueError, TypeError) as exc:
        log.warning("funding_rate_parse_error", error=str(exc))
        return None

    if rate > 0.0001:
        # High positive funding → bearish
        confidence = min(abs(rate) / 0.0005, 1.0)
        direction = -1
    elif rate < -0.00005:
        # Negative funding → bullish
        confidence = min(abs(rate) / 0.0003, 1.0)
        direction = 1
    else:
        direction = 0
        confidence = 0.0

    log.debug("funding_rate_signal", rate=rate, direction=direction, confidence=confidence)
    return SignalUpdate(
        direction=direction,
        confidence=confidence,
        source="funding_rate",
        meta={"funding_rate": rate},
    )


async def get_open_interest_delta(session: aiohttp.ClientSession) -> Optional[SignalUpdate]:
    """
    Fetches OI history (1h interval, last 2 datapoints) and computes the delta %.
    delta > +5%  → potential long squeeze → bearish
    delta < -5%  → deleveraging → possible bounce → bearish-neutral
    """
    data = await _get(
        session,
        f"{BINANCE_FUTURES}/futures/data/openInterestHist",
        {"symbol": "BTCUSDT", "period": "1h", "limit": "2"},
    )
    if not data or not isinstance(data, list) or len(data) < 2:
        return None

    try:
        oi_old = float(data[0]["sumOpenInterest"])
        oi_new = float(data[1]["sumOpenInterest"])
    except (KeyError, ValueError, TypeError) as exc:
        log.warning("oi_parse_error", error=str(exc))
        return None

    if oi_old == 0:
        return None

    delta_pct = (oi_new - oi_old) / oi_old * 100

    if delta_pct > 5.0:
        confidence = min(delta_pct / 15.0, 1.0)
        direction = -1  # OI expanding rapidly → longs at risk
    elif delta_pct < -5.0:
        confidence = min(abs(delta_pct) / 15.0, 1.0)
        direction = 1   # OI contracting → deleveraging, potential bounce
    else:
        direction = 0
        confidence = 0.0

    log.debug("oi_delta_signal", delta_pct=delta_pct, direction=direction)
    return SignalUpdate(
        direction=direction,
        confidence=confidence,
        source="oi_delta",
        meta={"oi_delta_pct": round(delta_pct, 4)},
    )


async def get_long_short_ratio(session: aiohttp.ClientSession) -> Optional[SignalUpdate]:
    """
    GET /futures/data/globalLongShortAccountRatio
    > 1.8 → too many longs → bearish mean reversion likely
    < 0.7 → too many shorts → bullish
    """
    data = await _get(
        session,
        f"{BINANCE_FUTURES}/futures/data/globalLongShortAccountRatio",
        {"symbol": "BTCUSDT", "period": "1h", "limit": "1"},
    )
    if not data or not isinstance(data, list) or len(data) == 0:
        return None

    try:
        ratio = float(data[0]["longShortRatio"])
    except (KeyError, ValueError, TypeError) as exc:
        log.warning("ls_ratio_parse_error", error=str(exc))
        return None

    if ratio > 1.8:
        confidence = min((ratio - 1.8) / 0.8, 1.0)
        direction = -1
    elif ratio < 0.7:
        confidence = min((0.7 - ratio) / 0.4, 1.0)
        direction = 1
    else:
        direction = 0
        confidence = 0.0

    log.debug("ls_ratio_signal", ratio=ratio, direction=direction)
    return SignalUpdate(
        direction=direction,
        confidence=confidence,
        source="long_short_ratio",
        meta={"long_short_ratio": ratio},
    )


async def poll_loop(aggregator: "SignalAggregator") -> None:
    """Main polling loop — runs forever, updates the aggregator every 30 seconds."""
    log.info("binance_futures_poll_loop_started", interval_seconds=POLL_INTERVAL_SECONDS)

    async with aiohttp.ClientSession() as session:
        while True:
            try:
                signals = await asyncio.gather(
                    get_funding_rate(session),
                    get_open_interest_delta(session),
                    get_long_short_ratio(session),
                    return_exceptions=True,
                )
                for sig in signals:
                    if isinstance(sig, SignalUpdate):
                        aggregator.update(sig)
                    elif isinstance(sig, Exception):
                        log.warning("binance_futures_task_error", error=str(sig))
            except Exception as exc:
                log.error("binance_futures_poll_error", error=str(exc))

            await asyncio.sleep(POLL_INTERVAL_SECONDS)
