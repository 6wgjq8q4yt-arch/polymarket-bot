"""
Polymarket CLOB client wrapper.

Public data (order book, midpoint, market list) requires no authentication.
Order placement requires POLYMARKET_PRIVATE_KEY.
"""

import asyncio
from typing import Optional

import aiohttp

import config
from utils.logger import get_logger

log = get_logger("polymarket_client")

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15)
GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = config.POLYMARKET_HOST


class PolymarketClient:
    def __init__(self):
        self._clob = None
        self._init_clob()

    def _init_clob(self) -> None:
        """Initialize the py-clob-client. Skipped in dry-run if no key is set."""
        if not config.POLYMARKET_PRIVATE_KEY:
            if config.DRY_RUN:
                log.warning("clob_client_not_initialized", reason="no private key (dry-run only)")
                return
            raise RuntimeError("POLYMARKET_PRIVATE_KEY must be set for live trading.")

        try:
            from py_clob_client.client import ClobClient

            self._clob = ClobClient(
                host=config.POLYMARKET_HOST,
                key=config.POLYMARKET_PRIVATE_KEY,
                chain_id=config.POLYMARKET_CHAIN_ID,
                signature_type=0,
                funder=config.POLYMARKET_FUNDER_ADDRESS,
            )
            self._clob.set_api_creds(self._clob.create_or_derive_api_creds())
            log.info("clob_client_initialized", host=config.POLYMARKET_HOST)
        except Exception as exc:
            log.error("clob_client_init_failed", error=str(exc))
            if not config.DRY_RUN:
                raise

    # ── Market data (public, no auth) ─────────────────────────────────────────

    async def get_btc_markets(self) -> list[dict]:
        """
        Fetch active crypto markets from Gamma API and filter for BTC/Bitcoin.
        Returns markets with volume_24h > $10,000.
        """
        async with aiohttp.ClientSession() as session:
            try:
                async with session.get(
                    f"{GAMMA_BASE}/markets",
                    params={"tag": "crypto", "active": "true", "closed": "false", "limit": "100"},
                    timeout=REQUEST_TIMEOUT,
                ) as resp:
                    if resp.status != 200:
                        log.warning("gamma_api_error", status=resp.status)
                        return []
                    markets = await resp.json()
            except Exception as exc:
                log.error("gamma_api_request_failed", error=str(exc))
                return []

        filtered = [
            m for m in (markets if isinstance(markets, list) else markets.get("data", []))
            if any(kw in m.get("question", "").upper() for kw in ("BTC", "BITCOIN"))
            and float(m.get("volume24hr", m.get("volumeNum", 0)) or 0) > 10_000
            and m.get("active", True)
            and not m.get("closed", False)
        ]
        log.info("btc_markets_fetched", total=len(markets) if isinstance(markets, list) else "?", filtered=len(filtered))
        return filtered

    async def get_midpoint(self, token_id: str) -> Optional[float]:
        """Fetch the current midpoint price for a token. Public endpoint."""
        async with aiohttp.ClientSession() as session:
            try:
                async with session.get(
                    f"{CLOB_BASE}/midpoint",
                    params={"token_id": token_id},
                    timeout=REQUEST_TIMEOUT,
                ) as resp:
                    if resp.status != 200:
                        log.warning("midpoint_error", token_id=token_id, status=resp.status)
                        return None
                    data = await resp.json()
                    return float(data.get("mid", 0))
            except Exception as exc:
                log.warning("midpoint_request_failed", token_id=token_id, error=str(exc))
                return None

    async def get_order_book(self, token_id: str) -> Optional[dict]:
        """Fetch the current order book for a token. Public endpoint."""
        async with aiohttp.ClientSession() as session:
            try:
                async with session.get(
                    f"{CLOB_BASE}/book",
                    params={"token_id": token_id},
                    timeout=REQUEST_TIMEOUT,
                ) as resp:
                    if resp.status != 200:
                        return None
                    return await resp.json()
            except Exception as exc:
                log.warning("order_book_request_failed", token_id=token_id, error=str(exc))
                return None

    async def get_balance_usdc(self) -> float:
        """Return available USDC balance. Returns 0 in dry-run mode if no client."""
        if self._clob is None:
            if config.DRY_RUN:
                log.debug("get_balance_dry_run", balance=10_000.0)
                return 10_000.0  # simulated bankroll for dry-run
            return 0.0
        try:
            balance = self._clob.get_balance()
            return float(balance)
        except Exception as exc:
            log.warning("get_balance_failed", error=str(exc))
            return 0.0

    # ── Order management ──────────────────────────────────────────────────────

    async def place_limit_order(
        self,
        token_id: str,
        side: str,
        price: float,
        size_usdc: float,
    ) -> dict:
        """
        Place a limit order. In DRY_RUN mode the order is only logged.

        Args:
            token_id  : YES or NO token id
            side      : "BUY" or "SELL"
            price     : limit price (2 decimal places, tick size 0.01)
            size_usdc : position size in USDC

        Returns dict with order result or dry-run mock.
        """
        price = round(price, 2)
        size_usdc = round(size_usdc, 2)

        if config.DRY_RUN:
            log.info(
                "dry_run_order",
                side=side,
                size_usdc=size_usdc,
                price=price,
                token_id=token_id,
            )
            return {
                "dry_run": True,
                "simulated_fill_price": price,
                "token_id": token_id,
                "side": side,
                "size_usdc": size_usdc,
            }

        if self._clob is None:
            raise RuntimeError("CLOB client not initialized — cannot place live order.")

        try:
            from py_clob_client.clob_types import OrderArgs, Side

            size_shares = round(size_usdc / price, 2)
            order = OrderArgs(
                token_id=token_id,
                price=price,
                size=size_shares,
                side=Side.BUY if side == "BUY" else Side.SELL,
            )
            result = self._clob.create_and_post_order(order)
            log.info("order_placed", side=side, price=price, size_usdc=size_usdc, result=result)
            return result
        except Exception as exc:
            log.error("order_placement_failed", error=str(exc))
            raise

    async def cancel_order(self, order_id: str) -> bool:
        """Cancel an open order by ID."""
        if config.DRY_RUN:
            log.info("dry_run_cancel_order", order_id=order_id)
            return True
        if self._clob is None:
            return False
        try:
            self._clob.cancel(order_id)
            log.info("order_cancelled", order_id=order_id)
            return True
        except Exception as exc:
            log.warning("order_cancel_failed", order_id=order_id, error=str(exc))
            return False

    async def cancel_all_orders(self) -> None:
        """Cancel all open orders (used by kill switch)."""
        if config.DRY_RUN:
            log.info("dry_run_cancel_all_orders")
            return
        if self._clob is None:
            return
        try:
            self._clob.cancel_all()
            log.info("all_orders_cancelled")
        except Exception as exc:
            log.error("cancel_all_failed", error=str(exc))
