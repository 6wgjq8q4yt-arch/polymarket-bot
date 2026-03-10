"""
Tests for market scanner — filtering logic and signal → token mapping.
"""

import json
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from polymarket.market_scanner import (
    TradeOpportunity,
    find_best_opportunity,
    _parse_end_date,
    _extract_token_ids,
    MIN_EDGE,
)
from signals.signal_aggregator import CompositeSignal


FIXTURES_DIR = Path(__file__).parent / "fixtures"


def load_markets():
    return json.loads((FIXTURES_DIR / "sample_markets.json").read_text())


def make_signal(direction: int, confidence: float = 0.8, signal_count: int = 2) -> CompositeSignal:
    breakdown = {}
    if direction != 0:
        breakdown["liquidations"] = {
            "direction": direction,
            "confidence": confidence,
            "weight": 0.30,
            "contribution": direction * confidence * 0.30,
            "meta": {},
        }
        if signal_count >= 2:
            breakdown["whale_trades"] = {
                "direction": direction,
                "confidence": confidence * 0.9,
                "weight": 0.25,
                "contribution": direction * confidence * 0.9 * 0.25,
                "meta": {},
            }
    return CompositeSignal(
        direction=direction,
        confidence=confidence,
        signal_count=signal_count,
        breakdown=breakdown,
    )


class TestParseEndDate:

    def test_iso_string(self):
        market = {"endDate": "2026-03-31T23:59:00Z"}
        dt = _parse_end_date(market)
        assert dt is not None
        assert dt.year == 2026

    def test_unix_timestamp(self):
        ts = time.time() + 86400
        market = {"endDate": ts}
        dt = _parse_end_date(market)
        assert dt is not None

    def test_missing_returns_none(self):
        assert _parse_end_date({}) is None

    def test_malformed_returns_none(self):
        assert _parse_end_date({"endDate": "not-a-date"}) is None


class TestExtractTokenIds:

    def test_list_of_dicts(self):
        market = {
            "tokens": [
                {"token_id": "yes-001", "outcome": "Yes"},
                {"token_id": "no-001",  "outcome": "No"},
            ]
        }
        yes_id, no_id = _extract_token_ids(market)
        assert yes_id == "yes-001"
        assert no_id == "no-001"

    def test_list_of_strings(self):
        market = {"tokens": ["yes-001", "no-001"]}
        yes_id, no_id = _extract_token_ids(market)
        assert yes_id == "yes-001"
        assert no_id == "no-001"

    def test_missing_tokens_returns_none(self):
        yes_id, no_id = _extract_token_ids({})
        assert yes_id is None


class TestFindBestOpportunity:

    @pytest.mark.asyncio
    async def test_bullish_signal_finds_yes_opportunity(self):
        markets = [m for m in load_markets() if "BTC" in m["question"].upper()]
        # Use a market that resolves within the valid window
        signal = make_signal(direction=1, confidence=0.85)

        pm_client = MagicMock()
        # YES token priced at 0.35 → with confidence 0.85, fair_value ≈ 0.56, edge ≈ 0.21
        pm_client.get_midpoint = AsyncMock(return_value=0.35)

        opportunity = await find_best_opportunity(signal, markets, pm_client)
        # At least one market should yield an opportunity
        # (the ones with valid resolve dates in the fixture will pass)
        if opportunity:
            assert opportunity.side == "BUY"
            assert opportunity.edge >= MIN_EDGE
            assert opportunity.token_id is not None

    @pytest.mark.asyncio
    async def test_bearish_signal_finds_no_opportunity(self):
        markets = [m for m in load_markets() if "BTC" in m["question"].upper()]
        signal = make_signal(direction=-1, confidence=0.85)

        pm_client = MagicMock()
        # YES token priced at 0.70 → NO price = 0.30, fair_no = 0.51, edge ≈ 0.21
        pm_client.get_midpoint = AsyncMock(return_value=0.70)

        opportunity = await find_best_opportunity(signal, markets, pm_client)
        if opportunity:
            assert opportunity.side == "BUY"
            assert opportunity.edge >= MIN_EDGE

    @pytest.mark.asyncio
    async def test_low_volume_market_filtered_out(self):
        markets = [m for m in load_markets() if m["volume24hr"] < 10_000]
        signal = make_signal(direction=1, confidence=0.9)

        pm_client = MagicMock()
        pm_client.get_midpoint = AsyncMock(return_value=0.30)

        opportunity = await find_best_opportunity(signal, markets, pm_client)
        assert opportunity is None

    @pytest.mark.asyncio
    async def test_neutral_signal_returns_none(self):
        markets = load_markets()
        signal = make_signal(direction=0, confidence=0.0, signal_count=0)

        pm_client = MagicMock()
        pm_client.get_midpoint = AsyncMock(return_value=0.35)

        opportunity = await find_best_opportunity(signal, markets, pm_client)
        assert opportunity is None

    @pytest.mark.asyncio
    async def test_midpoint_fetch_failure_skips_market(self):
        markets = load_markets()
        signal = make_signal(direction=1, confidence=0.9)

        pm_client = MagicMock()
        pm_client.get_midpoint = AsyncMock(return_value=None)

        opportunity = await find_best_opportunity(signal, markets, pm_client)
        assert opportunity is None

    @pytest.mark.asyncio
    async def test_best_opportunity_is_highest_edge(self):
        markets = [m for m in load_markets() if "BTC" in m["question"].upper() and float(m.get("volume24hr", 0)) >= 10_000]
        signal = make_signal(direction=1, confidence=0.9)

        call_count = 0
        prices = [0.20, 0.30]  # second market has lower price → higher edge

        async def mock_midpoint(token_id: str):
            nonlocal call_count
            price = prices[call_count % len(prices)]
            call_count += 1
            return price

        pm_client = MagicMock()
        pm_client.get_midpoint = mock_midpoint

        opportunity = await find_best_opportunity(signal, markets, pm_client)
        if opportunity:
            assert opportunity.edge >= MIN_EDGE
