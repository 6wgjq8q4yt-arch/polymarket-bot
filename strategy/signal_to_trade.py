"""
High-level orchestration: signal → opportunity lookup → Kelly sizing → pre-trade check.
Returns a ready-to-execute trade bundle or None.
"""

from dataclasses import dataclass
from typing import Optional, TYPE_CHECKING

from strategy.kelly_sizing import kelly_size
from utils.logger import get_logger

if TYPE_CHECKING:
    from polymarket.client import PolymarketClient
    from polymarket.market_scanner import TradeOpportunity
    from risk.risk_manager import RiskManager
    from signals.signal_aggregator import CompositeSignal

log = get_logger("signal_to_trade")


@dataclass
class TradePlan:
    opportunity: "TradeOpportunity"
    size_usdc: float
    bankroll_usdc: float


async def evaluate_signal(
    signal: "CompositeSignal",
    pm_client: "PolymarketClient",
    risk_manager: "RiskManager",
) -> Optional[TradePlan]:
    """
    Full pipeline from signal to an approved trade plan.

    Steps:
      1. Check signal is actionable
      2. Fetch active BTC markets from Polymarket
      3. Find best trade opportunity
      4. Size with fractional Kelly
      5. Run pre-trade risk checks

    Returns TradePlan or None.
    """
    from polymarket.market_scanner import find_best_opportunity

    if not signal.is_actionable():
        log.debug(
            "signal_not_actionable",
            direction=signal.direction,
            confidence=signal.confidence,
            signal_count=signal.signal_count,
        )
        return None

    markets = await pm_client.get_btc_markets()
    if not markets:
        log.info("no_btc_markets_available")
        return None

    opportunity = await find_best_opportunity(signal, markets, pm_client)
    if opportunity is None:
        return None

    bankroll = await pm_client.get_balance_usdc()
    size = kelly_size(
        fair_value=opportunity.fair_value,
        market_price=opportunity.current_price,
        bankroll_usdc=bankroll,
    )

    if size <= 0:
        log.info("kelly_zero_size_skipped", market_id=opportunity.market_id)
        return None

    ok, reason = risk_manager.pre_trade_check(opportunity, size)
    if not ok:
        log.info("trade_rejected_by_risk", reason=reason, market_id=opportunity.market_id)
        return None

    log.info(
        "trade_plan_ready",
        market_id=opportunity.market_id,
        size_usdc=size,
        edge=opportunity.edge,
        direction=signal.direction,
    )
    return TradePlan(opportunity=opportunity, size_usdc=size, bankroll_usdc=bankroll)
