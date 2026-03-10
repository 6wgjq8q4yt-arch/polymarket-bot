"""
Tests for Kelly criterion position sizing.
"""

import pytest
from strategy.kelly_sizing import kelly_size


class TestKellySizing:

    def test_positive_edge_returns_positive_size(self):
        size = kelly_size(
            fair_value=0.60,
            market_price=0.40,
            bankroll_usdc=10_000,
        )
        assert size > 0

    def test_no_edge_returns_zero(self):
        # fair_value == market_price → no edge
        size = kelly_size(
            fair_value=0.50,
            market_price=0.50,
            bankroll_usdc=10_000,
        )
        assert size == 0.0

    def test_negative_edge_returns_zero(self):
        # fair_value < market_price → negative Kelly
        size = kelly_size(
            fair_value=0.30,
            market_price=0.60,
            bankroll_usdc=10_000,
        )
        assert size == 0.0

    def test_zero_bankroll_returns_zero(self):
        size = kelly_size(
            fair_value=0.70,
            market_price=0.40,
            bankroll_usdc=0.0,
        )
        assert size == 0.0

    def test_negative_bankroll_returns_zero(self):
        size = kelly_size(
            fair_value=0.70,
            market_price=0.40,
            bankroll_usdc=-100,
        )
        assert size == 0.0

    def test_fair_value_zero_returns_zero(self):
        size = kelly_size(
            fair_value=0.0,
            market_price=0.40,
            bankroll_usdc=10_000,
        )
        assert size == 0.0

    def test_fair_value_one_returns_zero(self):
        # fair_value=1.0 is invalid (probability cannot be 1)
        size = kelly_size(
            fair_value=1.0,
            market_price=0.40,
            bankroll_usdc=10_000,
        )
        assert size == 0.0

    def test_market_price_zero_returns_zero(self):
        size = kelly_size(
            fair_value=0.70,
            market_price=0.0,
            bankroll_usdc=10_000,
        )
        assert size == 0.0

    def test_market_price_one_returns_zero(self):
        size = kelly_size(
            fair_value=0.70,
            market_price=1.0,
            bankroll_usdc=10_000,
        )
        assert size == 0.0

    def test_result_capped_at_max_position(self, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAX_POSITION_SIZE_USDC", 100.0)
        monkeypatch.setattr(config, "MAX_PORTFOLIO_PCT_PER_TRADE", 0.5)
        # Massive bankroll + high edge should still be capped
        size = kelly_size(
            fair_value=0.95,
            market_price=0.10,
            bankroll_usdc=1_000_000,
        )
        assert size <= 100.0

    def test_result_capped_by_portfolio_pct(self, monkeypatch):
        import config
        monkeypatch.setattr(config, "MAX_POSITION_SIZE_USDC", 999_999.0)
        monkeypatch.setattr(config, "MAX_PORTFOLIO_PCT_PER_TRADE", 0.01)
        size = kelly_size(
            fair_value=0.80,
            market_price=0.30,
            bankroll_usdc=10_000,
        )
        # Must not exceed 1% of $10,000 = $100
        assert size <= 100.0

    def test_tiny_edge_produces_size_below_minimum(self):
        # Very small bankroll + tiny edge → position < $10 → returns 0
        size = kelly_size(
            fair_value=0.51,
            market_price=0.50,
            bankroll_usdc=50.0,
        )
        assert size == 0.0

    def test_quarter_kelly_fraction(self, monkeypatch):
        """Quarter Kelly should produce roughly 25% of full Kelly size."""
        import config
        # Raise cap so neither size gets clamped, allowing ratio to hold
        monkeypatch.setattr(config, "MAX_POSITION_SIZE_USDC", 999_999.0)
        monkeypatch.setattr(config, "MAX_PORTFOLIO_PCT_PER_TRADE", 1.0)
        full_size = kelly_size(
            fair_value=0.65,
            market_price=0.40,
            bankroll_usdc=10_000,
            kelly_fraction=1.0,
        )
        quarter_size = kelly_size(
            fair_value=0.65,
            market_price=0.40,
            bankroll_usdc=10_000,
            kelly_fraction=0.25,
        )
        assert full_size > 0 and quarter_size > 0
        ratio = quarter_size / full_size
        assert abs(ratio - 0.25) < 0.01

    def test_result_is_rounded_to_2_decimals(self):
        size = kelly_size(
            fair_value=0.60,
            market_price=0.42,
            bankroll_usdc=5_000,
        )
        if size > 0:
            assert size == round(size, 2)
