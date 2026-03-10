"""
BGeometrics free on-chain API — no API key required.
Polled every 15 minutes (data is less real-time than Binance feeds).

Endpoints:
  GET https://bgeometrics.com/api/bitcoin/sopr/?interval=1h
  GET https://bgeometrics.com/api/bitcoin/exchanges/netflow/?interval=1d
  GET https://bgeometrics.com/api/bitcoin/exchanges/reserve/
  GET https://bgeometrics.com/api/bitcoin/mvrv_zscore/

Fallback strategy:
  If BGeometrics is unreachable, the module emits no signals (direction=0).
  The aggregator handles a reduced signal_count gracefully — the bot
  continues trading on Binance-only signals (min 2 sources still required).
"""

import asyncio
import time
from typing import Optional, TYPE_CHECKING

import aiohttp

from signals.base_signal import SignalUpdate
from utils.logger import get_logger

if TYPE_CHECKING:
    from signals.signal_aggregator import SignalAggregator

log = get_logger("bgeometrics")

BGEOMETRICS_BASE = "https://bgeometrics.com/api"
POLL_INTERVAL_SECONDS = 900  # 15 minutes
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15)

# State for computing reserve delta
_last_reserve_btc: Optional[float] = None
_last_reserve_ts: Optional[float] = None


async def _get(session: aiohttp.ClientSession, url: str, params: dict = None) -> Optional[dict | list]:
    try:
        async with session.get(url, params=params or {}, timeout=REQUEST_TIMEOUT) as resp:
            if resp.status != 200:
                log.warning("bgeometrics_http_error", status=resp.status, url=url)
                return None
            return await resp.json(content_type=None)
    except asyncio.TimeoutError:
        log.warning("bgeometrics_timeout", url=url)
        return None
    except Exception as exc:
        log.warning("bgeometrics_request_error", url=url, error=str(exc))
        return None


def _extract_latest_value(data, value_key: str = "value") -> Optional[float]:
    """
    BGeometrics API returns either a list of {timestamp, value} dicts
    or a single {value} dict. Extract the most recent value.
    """
    if data is None:
        return None
    if isinstance(data, list) and len(data) > 0:
        try:
            return float(data[-1].get(value_key, data[-1].get("v", 0)))
        except (TypeError, ValueError):
            return None
    if isinstance(data, dict):
        try:
            return float(data.get(value_key, data.get("v", 0)))
        except (TypeError, ValueError):
            return None
    return None


async def get_sopr(session: aiohttp.ClientSession) -> Optional[SignalUpdate]:
    """
    SOPR = Spent Output Profit Ratio
    < 0.98 → capitulation (holders selling at a loss) → bullish contrarian
    > 1.05 → distribution (holders taking profits)    → bearish
    """
    data = await _get(
        session,
        f"{BGEOMETRICS_BASE}/bitcoin/sopr/",
        {"interval": "1h"},
    )
    sopr = _extract_latest_value(data)
    if sopr is None:
        log.debug("sopr_data_unavailable")
        return None

    if sopr < 0.98:
        confidence = min((0.98 - sopr) / 0.05, 1.0)
        direction = 1
    elif sopr > 1.05:
        confidence = min((sopr - 1.05) / 0.05, 1.0)
        direction = -1
    else:
        direction = 0
        confidence = 0.0

    log.debug("sopr_signal", sopr=round(sopr, 4), direction=direction)
    return SignalUpdate(
        direction=direction,
        confidence=confidence,
        source="sopr",
        meta={"sopr": round(sopr, 4)},
    )


