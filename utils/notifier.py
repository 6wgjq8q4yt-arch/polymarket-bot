"""
Telegram notifier — gracefully disabled if credentials are absent.
"""

import asyncio
from typing import Optional, TYPE_CHECKING

import config
from utils.logger import get_logger

log = get_logger("notifier")

if TYPE_CHECKING:
    from polymarket.market_scanner import TradeOpportunity
    from risk.risk_manager import OpenPosition


class TelegramNotifier:
    def __init__(self):
        self._bot = None
        self._chat_id: Optional[str] = config.TELEGRAM_CHAT_ID or None
        self._enabled = bool(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID)

        if self._enabled:
            try:
                from telegram import Bot
                self._bot = Bot(token=config.TELEGRAM_BOT_TOKEN)
                log.info("telegram_notifier_ready")
            except Exception as exc:
                log.warning("telegram_init_failed", error=str(exc))
                self._enabled = False
        else:
            log.info("telegram_notifier_disabled", reason="no token/chat_id configured")

    async def _send(self, text: str) -> None:
        if not self._enabled or not self._bot:
            return
        try:
            await self._bot.send_message(
                chat_id=self._chat_id,
                text=text,
                parse_mode="HTML",
            )
        except Exception as exc:
            log.warning("telegram_send_failed", error=str(exc))

    async def send_trade_alert(
        self,
        opportunity: "TradeOpportunity",
        size_usdc: float,
        result: dict,
    ) -> None:
        dry = config.DRY_RUN
        mode = "[DRY RUN] " if dry else ""
        msg = (
            f"<b>{mode}TRADE PLACED</b>\n"
            f"Market: {opportunity.question[:80]}\n"
            f"Side: {opportunity.side} | Size: ${size_usdc:.2f} USDC\n"
            f"Entry price: {opportunity.current_price:.3f} "
            f"| Fair value: {opportunity.fair_value:.3f}\n"
            f"Edge: {opportunity.edge:.3f} ({opportunity.edge*100:.1f}%)\n"
            f"Volume 24h: ${opportunity.volume_24h:,.0f}"
        )
        await self._send(msg)

    async def send_exit_alert(
        self,
        position: "OpenPosition",
        current_price: float,
        reason: str,
        pnl_usdc: float,
    ) -> None:
        mode = "[DRY RUN] " if config.DRY_RUN else ""
        emoji = "✅" if pnl_usdc >= 0 else "❌"
        msg = (
            f"<b>{mode}POSITION CLOSED</b> {emoji}\n"
            f"Token: {position.token_id[:20]}…\n"
            f"Reason: {reason}\n"
            f"Entry: {position.entry_price:.3f} → Exit: {current_price:.3f}\n"
            f"P&L: ${pnl_usdc:+.2f} USDC"
        )
        await self._send(msg)

    async def send_kill_switch_alert(self, reason: str) -> None:
        msg = (
            f"<b>🚨 KILL SWITCH ACTIVATED 🚨</b>\n"
            f"Reason: {reason}\n"
            f"All orders cancelled. Bot halted."
        )
        await self._send(msg)

    async def send_status_report(
        self,
        daily_pnl: float,
        open_positions: int,
        signal_summary: dict,
    ) -> None:
        mode = "[DRY RUN] " if config.DRY_RUN else ""
        msg = (
            f"<b>{mode}Status Report</b>\n"
            f"Daily P&L: ${daily_pnl:+.2f} USDC\n"
            f"Open positions: {open_positions}\n"
            f"Current signal: {signal_summary.get('direction', 0)} "
            f"(confidence: {signal_summary.get('confidence', 0):.2f})\n"
            f"Sources active: {signal_summary.get('signal_count', 0)}"
        )
        await self._send(msg)
