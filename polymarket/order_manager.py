"""
Order manager — thin layer that ties together the CLOB client and position tracker.
"""

import time
import uuid
from typing import Optional, TYPE_CHECKING

import config
from polymarket.position_tracker import OpenPosition, PositionTracker
from utils.logger import get_logger

if TYPE_CHECKING:
    from polymarket.client import PolymarketClient
    from polymarket.market_scanner import TradeOpportunity

log = get_logger("order_manager")


class OrderManager:
    def __init__(self, client: "PolymarketClient", tracker: PositionTracker):
        self._client = client
        self._tracker = tracker

    async def open_position(
        self,
        opportunity: "TradeOpportunity",
        size_usdc: float,
    ) -> Optional[OpenPosition]:
        """
        Place a limit order and record the resulting position.
        Price is set 1 tick (0.01) above midpoint to maximise fill probability.
        Returns the OpenPosition on success, None on failure.
        """
        entry_price = round(opportunity.current_price + 0.01, 2)
        entry_price = min(entry_price, 0.99)  # safety cap

        try:
            result = await self._client.place_limit_order(
                token_id=opportunity.token_id,
                side=opportunity.side,
                price=entry_price,
                size_usdc=size_usdc,
            )
        except Exception as exc:
            log.error("open_position_failed", error=str(exc))
            return None

        order_id = (
            result.get("orderID")
            or result.get("order_id")
            or f"dry-{uuid.uuid4().hex[:8]}"
        )
        size_shares = round(size_usdc / entry_price, 2)

        position = OpenPosition(
            order_id=order_id,
            token_id=opportunity.token_id,
            side=opportunity.side,
            entry_price=entry_price,
            size_shares=size_shares,
            size_usdc=size_usdc,
            entry_time=time.time(),
            market_end_time=opportunity.end_date.timestamp(),
            market_id=opportunity.market_id,
            question=opportunity.question,
        )
        self._tracker.add_position(position)
        self._tracker.log_simulated_open(position, result)
        return position

    async def close_position(
        self,
        position: OpenPosition,
        reason: str,
    ) -> float:
        """
        Close an open position by placing a SELL order at the current bid.
        Returns the realized (or simulated) P&L in USDC.
        """
        current_price = await self._client.get_midpoint(position.token_id)
        if current_price is None:
            log.warning("close_position_no_midpoint", token_id=position.token_id)
            current_price = position.entry_price  # fallback to entry (P&L = 0)

        exit_price = round(max(current_price - 0.01, 0.01), 2)  # 1 tick below mid

        try:
            await self._client.place_limit_order(
                token_id=position.token_id,
                side="SELL",
                price=exit_price,
                size_usdc=position.size_usdc,
            )
        except Exception as exc:
            log.error("close_position_order_failed", error=str(exc))

        self._tracker.remove_position(position.order_id)
        pnl = self._tracker.mark_closed(position, exit_price, reason)
        return pnl
