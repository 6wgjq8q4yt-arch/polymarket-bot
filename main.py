"""
Polymarket On-Chain Signal Trading Bot
=======================================
Entry point — starts all async tasks and runs the main event loop.

Architecture:
  - WebSocket tasks (liquidations, whale trades) run forever, feeding the aggregator
  - REST polling tasks (futures, bgeometrics) run on fixed intervals
  - Decision loop runs every 15s: signal → opportunity → order
  - Exit loop runs every 60s: check open positions for exit conditions
  - Reporting loop runs every 5m: Telegram status report

Environment variables: see .env.example
"""

import asyncio
import signal as os_signal
import sys
import time

import config
from utils.logger import setup_logging, get_logger
from utils.notifier import TelegramNotifier
from polymarket.client import PolymarketClient
from polymarket.order_manager import OrderManager
from polymarket.position_tracker import PositionTracker
from risk.risk_manager import RiskManager
from signals.signal_aggregator import SignalAggregator
from strategy.exit_manager import should_exit
from strategy.signal_to_trade import evaluate_signal

import signals.binance_liquidations as binance_liquidations
import signals.binance_spot_signals as binance_spot
import signals.binance_futures_signals as binance_futures
import signals.bgeometrics_signals as bgeometrics

setup_logging()
log = get_logger("main")

DECISION_LOOP_INTERVAL = 15    # seconds
EXIT_LOOP_INTERVAL = 60        # seconds
REPORTING_LOOP_INTERVAL = 300  # 5 minutes


async def decision_loop(
    pm_client: PolymarketClient,
    aggregator: SignalAggregator,
    risk_manager: RiskManager,
    order_manager: OrderManager,
    notifier: TelegramNotifier,
) -> None:
    """Main decision loop — runs every 15 seconds."""
    log.info("decision_loop_started", interval_seconds=DECISION_LOOP_INTERVAL)

    while True:
        await asyncio.sleep(DECISION_LOOP_INTERVAL)

        if risk_manager.kill_switch_active:
            log.debug("decision_loop_kill_switch_active")
            continue

        try:
            signal = aggregator.get_current_signal()
            trade_plan = await evaluate_signal(signal, pm_client, risk_manager)

            if trade_plan is None:
                continue

            position = await order_manager.open_position(
                trade_plan.opportunity,
                trade_plan.size_usdc,
            )
            if position is None:
                continue

            risk_manager.record_position_opened(trade_plan.size_usdc)
            await notifier.send_trade_alert(
                trade_plan.opportunity,
                trade_plan.size_usdc,
                {"order_id": position.order_id},
            )

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error("decision_loop_error", error=str(exc), exc_info=True)


async def exit_loop(
    pm_client: PolymarketClient,
    risk_manager: RiskManager,
    order_manager: OrderManager,
    tracker: PositionTracker,
    notifier: TelegramNotifier,
) -> None:
    """Position monitoring loop — checks exits every 60 seconds."""
    log.info("exit_loop_started", interval_seconds=EXIT_LOOP_INTERVAL)

    while True:
        await asyncio.sleep(EXIT_LOOP_INTERVAL)

        positions = tracker.get_all()
        if not positions:
            continue

        for position in positions:
            try:
                current_price = await pm_client.get_midpoint(position.token_id)
                if current_price is None:
                    log.warning("exit_loop_no_midpoint", order_id=position.order_id)
                    continue

                exit_now, reason = should_exit(position, current_price)
                if not exit_now:
                    continue

                pnl = await order_manager.close_position(position, reason)
                risk_manager.record_position_closed(pnl)
                await notifier.send_exit_alert(position, current_price, reason, pnl)

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.error(
                    "exit_loop_error",
                    order_id=position.order_id,
                    error=str(exc),
                    exc_info=True,
                )


