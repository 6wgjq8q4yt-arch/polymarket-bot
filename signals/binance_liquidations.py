"""
Binance Futures liquidation stream — WebSocket forceOrder.
wss://fstream.binance.com/ws/btcusdt@forceOrder

Message structure:
{
  "e": "forceOrder",
  "E": 1568014460893,
  "o": {
    "s": "BTCUSDT",
    "S": "SELL",   # SELL = long liquidated (bullish contrarian)
    "q": "0.014",  # quantity BTC
    "p": "9910",   # price
    ...
  }
}

Logic:
  - Accumulate SELL liquidations (longs) in a 5-min rolling window
  - Accumulate BUY liquidations (shorts) in a 5-min rolling window
  - > $50M longs liquidated → bullish contrarian (capitulation)
  - > $30M shorts liquidated → bearish (squeeze over)
"""

import asyncio
import json
import time
from collections import deque
from typing import TYPE_CHECKING, Deque, Tuple

import websockets
from websockets.exceptions import ConnectionClosed

from signals.base_signal import SignalUpdate
from utils.logger import get_logger

if TYPE_CHECKING:
    from signals.signal_aggregator import SignalAggregator

log = get_logger("binance_liquidations")

WS_URL = "wss://fstream.binance.com/ws/btcusdt@forceOrder"
RECONNECT_DELAY_SECONDS = 5
WINDOW_SECONDS = 300  # 5-minute rolling window
LONG_LIQ_THRESHOLD_USD = 50_000_000   # $50M
SHORT_LIQ_THRESHOLD_USD = 30_000_000  # $30M


class LiquidationTracker:
    """Rolling-window accumulator for BTC liquidation events."""

    def __init__(self, window_seconds: int = WINDOW_SECONDS):
        self.window = window_seconds
        # Each entry: (unix_timestamp, usd_value)
        self.long_liquidations: Deque[Tuple[float, float]] = deque()
        self.short_liquidations: Deque[Tuple[float, float]] = deque()

    def add_liquidation(self, side: str, quantity: float, price: float) -> None:
        usd_value = quantity * price
        now = time.time()
        if side == "SELL":          # SELL order = long position was liquidated
            self.long_liquidations.append((now, usd_value))
        else:                       # BUY order = short position was liquidated
            self.short_liquidations.append((now, usd_value))
        self._cleanup_old(now)

    def _cleanup_old(self, now: float) -> None:
        cutoff = now - self.window
        while self.long_liquidations and self.long_liquidations[0][0] < cutoff:
            self.long_liquidations.popleft()
        while self.short_liquidations and self.short_liquidations[0][0] < cutoff:
            self.short_liquidations.popleft()

    @property
    def long_liq_usd(self) -> float:
        now = time.time()
        self._cleanup_old(now)
        return sum(v for _, v in self.long_liquidations)

    @property
    def short_liq_usd(self) -> float:
        now = time.time()
        self._cleanup_old(now)
        return sum(v for _, v in self.short_liquidations)

    def get_signal(self) -> SignalUpdate:
        """
        Returns the current liquidation signal.
        Bullish contrarian (longs wiped out) takes priority over bearish.
        """
        long_usd = self.long_liq_usd
        short_usd = self.short_liq_usd

        if long_usd > LONG_LIQ_THRESHOLD_USD:
            confidence = min(long_usd / (LONG_LIQ_THRESHOLD_USD * 2), 1.0)
            return SignalUpdate(
                direction=1,
                confidence=confidence,
                source="liquidations",
                meta={
                    "long_liq_usd": round(long_usd),
                    "short_liq_usd": round(short_usd),
                },
            )
        if short_usd > SHORT_LIQ_THRESHOLD_USD:
            confidence = min(short_usd / (SHORT_LIQ_THRESHOLD_USD * 2), 1.0)
            return SignalUpdate(
                direction=-1,
                confidence=confidence,
                source="liquidations",
                meta={
                    "long_liq_usd": round(long_usd),
                    "short_liq_usd": round(short_usd),
                },
            )

        return SignalUpdate(
            direction=0,
            confidence=0.0,
            source="liquidations",
            meta={
                "long_liq_usd": round(long_usd),
                "short_liq_usd": round(short_usd),
            },
        )


async def stream(aggregator: "SignalAggregator") -> None:
    """
    Persistent WebSocket stream for force-order liquidation events.
    Reconnects automatically on disconnect with exponential backoff.
    """
    tracker = LiquidationTracker()
    delay = RECONNECT_DELAY_SECONDS
    log.info("liquidation_stream_starting", url=WS_URL)

    while True:
        try:
            async with websockets.connect(
                WS_URL,
                ping_interval=20,
                ping_timeout=30,
                close_timeout=10,
            ) as ws:
                delay = RECONNECT_DELAY_SECONDS  # reset on successful connect
                log.info("liquidation_stream_connected")

                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                        order = msg.get("o", {})
                        side = order.get("S", "")
                        quantity = float(order.get("q", 0))
                        price = float(order.get("p", 0))

                        if quantity > 0 and price > 0 and side in ("BUY", "SELL"):
                            tracker.add_liquidation(side, quantity, price)
                            signal = tracker.get_signal()
                            aggregator.update(signal)

                            if signal.direction != 0:
                                log.info(
                                    "liquidation_event",
                                    side=side,
                                    qty=quantity,
                                    price=price,
                                    usd=round(quantity * price),
                                    signal_direction=signal.direction,
                                    signal_confidence=round(signal.confidence, 3),
                                )
                    except (json.JSONDecodeError, KeyError, ValueError) as exc:
                        log.warning("liquidation_parse_error", error=str(exc))

        except ConnectionClosed as exc:
            log.warning("liquidation_ws_disconnected", code=exc.code, reason=exc.reason)
        except Exception as exc:
            log.error("liquidation_ws_error", error=str(exc))

        log.info("liquidation_stream_reconnecting", delay_seconds=delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)  # exponential backoff, cap at 60s