async def get_exchange_netflow(session: aiohttp.ClientSession) -> Optional[SignalUpdate]:
    """
    Exchange net flow BTC (positive = inflow to exchanges = selling pressure).
    High inflow (> 7d average * 1.5) → bearish
    Strong outflow (negative)         → bullish
    """
    data = await _get(
        session,
        f"{BGEOMETRICS_BASE}/bitcoin/exchanges/netflow/",
        {"interval": "1d"},
    )
    if not isinstance(data, list) or len(data) < 8:
        log.debug("exchange_netflow_insufficient_data")
        return None

    try:
        values = [float(d.get("value", d.get("v", 0))) for d in data[-8:]]
        current = values[-1]
        avg_7d = sum(values[:-1]) / 7 if len(values) >= 8 else current
    except (TypeError, ValueError) as exc:
        log.warning("exchange_netflow_parse_error", error=str(exc))
        return None

    if avg_7d == 0:
        return None

    if current > 0 and current > avg_7d * 1.5:
        confidence = min((current / avg_7d - 1.5) / 1.0, 1.0)
        direction = -1
    elif current < 0 and abs(current) > abs(avg_7d) * 1.5:
        confidence = min((abs(current) / max(abs(avg_7d), 1) - 1.5) / 1.0, 1.0)
        direction = 1
    else:
        direction = 0
        confidence = 0.0

    log.debug("exchange_netflow_signal", current=round(current, 2), direction=direction)
    return SignalUpdate(
        direction=direction,
        confidence=confidence,
        source="exchange_netflow",
        meta={"netflow_btc": round(current, 2), "avg_7d": round(avg_7d, 2)},
    )


async def get_exchange_reserve(session: aiohttp.ClientSession) -> Optional[SignalUpdate]:
    """
    Total BTC held on exchanges.
    Delta < -0.5% in 24h → bullish (BTC leaving exchanges)
    Delta > +0.5% in 24h → bearish (BTC entering exchanges)
    """
    global _last_reserve_btc, _last_reserve_ts

    data = await _get(session, f"{BGEOMETRICS_BASE}/bitcoin/exchanges/reserve/")
    reserve = _extract_latest_value(data)
    if reserve is None:
        log.debug("exchange_reserve_data_unavailable")
        return None

    now = time.time()
    if _last_reserve_btc is None or _last_reserve_ts is None:
        _last_reserve_btc = reserve
        _last_reserve_ts = now
        return None  # Need a previous value to compute delta

    # Only compute delta once we have data at least ~1h apart
    time_elapsed_h = (now - _last_reserve_ts) / 3600
    if time_elapsed_h < 0.5:
        return None

    delta_pct = (reserve - _last_reserve_btc) / _last_reserve_btc * 100
    _last_reserve_btc = reserve
    _last_reserve_ts = now

    if delta_pct < -0.5:
        confidence = min(abs(delta_pct) / 2.0, 1.0)
        direction = 1
    elif delta_pct > 0.5:
        confidence = min(delta_pct / 2.0, 1.0)
        direction = -1
    else:
        direction = 0
        confidence = 0.0

    log.debug("exchange_reserve_signal", delta_pct=round(delta_pct, 3), direction=direction)
    return SignalUpdate(
        direction=direction,
        confidence=confidence,
        source="exchange_reserve",
        meta={"reserve_btc": round(reserve), "delta_pct": round(delta_pct, 3)},
    )


async def poll_loop(aggregator: "SignalAggregator") -> None:
    """Main polling loop for BGeometrics — runs forever, polls every 15 minutes."""
    log.info("bgeometrics_poll_loop_started", interval_seconds=POLL_INTERVAL_SECONDS)

    async with aiohttp.ClientSession() as session:
        while True:
            try:
                signals = await asyncio.gather(
                    get_sopr(session),
                    get_exchange_netflow(session),
                    get_exchange_reserve(session),
                    return_exceptions=True,
                )
                for sig in signals:
                    if isinstance(sig, SignalUpdate):
                        aggregator.update(sig)
                    elif isinstance(sig, Exception):
                        log.warning("bgeometrics_task_error", error=str(sig))
            except Exception as exc:
                log.error("bgeometrics_poll_error", error=str(exc))
                # Graceful degradation: log and continue — bot keeps running on Binance signals

            await asyncio.sleep(POLL_INTERVAL_SECONDS)
