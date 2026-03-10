"""
Tests for RiskManager — all guardrails and kill switch behaviour.
"""

import time
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

import pytest

from risk.risk_manager import RiskManager
from polymarket.market_scanner import TradeOpportunity


def make_opportunity(
    edge: float = 0.15,
    volume_24h: float = 50_000.0,
    hours_to_resolve: float = 12.0,
) -> TradeOpportunity:
    end_date = datetime.now(timezone.utc) + timedelta(hours=hours_to_resolve)
    return TradeOpportunity(
        market_id="test-market",
        question="Will BTC exceed $100k?",
        token_id="yes-token-001",
        side="BUY",
        current_price=0.40,
        fair_value=0.55,
        edge=edge,
        volume_24h=volume_24h,
        end_date=end_date,
        yes_token_id="yes-token-001",
        no_token_id="no-token-001",
    )


@pytest.fixture
def risk_mgr():
    with patch.dict("os.environ", {
        "MAX_POSITION_SIZE_USDC": "500",
        "MAX_PORTFOLIO_PCT_PER_TRADE": "0.05",
        "DAILY_LOSS_CAP_USDC": "200",
        "MAX_OPEN_POSITIONS": "5",
    }):
        import importlib
        import config as cfg
        importlib.reload(cfg)
        mgr = RiskManager()
        return mgr


class TestPreTradeCheck:

    def test_valid_trade_passes(self, risk_mgr):
        ok, reason = risk_mgr.pre_trade_check(make_opportunity(), size_usdc=100.0)
        assert ok is True
        assert reason == "ok"

    def test_kill_switch_blocks_trade(self, risk_mgr):
        risk_mgr.activate_kill_switch("test")
        ok, reason = risk_mgr.pre_trade_check(make_opportunity(), size_usdc=100.0)
        assert ok is False
        assert reason == "kill_switch_active"

    def test_daily_loss_cap_blocks_trade(self, risk_mgr):
        # Simulate exceeding daily loss cap
        risk_mgr.record_position_closed(-201.0)
        ok, reason = risk_mgr.pre_trade_check(make_opportunity(), size_usdc=100.0)
        assert ok is False
        assert reason in ("daily_loss_cap_reached", "kill_switch_active")

    def test_max_positions_blocks_trade(self, risk_mgr):
        for _ in range(5):
            risk_mgr.record_position_opened(100.0)
        ok, reason = risk_mgr.pre_trade_check(make_opportunity(), size_usdc=100.0)
        assert ok is False
        assert reason == "max_positions_reached"

    def test_size_too_small_blocked(self, risk_mgr):
        ok, reason = risk_mgr.pre_trade_check(make_opportunity(), size_usdc=5.0)
        assert ok is False
        assert reason == "size_too_small"

    def test_size_exceeds_max_blocked(self, risk_mgr):
        ok, reason = risk_mgr.pre_trade_check(make_opportunity(), size_usdc=600.0)
        assert ok is False
        assert reason == "size_exceeds_max"

    def test_edge_too_small_blocked(self, risk_mgr):
        opp = make_opportunity(edge=0.05)
        ok, reason = risk_mgr.pre_trade_check(opp, size_usdc=100.0)
        assert ok is False
        assert reason == "edge_too_small"

    def test_insufficient_liquidity_blocked(self, risk_mgr):
        opp = make_opportunity(volume_24h=5_000.0)
        ok, reason = risk_mgr.pre_trade_check(opp, size_usdc=100.0)
        assert ok is False
        assert reason == "insufficient_liquidity"

    def test_market_resolving_soon_blocked(self, risk_mgr):
        # Market resolves in 1 hour — below 2h threshold
        opp = make_opportunity(hours_to_resolve=1.0)
        ok, reason = risk_mgr.pre_trade_check(opp, size_usdc=100.0)
        assert ok is False
        assert reason == "market_resolving_soon"

    def test_market_resolving_too_late_blocked(self, risk_mgr):
        # Market resolves in 10 days — above 7d threshold
        opp = make_opportunity(hours_to_resolve=240.0)
        ok, reason = risk_mgr.pre_trade_check(opp, size_usdc=100.0)
        assert ok is False
        assert reason == "market_resolving_too_late"


class TestKillSwitch:

    def test_kill_switch_activates(self, risk_mgr):
        assert not risk_mgr.kill_switch_active
        risk_mgr.activate_kill_switch("manual_test")
        assert risk_mgr.kill_switch_active

    def test_kill_switch_deactivates(self, risk_mgr):
        risk_mgr.activate_kill_switch("test")
        risk_mgr.deactivate_kill_switch()
        assert not risk_mgr.kill_switch_active

    def test_double_activation_is_idempotent(self, risk_mgr):
        risk_mgr.activate_kill_switch("first")
        risk_mgr.activate_kill_switch("second")  # should not raise
        assert risk_mgr.kill_switch_active

    def test_daily_loss_auto_triggers_kill_switch(self, risk_mgr):
        risk_mgr.record_position_closed(-250.0)  # exceeds $200 cap
        assert risk_mgr.kill_switch_active


class TestPositionAccounting:

    def test_open_increments_count(self, risk_mgr):
        assert risk_mgr.open_positions_count == 0
        risk_mgr.record_position_opened(100.0)
        assert risk_mgr.open_positions_count == 1

    def test_close_decrements_count(self, risk_mgr):
        risk_mgr.record_position_opened(100.0)
        risk_mgr.record_position_closed(10.0)
        assert risk_mgr.open_positions_count == 0

    def test_close_count_never_goes_below_zero(self, risk_mgr):
        risk_mgr.record_position_closed(-10.0)
        assert risk_mgr.open_positions_count == 0

    def test_daily_pnl_accumulates(self, risk_mgr):
        risk_mgr.record_position_closed(50.0)
        risk_mgr.record_position_closed(-20.0)
        assert abs(risk_mgr.daily_pnl - 30.0) < 0.001

    def test_get_status_contains_required_keys(self, risk_mgr):
        status = risk_mgr.get_status()
        for key in ("kill_switch_active", "daily_pnl_usdc", "open_positions",
                    "daily_loss_cap_usdc", "max_open_positions"):
            assert key in status
