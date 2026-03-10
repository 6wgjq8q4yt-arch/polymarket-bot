"""
Binance Spot signals — whale trade detection and volume anomaly.

Sources (no API key required):
  WebSocket: wss://stream.binance.com:9443/ws/btcusdt@aggTrade
  REST: GET https://api.binance.com/api/v3/klines

Whale trade logic:
  A single aggTrade with qty > 20 BTC (~$1.4M at $70k) = whale move.
  Accumulate over 10-min rolling window:
    net_whale_flow = sum(buy_qty) - sum(sell_qty) for trades > 20 BTC
    > +50 BTC net  → bullish
    < -50 BTC net  → bearish

Volume spike logic (REST klines):
  volume_ratio = current_1m_volume / mean_60m_volume
  > 3.0 → spike → watch for directional move (direction from price delta)
"""

import asyncio
import json
import time
from collections import deque
from typing import TYPE_CHECKING, Deque, Tuple, Optional

import aiohttp
import websockets
from websockets.exceptions import ConnectionClosed

from signals.base_signal import SignalUpdate
from utils.logger import get_logger

if TYPE_CHECKING:
    from signals.signal_aggregator import SignalAggregator

log = get_logger("binance_spot")

WS_AGG_TRADE = "wss://stream.binance.com:9443/ws/btcusdt@aggTrade"
KLINES_URL = "https://api.binance.com/api/v3/klines"
RECONNECT_DELAY_SECONDS = 5
WINDOW_SECONDS = 600        # 10-min rolling window for whale trades
WHALE_THRESHOLD_BTC = 20.0  # minimum BTC per trade to count as whale
NET_BULLISH_THRESHOLD_BTC = 50.0
NET_BEARISH_THRESHOLD_BTC = -50.0
VOLUME_SPIKE_RATIO = 3.0
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)


class WhaleTradeTracker:
    """Rolling-window tracker for large BTC trades."""

    def __init__(self, window_seconds: int = WINDOW_SECONDS):
        self.window = window_seconds
        # Each entry: (timestamp, qty_btc, is_buy)
        self._trades: Deque[Tuple[float, float, bool]] = deque()

    def add_trade(self, qty_btc: float, is_buy: bool) -> None:
        if qty_btc < WHALE_THRESHOLD_BTC:
            return
        now = time.time()
        self._trades.append((now, qty_btc, is_buy))
        self._cleanup(now)

    def _cleanup(self, now: float) -> None:
        cutoff = now - self.window
        while self._trades and self._trades[0][0] < cutoff:
            self._trades.popleft()

    @property
    def net_flow_btc(self) -> float:
        now = time.time()
        self._cleanup(now)
        return sum(q if buy else -q for _, q, buy in self._trades)

    def get_signal(self) -> SignalUpdate:
        net = self.net_flow_btc
        if net >= NET_BULLISH_THRESHOLD_BTC:
            confidence = min(net / 150.0, 1.0)
            return SignalUpdate(
                direction=1,
                confidence=confidence,
                source="whale_trades",
                meta={"net_whale_flow_btc": round(net, 2)},
            )
        if net <= NET_BEARISH_THRESHOLD_BTC:
            confidence = min(abs(net) / 150.0, 1.0)
            return SignalUpdate(
                direction=-1,
                confidence=confidence,
                source="whale_trades",
                meta={"net_whale_flow_btc": round(net, 2)},
            )
        return SignalUpdate(
            direction=0,
            confidence=0.0,
            source="whale_trades",
            meta={"net_whale_flow_btc": round(net, 2)},
        )


async def _get_volume_signal(session: aiohttp.ClientSession) -> Optional[SignalUpdate]:
    """
    Fetches last 60 1m klines and checks for a volume spike on the latest candle.
    Direction is inferred from the latest candle's price change.
    """
    try:
        async with session.get(
            KLINES_URL,
            params={"symbol": "BTCUSDT", "interval": "1m", "limit": "61"},
            timeout=REQUEST_TIMEOUT,
        ) as resp:
            if resp.status != 200:
                return None
            klines = await resp.json()
    except Exception as exc:
        log.warning("klines_request_error", error=str(exc))
        return None

    if not klines or len(klines) < 2:
        return None

    try:
        # klines format: [open_time, open, high, low, close, volume, ...]
        recent = klines[-1]
        historical = klines[:-1]

        current_vol = float(recent[5])
        avg_vol = sum(float(k[5]) for k in historical) / len(historical)

        if avg_vol == 0:
            return None

        ratio = current_vol / avg_vol
        if ratio < VOLUME_SPIKE_RATIO:
            return None

        # Infer direction from the current candle price movement
        open_price = float(recent[1])
        close_price = float(recent[4])
        direction = 1 if close_price > open_price else -1
        confidence = min((ratio - VOLUME_SPIKE_RATIO) / 3.0, 1.0)

        log.info(
            "volume_spike_detected",
            ratio=round(ratio, 2),
            direction=direction,
            confidence=round(confidence, 3),
        )
        return SignalUpdate(
            direction=direction,
            confidence=confidence,
            source="volume_spike",
            meta={"volume_ratio": round(ratio, 2)},
        )
    except (IndexError, ValueError, TypeError) as exc:
        log.warning("klines_parse_error", error=str(exc))
        return None


async def stream_whale_trades(aggregator: "SignalAggregator") -> None:
    """
    Persistent WebSocket stream for aggTrade events.
    Emits whale_trades signals and periodically checks volume spikes via REST.
    """
    tracker = WhaleTradeTracker()
    delay = RECONNECT_DELAY_SECONDS
    last_volume_check = 0.0
    log.info("whale_trade_stream_starting", url=WS_AGG_TRADE)

    async with aiohttp.ClientSession() as http_session:
        while True:
            try:
                async with websockets.connect(
                    WS_AGG_TRADE,
                    ping_interval=20,
                    ping_timeout=30,
                    close_timeout=10,
                ) as ws:
                    delay = RECONNECT_DELAY_SECONDS
                    log.info("whale_trade_stream_connected")

                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                            qty_btc = float(msg.get("q", 0))
                            is_maker = bool(msg.get("m", False))
                            # m=True → the maker is the buyer (trade is a SELL)
                            is_buy = not is_maker

                            if qty_btc >= WHALE_THRESHOLD_BTC:
                                tracker.add_trade(qty_btc, is_buy)
                                signal = tracker.get_signal()
                                aggregator.update(signal)
                                log.info(
                                    "whale_trade",
                                    qty_btc=qty_btc,
                                    is_buy=is_buy,
                                    net_flow_btc=round(tracker.net_flow_btc, 2),
                                )

                            # Check volume spike every 60 seconds
                            now = time.time()
                            if now - last_volume_check >= 60:
                                last_volume_check = now
                                vol_signal = await _get_volume_signal(http_session)
                                if vol_signal:
                                    aggregator.update(vol_signal)

                        except (json.JSONDecodeError, KeyError, ValueError) as exc:
                            log.warning("agg_trade_parse_error", error=str(exc))

            except ConnectionClosed as exc:
                log.warning("whale_trade_ws_disconnected", code=exc.code, reason=exc.reason)
            except Exception as exc:
                log.error("whale_trade_ws_error", error=str(exc))

            log.info("whale_trade_stream_reconnecting", delay_seconds=delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
