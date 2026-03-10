"""
Base types shared across signal modules.
"""

from dataclasses import dataclass, field
from typing import Optional
import time


@dataclass
class SignalUpdate:
    """
    A single raw signal contribution from one data source.

    direction : -1 (bearish) | 0 (neutral) | +1 (bullish)
    confidence: 0.0 → 1.0
    source    : human-readable name, e.g. "liquidations", "funding_rate"
    timestamp : unix epoch float
    meta      : optional extra data for logging/debugging
    """

    direction: int
    confidence: float
    source: str
    timestamp: float = field(default_factory=time.time)
    meta: dict = field(default_factory=dict)

    def is_expired(self, ttl_seconds: float = 1200.0) -> bool:
        """Returns True if the signal is older than ttl_seconds (default 20 min)."""
        return (time.time() - self.timestamp) > ttl_seconds

    def weighted_score(self, weight: float) -> float:
        """Returns the weighted contribution of this signal."""
        return self.direction * self.confidence * weight
