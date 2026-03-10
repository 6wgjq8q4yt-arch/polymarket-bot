"""
Pytest configuration and shared fixtures.
"""

import os
import sys

# Ensure the project root is on the path for all tests
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

# Set minimal environment so config.py does not raise on import
os.environ.setdefault("POLYMARKET_PRIVATE_KEY", "0xdeadbeef" + "0" * 56)
os.environ.setdefault("POLYMARKET_FUNDER_ADDRESS", "0x" + "0" * 40)
os.environ.setdefault("DRY_RUN", "true")
os.environ.setdefault("MAX_POSITION_SIZE_USDC", "500")
os.environ.setdefault("MAX_PORTFOLIO_PCT_PER_TRADE", "0.05")
os.environ.setdefault("DAILY_LOSS_CAP_USDC", "200")
os.environ.setdefault("MAX_OPEN_POSITIONS", "5")
os.environ.setdefault("LOG_LEVEL", "WARNING")
