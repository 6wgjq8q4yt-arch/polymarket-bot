"""
Tests for SignalAggregator and CompositeSignal.
"""

import time
import pytest
from signals.base_signal import SignalUpdate
from signals.signal_aggregator import SignalAggregator, CompositeSignal, WEIGHTS


def make_signal(source: str, direction: int, confidence: float, age_seconds: float = 0) -> SignalUpdate:
    return SignalUpdate(
        source=source,
        direction=direction,
        confidence=confidence,
        timestamp=time.time() - age_seconds,
    )


class TestSignalAggregator:

    def test_empty_aggregator_returns_neutral(self):
        agg = SignalAggregator()
        sig = agg.get_current_signal()
        assert sig.direction == 0
        assert sig.confidence == 0.0
        assert sig.signal_count == 0

    def test_single_bullish_signal_below_threshold(self):
        agg = SignalAggregator()
        # Low confidence signal from a low-weight source should not cross threshold
        agg.update(make_signal("sopr", 1, 0.2))
        sig = agg.get_current_signal()
        # sopr weight=0.05, contribution=0.2*0.05=0.01, below threshold 0.15
        assert sig.direction == 0

    def test_strong_bullish_signals_produce_bullish_composite(self):
        agg = SignalAggregator()
        agg.update(make_signal("liquidations", 1, 0.9))
        agg.update(make_signal("whale_trades", 1, 0.8))
        agg.update(make_signal("funding_rate", 1, 0.7))
        sig = agg.get_current_signal()
        assert sig.direction == 1
        assert sig.confidence > 0.5
        assert sig.signal_count >= 3

    def test_strong_bearish_signals_produce_bearish_composite(self):
        agg = SignalAggregator()
        agg.update(make_signal("liquidations", -1, 0.9))
        agg.update(make_signal("whale_trades", -1, 0.8))
        sig = agg.get_current_signal()
        assert sig.direction == -1
        assert sig.signal_count >= 2

    def test_conflicting_signals_produce_neutral(self):
        agg = SignalAggregator()
        # Bullish liquidations vs bearish whale trades with similar weights
        agg.update(make_signal("liquidations", 1, 0.5))
        agg.update(make_signal("whale_trades", -1, 0.5))
        agg.update(make_signal("funding_rate", -1, 0.3))
        sig = agg.get_current_signal()
        # With opposing forces, composite should be close to neutral
        assert abs(sig.confidence) < 0.5

    def test_expired_signals_are_ignored(self):
        agg = SignalAggregator()
        # Insert old signal (25 minutes old — exceeds 20-minute TTL)
        old_signal = make_signal("liquidations", 1, 0.95, age_seconds=1500)
        agg.update(old_signal)
        sig = agg.get_current_signal()
        assert sig.direction == 0  # expired, so no signal

    def test_update_replaces_stale_source(self):
        agg = SignalAggregator()
        agg.update(make_signal("funding_rate", -1, 0.9))
        agg.update(make_signal("funding_rate", 1, 0.9))  # newer, same source
        # The second update should replace the first
        with agg._lock:
            assert agg._latest["funding_rate"].direction == 1

    def test_signal_count_counts_converging_sources(self):
        agg = SignalAggregator()
        agg.update(make_signal("liquidations", 1, 0.9))
        agg.update(make_signal("whale_trades", 1, 0.8))
        agg.update(make_signal("funding_rate", -1, 0.3))  # diverging
        sig = agg.get_current_signal()
        assert sig.signal_count == 2  # only liquidations + whale_trades converge

    def test_breakdown_contains_all_active_sources(self):
        agg = SignalAggregator()
        agg.update(make_signal("liquidations", 1, 0.9))
        agg.update(make_signal("sopr", 1, 0.5))
        sig = agg.get_current_signal()
        assert "liquidations" in sig.breakdown
        assert "sopr" in sig.breakdown

    def test_get_summary_returns_expected_keys(self):
        agg = SignalAggregator()
        summary = agg.get_summary()
        assert "direction" in summary
        assert "confidence" in summary
        assert "signal_count" in summary
        assert "actionable" in summary


class TestCompositeSignalActionable:

    def _make_composite(self, direction, confidence, signal_count, liq_direction=0, liq_confidence=0.0):
        breakdown = {}
        if liq_direction != 0:
            breakdown["liquidations"] = {
                "direction": liq_direction,
                "confidence": liq_confidence,
                "weight": 0.30,
                "contribution": liq_direction * liq_confidence * 0.30,
                "meta": {},
            }
        return CompositeSignal(
            direction=direction,
            confidence=confidence,
            signal_count=signal_count,
            breakdown=breakdown,
        )

    def test_actionable_with_2_signals_and_high_confidence(self):
        sig = self._make_composite(1, 0.7, 2)
        assert sig.is_actionable() is True

    def test_not_actionable_with_low_confidence(self):
        sig = self._make_composite(1, 0.5, 2)
        assert sig.is_actionable() is False

    def test_not_actionable_with_1_signal_and_no_liquidation_exception(self):
        sig = self._make_composite(1, 0.8, 1)
        assert sig.is_actionable() is False

    def test_actionable_single_liquidation_above_threshold(self):
        sig = self._make_composite(1, 0.9, 1, liq_direction=1, liq_confidence=0.85)
        assert sig.is_actionable() is True

    def test_not_actionable_direction_zero(self):
        sig = self._make_composite(0, 0.9, 3)
        assert sig.is_actionable() is False

    def test_expired_composite(self):
        sig = CompositeSignal(direction=1, confidence=0.9, signal_count=3, breakdown={},
                              timestamp=time.time() - 1300)
        assert sig.is_expired() is True
