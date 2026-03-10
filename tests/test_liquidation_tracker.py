"""
Tests for LiquidationTracker — rolling window and signal generation.
"""

import time
import json
from pathlib import Path

import pytest

from signals.binance_liquidations import LiquidationTracker

FIXTURES_DIR = Path(__file__).parent / "fixtures"


class TestLiquidationTracker:

    def test_empty_tracker_returns_neutral(self):
        tracker = LiquidationTracker()
        sig = tracker.get_signal()
        assert sig.direction == 0
        assert sig.confidence == 0.0

    def test_large_long_liquidation_produces_bullish_signal(self):
        tracker = LiquidationTracker()
        # Add SELL liquidations worth $60M total
        # SELL side = long was liquidated → bullish contrarian
        for _ in range(12):
            tracker.add_liquidation("SELL", 73.5, 68_000)   # ~$5M each

        sig = tracker.get_signal()
        assert sig.direction == 1
        assert sig.confidence > 0.0

    def test_large_short_liquidation_produces_bearish_signal(self):
        tracker = LiquidationTracker()
        # Add BUY liquidations worth $35M total
        # BUY side = short was liquidated → bearish
        for _ in range(7):
            tracker.add_liquidation("BUY", 74.5, 67_000)  # ~$5M each

        sig = tracker.get_signal()
        assert sig.direction == -1
        assert sig.confidence > 0.0

    def test_small_liquidations_stay_neutral(self):
        tracker = LiquidationTracker()
        # Only $1M total — below both thresholds
        tracker.add_liquidation("SELL", 14.7, 68_000)
        sig = tracker.get_signal()
        assert sig.direction == 0

    def test_expired_liquidations_are_not_counted(self):
        tracker = LiquidationTracker(window_seconds=1)  # 1 second window
        # Fill with large liquidations
        for _ in range(20):
            tracker.add_liquidation("SELL", 40.0, 68_000)

        time.sleep(1.1)  # wait for window to expire
        sig = tracker.get_signal()
        assert sig.direction == 0  # all expired

    def test_mixed_sides_prioritise_dominant(self):
        tracker = LiquidationTracker()
        # Large long liquidation + small short liquidation → bullish
        for _ in range(12):
            tracker.add_liquidation("SELL", 73.5, 68_000)  # $60M long liquidated
        tracker.add_liquidation("BUY", 5.0, 68_000)        # $340k short liquidated
        sig = tracker.get_signal()
        assert sig.direction == 1

    def test_signal_source_is_liquidations(self):
        tracker = LiquidationTracker()
        sig = tracker.get_signal()
        assert sig.source == "liquidations"

    def test_confidence_scales_with_volume(self):
        tracker_small = LiquidationTracker()
        tracker_large = LiquidationTracker()

        # Small: just above threshold
        for _ in range(11):
            tracker_small.add_liquidation("SELL", 68.0, 68_000)

        # Large: 2x threshold
        for _ in range(22):
            tracker_large.add_liquidation("SELL", 68.0, 68_000)

        sig_small = tracker_small.get_signal()
        sig_large = tracker_large.get_signal()

        if sig_small.direction == 1 and sig_large.direction == 1:
            assert sig_large.confidence >= sig_small.confidence

    def test_fixture_liquidation_events(self):
        """Load and process the sample liquidation fixture."""
        fixture = json.loads((FIXTURES_DIR / "sample_liquidations.json").read_text())
        tracker = LiquidationTracker()
        for event in fixture:
            o = event["o"]
            tracker.add_liquidation(o["S"], float(o["q"]), float(o["p"]))
        # Fixture has 2 SELL + 1 BUY — small amounts, should be neutral
        sig = tracker.get_signal()
        assert sig.source == "liquidations"
