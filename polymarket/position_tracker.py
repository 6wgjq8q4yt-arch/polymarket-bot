"""
In-memory position tracker with dry-run JSONL persistence.
"""

import json
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from threading import Lock
from typing import Dict, List, Optional

import config
from utils.logger import get_logger

log = get_logger("position_tracker")

DRY_RUN_LOG = Path("dry_run_results.jsonl")


@dataclass
class OpenPosition:
    order_id: str
    token_id: str
    side: str
    entry_price: float
    size_shares: float
    size_usdc: float
    entry_time: float
    market_end_time: float
    market_id: str
    question: str

    @property
    def entry_datetime(self):
        from datetime import datetime, timezone
        return datetime.fromtimestamp(self.entry_time, tz=timezone.utc).isoformat()


class PositionTracker:
    """
    Stores open positions in memory and appends closed positions to a JSONL file.
    Thread-safe.
    """

    def __init__(self):
        self._lock = Lock()
        self._positions: Dict[str, OpenPosition] = {}  # order_id → position

    def add_position(self, position: OpenPosition) -> None:
        with self._lock:
            self._positions[position.order_id] = position
            log.info(
                "position_opened",
                order_id=position.order_id,
                token_id=position.token_id,
                entry_price=position.entry_price,
                size_usdc=position.size_usdc,
                question=position.question[:60],
            )

    def remove_position(self, order_id: str) -> Optional[OpenPosition]:
        with self._lock:
            return self._positions.pop(order_id, None)

    def get_all(self) -> List[OpenPosition]:
        with self._lock:
            return list(self._positions.values())

    def count(self) -> int:
        with self._lock:
            return len(self._positions)

    def mark_closed(
        self,
        position: OpenPosition,
        exit_price: float,
        reason: str,
    ) -> float:
        """
        Compute P&L and write to dry_run_results.jsonl if in dry-run mode.
        Returns realized P&L in USDC.
        """
        pnl_per_share = exit_price - position.entry_price
        pnl_usdc = pnl_per_share * position.size_shares

        log.info(
            "position_closed",
            order_id=position.order_id,
            entry_price=position.entry_price,
            exit_price=exit_price,
            pnl_usdc=round(pnl_usdc, 4),
            reason=reason,
        )

        if config.DRY_RUN:
            record = {
                "event": "closed",
                "order_id": position.order_id,
                "token_id": position.token_id,
                "question": position.question,
                "entry_price": position.entry_price,
                "exit_price": exit_price,
                "size_shares": position.size_shares,
                "size_usdc": position.size_usdc,
                "pnl_usdc": round(pnl_usdc, 4),
                "reason": reason,
                "entry_time": position.entry_datetime,
                "exit_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "hold_seconds": round(time.time() - position.entry_time),
            }
            try:
                with DRY_RUN_LOG.open("a") as f:
                    f.write(json.dumps(record) + "\n")
            except OSError as exc:
                log.warning("dry_run_log_write_failed", error=str(exc))

        return pnl_usdc

    def log_simulated_open(self, position: OpenPosition, order_result: dict) -> None:
        """Write an 'opened' record to dry_run_results.jsonl."""
        if not config.DRY_RUN:
            return
        record = {
            "event": "opened",
            "order_id": position.order_id,
            "token_id": position.token_id,
            "question": position.question,
            "entry_price": position.entry_price,
            "size_shares": position.size_shares,
            "size_usdc": position.size_usdc,
            "entry_time": position.entry_datetime,
            "simulated": True,
        }
        try:
            with DRY_RUN_LOG.open("a") as f:
                f.write(json.dumps(record) + "\n")
        except OSError as exc:
            log.warning("dry_run_log_write_failed", error=str(exc))
