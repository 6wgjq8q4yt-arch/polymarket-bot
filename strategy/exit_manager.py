"""
Exit manager — determines when to close an open position.

Priority order:
  1. Imminent resolution  : (end_time - now) < 600s
  2. Take profit          : (current_price - entry_price) > 0.15
  3. Stop loss            : (current_price - entry_price) < -0.08
  4. Time exit            : position held longer than 4 hours
"""

import time
from typing import Optional, TYPE_CHECKING

from utils.logger import get_logger

if TYPE_CHECKING:
    from polymarket.position_tracker import OpenPosition

log = get_logger("exit_manager")

RESOLUTION_BUFFER_SECONDS = 600   # 10 minutes
TAKE_PROFIT_DELTA = 0.15
STOP_LOSS_DELTA = -0.08
MAX_HOLD_SECONDS = 4 * 3600       # 4 hours


def should_exit(
    position: "OpenPosition",
    current_price: float,
) -> tuple[bool, str]:
    """
    Evaluate exit conditions for a position.

    Args:
        position      : the open position to evaluate
        current_price : current midpoint price of the token

    Returns:
        (should_exit: bool, reason: str)
    """
    now = time.time()
    price_delta = current_price - position.entry_price
    time_held = now - position.entry_time
    time_to_end = position.market_end_time - now

    # 1. Resolution imminent — highest priority
    if time_to_end < RESOLUTION_BUFFER_SECONDS:
        log.info(
            "exit_trigger_resolution",
            order_id=position.order_id,
            time_to_end_s=round(time_to_end),
        )
        return True, "resolution_imminent"

    # 2. Take profit
    if price_delta > TAKE_PROFIT_DELTA:
        log.info(
            "exit_trigger_take_profit",
            order_id=position.order_id,
            price_delta=round(price_delta, 3),
        )
        return True, "take_profit"

    # 3. Stop loss
    if price_delta < STOP_LOSS_DELTA:
        log.info(
            "exit_trigger_stop_loss",
            order_id=position.order_id,
            price_delta=round(price_delta, 3),
        )
        return True, "stop_loss"

    # 4. Maximum hold time
    if time_held > MAX_HOLD_SECONDS:
        log.info(
            "exit_trigger_time_exit",
            order_id=position.order_id,
            held_hours=round(time_held / 3600, 2),
        )
        return True, "max_hold_time"

    return False, ""
