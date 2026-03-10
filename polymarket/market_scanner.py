"""
Market scanner — maps a CompositeSignal to the best Polymarket trade opportunity.

Filtering rules:
  - Minimum edge: 0.12 (covers 2% fees + safety margin)
  - Minimum 24h volume: $10,000
  - Market must resolve in 2h – 7 days from now
  - Price must be fetchable from CLOB

Signal → market mapping:
  Bullish (+1): buy YES tokens on "BTC above $X" markets where YES is underpriced
  Bearish (-1): buy NO tokens on "BTC above $X" markets where YES is overpriced
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, TYPE_CHECKING

from utils.logger import get_logger

if TYPE_CHECKING:
    from polymarket.client import PolymarketClient
    from signals.signal_aggregator import CompositeSignal

log = get_logger("market_scanner")

MIN_EDGE = 0.12
MIN_VOLUME_24H = 10_000.0
MIN_HOURS_TO_RESOLVE = 2.0
MAX_HOURS_TO_RESOLVE = 7 * 24.0   # 7 days
CONFIDENCE_EDGE_MULTIPLIER = 0.25  # max additional edge from confidence


@dataclass
class TradeOpportunity:
    market_id: str
    question: str
    token_id: str          # YES or NO token id to BUY
    side: str              # always "BUY"
    current_price: float   # current price of the token
    fair_value: float      # our estimated true probability
    edge: float            # fair_value - current_price (must be > MIN_EDGE)
    volume_24h: float
    end_date: datetime
    yes_token_id: str      # stored for reference / SELL exit
    no_token_id: str


def _parse_end_date(market: dict) -> Optional[datetime]:
    """Parse market end/expiry date from Gamma API response."""
    for key in ("endDate", "end_date", "expiryDate", "expiry", "endDateIso"):
        raw = market.get(key)
        if not raw:
            continue
        try:
            if isinstance(raw, (int, float)):
                return datetime.fromtimestamp(raw, tz=timezone.utc)
            return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except (ValueError, OSError):
            continue
    return None


def _extract_token_ids(market: dict) -> tuple[Optional[str], Optional[str]]:
    """Extract YES and NO token IDs from a Gamma market record."""
    tokens = market.get("tokens", market.get("clobTokenIds", []))
    if isinstance(tokens, list) and len(tokens) >= 2:
        # Gamma API typically returns [YES_token, NO_token]
        t0 = tokens[0]
        t1 = tokens[1]
        if isinstance(t0, dict):
            yes_id = t0.get("token_id") or t0.get("tokenId")
            no_id = t1.get("token_id") or t1.get("tokenId")
        else:
            yes_id, no_id = str(t0), str(t1)
        return yes_id, no_id

    # Fallback: single token ids stored as top-level keys
    yes_id = market.get("yesTokenId") or market.get("conditionId")
    no_id = market.get("noTokenId")
    return yes_id, no_id


async def find_best_opportunity(
    signal: "CompositeSignal",
    markets: list[dict],
    pm_client: "PolymarketClient",
) -> Optional[TradeOpportunity]:
    """
    Scans active BTC markets and returns the trade opportunity with the highest
    edge that passes all filters. Returns None if no opportunity qualifies.
    """
    now = datetime.now(timezone.utc)
    opportunities: list[TradeOpportunity] = []

    for market in markets:
        try:
            opportunity = await _evaluate_market(market, signal, now, pm_client)
            if opportunity is not None:
                opportunities.append(opportunity)
        except Exception as exc:
            log.warning(
                "market_evaluation_error",
                market_id=market.get("id", "?"),
                error=str(exc),
            )

    if not opportunities:
        log.info("no_opportunities_found", signal_direction=signal.direction)
        return None

    best = max(opportunities, key=lambda o: o.edge)
    log.info(
        "best_opportunity_found",
        market_id=best.market_id,
        edge=round(best.edge, 3),
        question=best.question[:60],
        fair_value=best.fair_value,
        current_price=best.current_price,
    )
    return best


async def _evaluate_market(
    market: dict,
    signal: "CompositeSignal",
    now: datetime,
    pm_client: "PolymarketClient",
) -> Optional[TradeOpportunity]:
    """Evaluate a single market and return an opportunity if it passes all filters."""
    market_id = str(market.get("id", ""))
    question = market.get("question", "")
    volume_24h = float(market.get("volume24hr", market.get("volumeNum", 0)) or 0)

    if volume_24h < MIN_VOLUME_24H:
        log.debug("market_filtered_volume", market_id=market_id, volume_24h=volume_24h)
        return None

    end_date = _parse_end_date(market)
    if end_date is None:
        log.debug("market_filtered_no_end_date", market_id=market_id)
        return None

    hours_to_resolve = (end_date - now).total_seconds() / 3600
    if hours_to_resolve < MIN_HOURS_TO_RESOLVE:
        log.debug("market_filtered_too_soon", market_id=market_id, hours=hours_to_resolve)
        return None
    if hours_to_resolve > MAX_HOURS_TO_RESOLVE:
        log.debug("market_filtered_too_far", market_id=market_id, hours=hours_to_resolve)
        return None

    yes_token_id, no_token_id = _extract_token_ids(market)
    if not yes_token_id:
        log.debug("market_filtered_no_token_id", market_id=market_id)
        return None

    # Fetch current YES price from CLOB
    yes_price = await pm_client.get_midpoint(yes_token_id)
    if yes_price is None or yes_price <= 0 or yes_price >= 1:
        return None

    if signal.direction == 1:
        # Bullish → buy YES if underpriced
        fair_value = min(yes_price + signal.confidence * CONFIDENCE_EDGE_MULTIPLIER, 0.99)
        edge = fair_value - yes_price
        if edge < MIN_EDGE:
            return None
        token_id = yes_token_id
        current_price = yes_price

    elif signal.direction == -1:
        # Bearish → buy NO (= YES is overpriced)
        # NO price = 1 - YES price (approximately, ignoring fees)
        no_price = 1.0 - yes_price
        fair_no_value = min(no_price + signal.confidence * CONFIDENCE_EDGE_MULTIPLIER, 0.99)
        edge = fair_no_value - no_price
        if edge < MIN_EDGE:
            return None
        if not no_token_id:
            return None
        token_id = no_token_id
        current_price = round(no_price, 2)
        fair_value = round(fair_no_value, 3)

    else:
        return None

    return TradeOpportunity(
        market_id=market_id,
        question=question,
        token_id=token_id,
        side="BUY",
        current_price=round(current_price, 3),
        fair_value=round(fair_value, 3),
        edge=round(edge, 4),
        volume_24h=volume_24h,
        end_date=end_date,
        yes_token_id=yes_token_id or "",
        no_token_id=no_token_id or "",
    )
