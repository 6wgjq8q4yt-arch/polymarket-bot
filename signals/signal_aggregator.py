"""
Signal aggregator — combines all source signals into a single CompositeSignal.

Weights (sum = 1.0):
  liquidations     0.30  — most immediate and reliable
  whale_trades     0.25  — direct large-flow intention
  funding_rate     0.20  — derivatives sentiment
  long_short_ratio 0.10  — aggregate positioning
  oi_delta         0.10  — market expansion / contraction
  sopr             0.05  — macro on-chain (slow, confirmatory)

Aggregation rules:
  1. Weighted score = sum(direction_i * confidence_i * weight_i)
  2. Final direction: score > 0.15 → bullish, < -0.15 → bearish, else neutral
  3. Final confidence = abs(score) normalised 0→1
  4. Minimum 2 converging sources to trade (signal_count >= 2)
  5. Signal expires after 20 minutes
  6. Exception: liquidations confidence > 0.8 → standalone signal allowed
"""

import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional

from signals.base_signal import SignalUpdate
from utils.logger import get_logger

log = get_logger("signal_aggregator")

WEIGHTS: Dict[str, float] = {
    "liquidations":     0.30,
    "whale_trades":     0.25,
    "funding_rate":     0.20,
    "long_short_ratio": 0.10,
    "oi_delta":         0.10,
    "sopr":             0.05,
}

# Sources not in WEIGHTS get a small default weight
DEFAULT_WEIGHT = 0.02

SCORE_BULLISH_THRESHOLD = 0.15
SCORE_BEARISH_THRESHOLD = -0.15
SIGNAL_TTL_SECONDS = 1200       # 20 minutes
STANDALONE_LIQ_CONFIDENCE = 0.8  # liquidations-only trade allowed above this


@dataclass
class CompositeSignal:
    direction: int       # -1 | 0 | +1
    confidence: float    # 0.0 → 1.0
    signal_count: int    # number of converging sources (direction ≠ 0 and same as final)
    breakdown: Dict[str, dict]  # per-source info
    timestamp: float = field(default_factory=time.time)

    def is_expired(self) -> bool:
        return (time.time() - self.timestamp) > SIGNAL_TTL_SECONDS

    def is_actionable(self) -> bool:
        """Returns True if this signal is strong enough to trigger a trade lookup."""
        if self.direction == 0:
            return False
        if self.confidence < 0.65:
            return False
        if self.signal_count >= 2:
            return True
        # Exception: single liquidation signal with very high confidence
        liq = self.breakdown.get("liquidations", {})
        if (
            liq.get("direction", 0) == self.direction
            and liq.get("confidence", 0) >= STANDALONE_LIQ_CONFIDENCE
        ):
            return True
        return False


_NEUTRAL = CompositeSignal(
    direction=0,
    confidence=0.0,
    signal_count=0,
    breakdown={},
)


class SignalAggregator:
    """
    Thread-safe store for the latest signal from each source.
    WebSocket callbacks and REST polling tasks all call `update()`.
    The decision loop calls `get_current_signal()`.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._latest: Dict[str, SignalUpdate] = {}

    def update(self, signal: SignalUpdate) -> None:
        with self._lock:
            self._latest[signal.source] = signal
            log.debug(
                "signal_updated",
                source=signal.source,
                direction=signal.direction,
                confidence=round(signal.confidence, 3),
            )

    def get_current_signal(self) -> CompositeSignal:
        """Compute and return the current composite signal."""
        with self._lock:
            active = {
                src: sig
                for src, sig in self._latest.items()
                if not sig.is_expired()
            }

        if not active:
            return _NEUTRAL

        weighted_score = 0.0
        breakdown: Dict[str, dict] = {}

        for src, sig in active.items():
            w = WEIGHTS.get(src, DEFAULT_WEIGHT)
            contribution = sig.direction * sig.confidence * w
            weighted_score += contribution
            breakdown[src] = {
                "direction": sig.direction,
                "confidence": round(sig.confidence, 3),
                "weight": w,
                "contribution": round(contribution, 4),
                "meta": sig.meta,
            }

        # Determine final direction
        if weighted_score > SCORE_BULLISH_THRESHOLD:
            final_direction = 1
        elif weighted_score < SCORE_BEARISH_THRESHOLD:
            final_direction = -1
        else:
            final_direction = 0

        # Count converging sources
        signal_count = sum(
            1 for src, sig in active.items()
            if sig.direction == final_direction and sig.direction != 0
        )

        # Normalize confidence: abs(score) / max_possible_score
        max_score = sum(WEIGHTS.get(src, DEFAULT_WEIGHT) for src in active)
        confidence = min(abs(weighted_score) / max_score if max_score > 0 else 0.0, 1.0)

        composite = CompositeSignal(
            direction=final_direction,
            confidence=round(confidence, 4),
            signal_count=signal_count,
            breakdown=breakdown,
        )

        log.debug(
            "composite_signal_computed",
            direction=final_direction,
            confidence=round(confidence, 3),
            signal_count=signal_count,
            weighted_score=round(weighted_score, 4),
            active_sources=list(active.keys()),
        )
        return composite

    def get_summary(self) -> dict:
        """Returns a lightweight dict for status reporting."""
        sig = self.get_current_signal()
        return {
            "direction": sig.direction,
            "confidence": sig.confidence,
            "signal_count": sig.signal_count,
            "actionable": sig.is_actionable(),
        }
