"""
Risk manager — all pre-trade guardrails and kill switch.

This module is initialized first and its checks are NON-BYPASSABLE.
Every trade must pass pre_trade_check() before any order is placed.
"""

import time
from datetime import datetime, timezone
from threading import Lock
from typing import Optional, TYPE_CHECKING

import config
from utils.logger import get_logger

if TYPE_CHECKING:
    from polymarket.market_scanner import TradeOpportunity
    from polymarket.client import PolymarketClient
    from utils.notifier import TelegramNotifier

log = get_logger("risk_manager")

RESOLUTION_BUFFER_SECONDS = 7200   # 2 hours — do not enter markets resolving within 2h
MAX_DAYS_TO_RESOLVE = 7


class RiskManager:
    """
    Thread-safe risk guardrail enforcer.

    Maintains:
      - Kill switch state
      - Daily P&L (resets at UTC midnight)
      - Open position count
    """

    def __init__(self):
        self._lock = Lock()
        self._kill_switch_active: bool = False
        self._daily_pnl: float = 0.0
        self._open_positions_count: int = 0
        self._reset_time: float = self._next_midnight_utc()
        self._kill_switch_reason: str = ""

        log.info(
            "risk_manager_initialized",
            max_position=config.MAX_POSITION_SIZE_USDC,
            daily_loss_cap=config.DAILY_LOSS_CAP_USDC,
            max_positions=config.MAX_OPEN_POSITIONS,
            dry_run=config.DRY_RUN,
        )

    # ── Public state accessors ─────────────────────────────────────────────────

    @property
    def kill_switch_active(self) -> bool:
        with self._lock:
            return self._kill_switch_active

    @property
    def daily_pnl(self) -> float:
        with self._lock:
            self._maybe_reset_daily()
            return self._daily_pnl

    @property
    def open_positions_count(self) -> int:
        with self._lock:
            return self._open_positions_count

    # ── Pre-trade checks ───────────────────────────────────────────────────────

    def pre_trade_check(
        self,
        opportunity: "TradeOpportunity",
        size_usdc: float,
    ) -> tuple[bool, str]:
        """
        Run all risk guardrails in priority order.
        Returns (True, "ok") if trade is allowed, (False, reason) if rejected.
        """
        with self._lock:
            self._maybe_reset_daily()

            checks: list[tuple[bool, str]] = [
                (not self._kill_switch_active,                     "kill_switch_active"),
                (self._daily_pnl > -config.DAILY_LOSS_CAP_USDC,   "daily_loss_cap_reached"),
                (self._open_positions_count < config.MAX_OPEN_POSITIONS, "max_positions_reached"),
                (size_usdc >= 10.0,                                "size_too_small"),
                (size_usdc <= config.MAX_POSITION_SIZE_USDC,       "size_exceeds_max"),
                (opportunity.edge >= 0.12,                         "edge_too_small"),
                (opportunity.volume_24h >= 10_000,                 "insufficient_liquidity"),
                (not self._market_resolving_too_soon(opportunity), "market_resolving_soon"),
                (not self._market_resolving_too_late(opportunity), "market_resolving_too_late"),
            ]

            for condition, reason in checks:
                if not condition:
                    log.info("pre_trade_check_failed", reason=reason, size_usdc=size_usdc)
                    return False, reason

        return True, "ok"

    # ── Position accounting ────────────────────────────────────────────────────

    def record_position_opened(self, size_usdc: float) -> None:
        with self._lock:
            self._open_positions_count += 1
            log.debug("position_count_updated", count=self._open_positions_count)

    def record_position_closed(self, pnl_usdc: float) -> None:
        with self._lock:
            self._maybe_reset_daily()
            self._open_positions_count = max(0, self._open_positions_count - 1)
            self._daily_pnl += pnl_usdc
            log.info(
                "position_pnl_recorded",
                pnl_usdc=round(pnl_usdc, 2),
                daily_pnl=round(self._daily_pnl, 2),
                open_positions=self._open_positions_count,
            )
            # Auto-activate kill switch if daily loss cap is breached
            if self._daily_pnl < -config.DAILY_LOSS_CAP_USDC and not self._kill_switch_active:
                self._activate_kill_switch_internal("daily_loss_cap_breached")

    # ── Kill switch ────────────────────────────────────────────────────────────

    def activate_kill_switch(self, reason: str) -> None:
        with self._lock:
            self._activate_kill_switch_internal(reason)

    def _activate_kill_switch_internal(self, reason: str) -> None:
        """Must be called with self._lock held."""
        if self._kill_switch_active:
            return
        self._kill_switch_active = True
        self._kill_switch_reason = reason
        log.critical("kill_switch_activated", reason=reason)

    def deactivate_kill_switch(self) -> None:
        """Manual reset — operator action only."""
        with self._lock:
            self._kill_switch_active = False
            self._kill_switch_reason = ""
            log.warning("kill_switch_deactivated")

    def get_status(self) -> dict:
        with self._lock:
            self._maybe_reset_daily()
            return {
                "kill_switch_active": self._kill_switch_active,
                "kill_switch_reason": self._kill_switch_reason,
                "daily_pnl_usdc": round(self._daily_pnl, 2),
                "open_positions": self._open_positions_count,
                "daily_loss_cap_usdc": config.DAILY_LOSS_CAP_USDC,
                "max_open_positions": config.MAX_OPEN_POSITIONS,
            }

    # ── Helpers ────────────────────────────────────────────────────────────────

    def _market_resolving_too_soon(self, opportunity: "TradeOpportunity") -> bool:
        """Returns True if the market resolves within 2 hours."""
        seconds_to_resolve = (
            opportunity.end_date.timestamp() - time.time()
        )
        return seconds_to_resolve < RESOLUTION_BUFFER_SECONDS

    def _market_resolving_too_late(self, opportunity: "TradeOpportunity") -> bool:
        """Returns True if the market resolves more than 7 days from now."""
        seconds_to_resolve = (
            opportunity.end_date.timestamp() - time.time()
        )
        return seconds_to_resolve > MAX_DAYS_TO_RESOLVE * 86400

    def _maybe_reset_daily(self) -> None:
        """Reset daily P&L at UTC midnight. Must be called with self._lock held."""
        now = time.time()
        if now >= self._reset_time:
            log.info(
                "daily_pnl_reset",
                previous_pnl=round(self._daily_pnl, 2),
            )
            self._daily_pnl = 0.0
            self._reset_time = self._next_midnight_utc()

    @staticmethod
    def _next_midnight_utc() -> float:
        """Returns the Unix timestamp of the next UTC midnight."""
        now = datetime.now(timezone.utc)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        # Advance by one day
        from datetime import timedelta
        next_midnight = midnight + timedelta(days=1)
        return next_midnight.timestamp()
