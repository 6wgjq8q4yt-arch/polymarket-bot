"""
Fractional Kelly criterion for binary prediction markets.

Kelly for binary market (payout = $1 per share on win):
  p = estimated win probability (fair_value)
  b = net odds = (1 - market_price) / market_price
  f* = (p * b - (1 - p)) / b   [full Kelly]
  f  = f* * kelly_fraction       [fractional Kelly, more conservative]

  position_usdc = f * bankroll_usdc

Then apply hard caps:
  - MAX_POSITION_SIZE_USDC
  - MAX_PORTFOLIO_PCT_PER_TRADE * bankroll
  - Minimum $10 (below this fees dominate)
"""

import config
from utils.logger import get_logger

log = get_logger("kelly")


def kelly_size(
    fair_value: float,
    market_price: float,
    bankroll_usdc: float,
    kelly_fraction: float = 0.25,
) -> float:
    """
    Calculate the optimal position size in USDC using fractional Kelly criterion.

    Args:
        fair_value    : our estimated probability of winning (0 < p < 1)
        market_price  : current token price (0 < price < 1)
        bankroll_usdc : total available USDC balance
        kelly_fraction: fraction of full Kelly to use (default 0.25 = quarter Kelly)

    Returns:
        Position size in USDC (0 if Kelly is negative or below minimum).
    """
    # Validate inputs
    if not (0 < fair_value < 1):
        log.warning("kelly_invalid_fair_value", fair_value=fair_value)
        return 0.0
    if not (0 < market_price < 1):
        log.warning("kelly_invalid_market_price", market_price=market_price)
        return 0.0
    if bankroll_usdc <= 0:
        log.warning("kelly_zero_bankroll")
        return 0.0

    # Net odds: how much we win per dollar risked
    b = (1.0 - market_price) / market_price

    # Full Kelly fraction
    p = fair_value
    q = 1.0 - p
    numerator = p * b - q
    f_star = numerator / b

    if f_star <= 0:
        # Negative Kelly → no edge, skip trade
        log.debug("kelly_negative_edge", fair_value=fair_value, market_price=market_price, f_star=round(f_star, 4))
        return 0.0

    # Fractional Kelly
    f_used = f_star * kelly_fraction
    position_usdc = f_used * bankroll_usdc

    # Apply caps
    position_usdc = min(position_usdc, config.MAX_POSITION_SIZE_USDC)
    position_usdc = min(position_usdc, bankroll_usdc * config.MAX_PORTFOLIO_PCT_PER_TRADE)

    if position_usdc < 10.0:
        log.debug("kelly_position_too_small", position_usdc=round(position_usdc, 2))
        return 0.0

    log.debug(
        "kelly_sizing",
        fair_value=round(fair_value, 3),
        market_price=round(market_price, 3),
        net_odds_b=round(b, 3),
        f_star=round(f_star, 4),
        f_used=round(f_used, 4),
        position_usdc=round(position_usdc, 2),
    )
    return round(position_usdc, 2)