async def reporting_loop(
    notifier: TelegramNotifier,
    risk_manager: RiskManager,
    aggregator: SignalAggregator,
    tracker: PositionTracker,
) -> None:
    """Periodic Telegram status report every 5 minutes."""
    log.info("reporting_loop_started", interval_seconds=REPORTING_LOOP_INTERVAL)

    while True:
        await asyncio.sleep(REPORTING_LOOP_INTERVAL)
        try:
            await notifier.send_status_report(
                daily_pnl=risk_manager.daily_pnl,
                open_positions=tracker.count(),
                signal_summary=aggregator.get_summary(),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error("reporting_loop_error", error=str(exc))


async def kill_switch_handler(
    pm_client: PolymarketClient,
    risk_manager: RiskManager,
    notifier: TelegramNotifier,
    reason: str,
) -> None:
    """Activate kill switch: cancel all orders and alert operator."""
    risk_manager.activate_kill_switch(reason)
    await pm_client.cancel_all_orders()
    await notifier.send_kill_switch_alert(reason)


async def main() -> None:
    # ── Validate config ────────────────────────────────────────────────────────
    try:
        config.validate()
    except ValueError as exc:
        log.critical("config_validation_failed", error=str(exc))
        sys.exit(1)

    log.info(
        "bot_starting",
        dry_run=config.DRY_RUN,
        max_position_usdc=config.MAX_POSITION_SIZE_USDC,
        daily_loss_cap_usdc=config.DAILY_LOSS_CAP_USDC,
        max_open_positions=config.MAX_OPEN_POSITIONS,
    )

    # ── Initialize modules ─────────────────────────────────────────────────────
    pm_client = PolymarketClient()
    tracker = PositionTracker()
    order_manager = OrderManager(pm_client, tracker)
    risk_manager = RiskManager()
    aggregator = SignalAggregator()
    notifier = TelegramNotifier()

    # ── Graceful shutdown handler ──────────────────────────────────────────────
    loop = asyncio.get_running_loop()
    shutdown_event = asyncio.Event()

    def _handle_signal(sig_num):
        log.info("shutdown_signal_received", signal=sig_num)
        shutdown_event.set()

    for sig in (os_signal.SIGINT, os_signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_signal, sig)
        except (NotImplementedError, OSError):
            pass  # Windows doesn't support add_signal_handler for all signals

    # ── Launch all tasks ───────────────────────────────────────────────────────
    tasks = [
        asyncio.create_task(
            binance_liquidations.stream(aggregator),
            name="liquidations_ws",
        ),
        asyncio.create_task(
            binance_spot.stream_whale_trades(aggregator),
            name="whale_trades_ws",
        ),
        asyncio.create_task(
            binance_futures.poll_loop(aggregator),
            name="futures_rest",
        ),
        asyncio.create_task(
            bgeometrics.poll_loop(aggregator),
            name="bgeometrics_rest",
        ),
        asyncio.create_task(
            decision_loop(pm_client, aggregator, risk_manager, order_manager, notifier),
            name="decision_loop",
        ),
        asyncio.create_task(
            exit_loop(pm_client, risk_manager, order_manager, tracker, notifier),
            name="exit_loop",
        ),
        asyncio.create_task(
            reporting_loop(notifier, risk_manager, aggregator, tracker),
            name="reporting_loop",
        ),
    ]

    log.info("all_tasks_started", task_count=len(tasks))

    # Monitor tasks for unexpected failures
    async def watchdog():
        while not shutdown_event.is_set():
            await asyncio.sleep(10)
            for task in tasks:
                if task.done() and not task.cancelled():
                    exc = task.exception()
                    if exc is not None:
                        log.critical(
                            "task_crashed",
                            task=task.get_name(),
                            error=str(exc),
                        )
                        await kill_switch_handler(
                            pm_client,
                            risk_manager,
                            notifier,
                            f"task_crashed:{task.get_name()}",
                        )
                        shutdown_event.set()
                        return

    watchdog_task = asyncio.create_task(watchdog(), name="watchdog")

    # Wait for shutdown signal
    await shutdown_event.wait()
    log.info("shutdown_initiated")

    # Cancel all tasks
    for task in [*tasks, watchdog_task]:
        task.cancel()

    await asyncio.gather(*tasks, watchdog_task, return_exceptions=True)
    log.info("bot_stopped")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
