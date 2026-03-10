"""
Central configuration — loaded from environment variables / .env file.
POLYMARKET_PRIVATE_KEY is never logged or exposed.
"""

import os
from dotenv import load_dotenv

load_dotenv()


def _get(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


def _get_float(key: str, default: float = 0.0) -> float:
    try:
        return float(os.environ.get(key, default))
    except (ValueError, TypeError):
        return default


def _get_int(key: str, default: int = 0) -> int:
    try:
        return int(os.environ.get(key, default))
    except (ValueError, TypeError):
        return default


def _get_bool(key: str, default: bool = True) -> bool:
    val = os.environ.get(key, str(default)).strip().lower()
    return val in ("1", "true", "yes")


# ── Polymarket ────────────────────────────────────────────────────────────────
POLYMARKET_PRIVATE_KEY: str = _get("POLYMARKET_PRIVATE_KEY")
POLYMARKET_FUNDER_ADDRESS: str = _get("POLYMARKET_FUNDER_ADDRESS")
POLYMARKET_HOST: str = _get("POLYMARKET_HOST", "https://clob.polymarket.com")
POLYMARKET_CHAIN_ID: int = _get_int("POLYMARKET_CHAIN_ID", 137)

# ── Binance (optional) ────────────────────────────────────────────────────────
BINANCE_API_KEY: str = _get("BINANCE_API_KEY")
BINANCE_API_SECRET: str = _get("BINANCE_API_SECRET")

# ── Telegram (optional) ───────────────────────────────────────────────────────
TELEGRAM_BOT_TOKEN: str = _get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID: str = _get("TELEGRAM_CHAT_ID")

# ── Risk management ───────────────────────────────────────────────────────────
MAX_POSITION_SIZE_USDC: float = _get_float("MAX_POSITION_SIZE_USDC", 500.0)
MAX_PORTFOLIO_PCT_PER_TRADE: float = _get_float("MAX_PORTFOLIO_PCT_PER_TRADE", 0.05)
DAILY_LOSS_CAP_USDC: float = _get_float("DAILY_LOSS_CAP_USDC", 200.0)
MAX_OPEN_POSITIONS: int = _get_int("MAX_OPEN_POSITIONS", 5)

# ── Mode ──────────────────────────────────────────────────────────────────────
DRY_RUN: bool = _get_bool("DRY_RUN", True)
LOG_LEVEL: str = _get("LOG_LEVEL", "INFO")


def validate() -> None:
    """Raise ValueError if mandatory config is missing."""
    if not POLYMARKET_PRIVATE_KEY:
        raise ValueError(
            "POLYMARKET_PRIVATE_KEY is not set. "
            "Copy .env.example to .env and fill in your credentials."
        )
    if not POLYMARKET_FUNDER_ADDRESS:
        raise ValueError(
            "POLYMARKET_FUNDER_ADDRESS is not set. "
            "Copy .env.example to .env and fill in your credentials."
        )
    if DRY_RUN:
        import structlog
        log = structlog.get_logger()
        log.warning(
            "dry_run_mode_active",
            message="DRY_RUN=true — no real orders will be placed",
        )
