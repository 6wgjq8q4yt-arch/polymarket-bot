# Polymarket On-Chain Signal Trading Bot

An automated trading bot for [Polymarket](https://polymarket.com) that exploits an informational
edge: Bitcoin on-chain signals (exchange flows, whale movements, funding rates) precede price
movements by 10–35 minutes, and Polymarket integrates this information with additional lag.

**Zero paid API dependencies.** The bot operates entirely on free public endpoints.

---

## How It Works

```
On-Chain Signal Detected (Binance / BGeometrics)
       │
       ▼
SignalAggregator (weighted composite: liquidations 30%, whale trades 25%, ...)
       │
       ▼  confidence ≥ 0.65 + ≥ 2 converging sources
       ▼
PolymarketScanner → finds mis-priced BTC market (edge ≥ 12%)
       │
       ▼
Kelly Sizing (fractional 25%) → position size in USDC
       │
       ▼
RiskManager.pre_trade_check() → 8 non-bypassable guardrails
       │
       ▼
PolymarketClient.place_limit_order() → order on CLOB
       │
       ▼
ExitManager (every 60s) → take profit / stop loss / time exit
```

---

## Free Data Sources

| Signal                  | Source                                    | Auth Required |
|-------------------------|-------------------------------------------|---------------|
| BTC price real-time     | Binance WebSocket `btcusdt@trade`         | None          |
| Whale trades (spot)     | Binance WebSocket `btcusdt@aggTrade`      | None          |
| Liquidations            | Binance Futures WebSocket `forceOrder`    | None          |
| Funding rate            | Binance Futures REST `/fapi/v1/fundingRate` | None        |
| Open interest           | Binance Futures REST `/futures/data/openInterestHist` | None |
| Long/short ratio        | Binance Futures REST `globalLongShortAccountRatio` | None |
| SOPR                    | BGeometrics `/api/bitcoin/sopr/`          | None          |
| Exchange net flow       | BGeometrics `/api/bitcoin/exchanges/netflow/` | None     |
| Exchange reserve        | BGeometrics `/api/bitcoin/exchanges/reserve/` | None    |
| Polymarket markets      | Gamma API `/markets`                      | None          |
| Polymarket order book   | CLOB API `/book`, `/midpoint`             | None          |

---

## Prerequisites

- Python 3.11+
- A Polygon wallet with:
  - USDC approved on Polymarket
  - ~2 MATIC for gas (~$0.01/tx)
- No paid API subscriptions required

---

## Installation

```bash
git clone <repo-url>
cd polymarket_bot
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and set at minimum:
```env
POLYMARKET_PRIVATE_KEY=0x<your-polygon-private-key>
POLYMARKET_FUNDER_ADDRESS=0x<your-wallet-address>
```

---

## Configuration

| Variable                   | Default  | Description                                      |
|----------------------------|----------|--------------------------------------------------|
| `POLYMARKET_PRIVATE_KEY`   | —        | **Required.** Polygon EOA private key            |
| `POLYMARKET_FUNDER_ADDRESS`| —        | **Required.** Wallet address (used for orders)   |
| `POLYMARKET_HOST`          | `https://clob.polymarket.com` | CLOB endpoint        |
| `POLYMARKET_CHAIN_ID`      | `137`    | Polygon mainnet                                  |
| `BINANCE_API_KEY`          | *(empty)*| Optional — only needed above public rate limits  |
| `TELEGRAM_BOT_TOKEN`       | *(empty)*| Optional — for trade alerts                      |
| `TELEGRAM_CHAT_ID`         | *(empty)*| Optional — Telegram chat/channel ID              |
| `MAX_POSITION_SIZE_USDC`   | `500`    | Hard cap per single position                     |
| `MAX_PORTFOLIO_PCT_PER_TRADE` | `0.05`| Max % of bankroll per trade                     |
| `DAILY_LOSS_CAP_USDC`      | `200`    | Kill switch triggers at this daily loss          |
| `MAX_OPEN_POSITIONS`       | `5`      | Maximum concurrent open positions                |
| `DRY_RUN`                  | `true`   | Simulate orders without placing them             |
| `LOG_LEVEL`                | `INFO`   | `DEBUG` / `INFO` / `WARNING` / `ERROR`           |

---

## Running the Bot

### Step 1 — Verify connectivity (dry run)

```bash
# Check Polymarket connection
python -c "
from polymarket.client import PolymarketClient
import asyncio
c = PolymarketClient()
markets = asyncio.run(c.get_btc_markets())
print(f'Found {len(markets)} BTC markets')
"
```

### Step 2 — Run in simulation mode (recommended: minimum 48 hours)

```bash
DRY_RUN=true python main.py
```

All trade decisions are logged. Simulated P&L is tracked in `dry_run_results.jsonl`.

### Step 3 — Review results

```bash
# Summarize simulated trades
python -c "
import json
from pathlib import Path
records = [json.loads(l) for l in Path('dry_run_results.jsonl').read_text().splitlines() if l.strip()]
closed = [r for r in records if r['event'] == 'closed']
total_pnl = sum(r['pnl_usdc'] for r in closed)
wins = sum(1 for r in closed if r['pnl_usdc'] > 0)
print(f'Trades: {len(closed)} | Wins: {wins} | Total P&L: \${total_pnl:.2f}')
"
```

### Step 4 — Go live (after validation)

```bash
DRY_RUN=false python main.py
```

---

## Signal Logic

### Signal Sources & Weights

| Source           | Weight | Trigger Conditions                                        |
|------------------|--------|-----------------------------------------------------------|
| Liquidations     | 30%    | >$50M longs liquidated (bullish) / >$30M shorts (bearish) |
| Whale Trades     | 25%    | Net BTC flow >±50 BTC in 10 minutes                      |
| Funding Rate     | 20%    | >+0.01% (bearish) / <-0.005% (bullish)                   |
| Long/Short Ratio | 10%    | >1.8 (bearish) / <0.7 (bullish)                          |
| OI Delta         | 10%    | >+5% in 1h (bearish) / <-5% (bullish)                    |
| SOPR             | 5%     | <0.98 (bullish) / >1.05 (bearish)                        |

### Trade Entry Conditions

A trade is entered when ALL of the following are true:
- Weighted composite score exceeds ±0.15 threshold
- Signal confidence ≥ 0.65
- At least 2 sources converge (exception: liquidations alone with confidence > 0.80)
- Market edge ≥ 12% (accounts for 2% Polymarket fees + margin)
- Market 24h volume ≥ $10,000
- Market resolves in 2 hours – 7 days

### Trade Exit Conditions (checked every 60 seconds)

| Condition              | Action       |
|------------------------|--------------|
| Resolution < 10 min    | Exit immediately |
| Price gain > 0.15      | Take profit  |
| Price loss > 0.08      | Stop loss    |
| Held > 4 hours         | Time exit    |

---

## Risk Management

All checks in `RiskManager.pre_trade_check()` are non-bypassable:

1. Kill switch not active
2. Daily loss < $200 (configurable)
3. Open positions < 5 (configurable)
4. Position size ≥ $10
5. Position size ≤ $500 (configurable)
6. Edge ≥ 0.12
7. Market volume ≥ $10,000
8. Market does not resolve within 2 hours
9. Market does not resolve in more than 7 days

The kill switch auto-activates when the daily loss cap is breached. It can be manually
deactivated by calling `risk_manager.deactivate_kill_switch()`.

---

## Project Structure

```
polymarket_bot/
├── main.py                          # Entry point, async task orchestration
├── config.py                        # Environment variable loading
├── requirements.txt
├── .env.example                     # Configuration template
│
├── signals/
│   ├── base_signal.py               # SignalUpdate dataclass
│   ├── binance_spot_signals.py      # Whale trades (aggTrade WS + klines REST)
│   ├── binance_futures_signals.py   # Funding rate, OI, long/short ratio (REST)
│   ├── binance_liquidations.py      # Liquidations (forceOrder WS)
│   ├── bgeometrics_signals.py       # SOPR, exchange flows (REST, 15m interval)
│   └── signal_aggregator.py        # Weighted composite + CompositeSignal
│
├── polymarket/
│   ├── client.py                    # CLOB + Gamma API wrapper
│   ├── market_scanner.py            # Signal → TradeOpportunity mapping
│   ├── order_manager.py             # Order placement + position lifecycle
│   └── position_tracker.py         # In-memory position store + JSONL logging
│
├── strategy/
│   ├── signal_to_trade.py           # Full pipeline: signal → TradePlan
│   ├── kelly_sizing.py              # Fractional Kelly position sizing
│   └── exit_manager.py             # Exit condition evaluation
│
├── risk/
│   └── risk_manager.py             # Non-bypassable guardrails + kill switch
│
├── utils/
│   ├── logger.py                    # Structured JSON logging (structlog)
│   └── notifier.py                 # Telegram alerts (optional)
│
└── tests/
    ├── conftest.py
    ├── test_signal_aggregator.py
    ├── test_kelly_sizing.py
    ├── test_risk_manager.py
    ├── test_market_scanner.py
    ├── test_liquidation_tracker.py
    └── fixtures/
        ├── sample_markets.json
        ├── sample_liquidations.json
        └── sample_futures.json
```

---

## Running Tests

```bash
pip install pytest pytest-asyncio pytest-mock
pytest -v
```

---

## Security Notes

- `POLYMARKET_PRIVATE_KEY` is scrubbed from all log output
- Never commit your `.env` file (it's in `.gitignore`)
- Keep ~2 MATIC in the wallet for Polygon gas fees
- Start with a small bankroll during validation (e.g. $200 USDC)
- `DRY_RUN=true` is the default — you must explicitly set `DRY_RUN=false` for live trading

---

## Graceful Degradation

- If BGeometrics is unreachable, the bot continues on Binance signals only
- If any WebSocket disconnects, it reconnects with exponential backoff (5s → 10s → 20s → ... → 60s)
- Signals expire after 20 minutes — no stale data influences decisions
- Any crashed async task triggers the kill switch and halts trading

---

## Deployment

### Option A — Docker (recommended)

**1. One-command deploy on a fresh Ubuntu VPS:**

```bash
curl -fsSL https://raw.githubusercontent.com/<user>/polymarket-bot/main/deploy.sh | \
  bash -s -- https://github.com/<user>/polymarket-bot.git --env /path/to/.env
```

Or manually:

```bash
git clone https://github.com/<user>/polymarket-bot.git /opt/polymarket-bot
cd /opt/polymarket-bot
cp .env.example .env   # then fill in credentials
make deploy
```

**Useful commands:**

```bash
make logs       # stream live logs
make stop       # stop the container
make restart    # restart without rebuild
make dry-run    # force DRY_RUN=true regardless of .env
make test       # run unit tests
```

**2. Manual Docker:**

```bash
docker compose up -d --build   # start in background
docker compose logs -f         # follow logs
docker compose down            # stop
```

---

### Option B — systemd (no Docker)

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Create a dedicated user
useradd --system --shell /bin/false botuser

# 3. Copy project files
cp -r . /opt/polymarket-bot
cp .env.example /opt/polymarket-bot/.env
# Edit /opt/polymarket-bot/.env with your credentials

# 4. Install and enable service
cp polymarket-bot.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now polymarket-bot

# 5. Follow logs
journalctl -u polymarket-bot -f
```

---

### Security checklist before going live

- [ ] `.env` is **never** committed to git (check `git status`)
- [ ] `DRY_RUN=true` for minimum 48 hours of simulation
- [ ] `DAILY_LOSS_CAP_USDC` set to a value you can afford to lose
- [ ] Wallet holds only trading capital + ~2 MATIC for gas
- [ ] Telegram alerts configured (`TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`)

---

## Disclaimer

This software is for educational and research purposes. Prediction market trading involves
significant financial risk. Past signal performance does not guarantee future results. Always
validate in dry-run mode before risking real capital.
