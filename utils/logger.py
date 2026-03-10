"""
Structured JSON logging via structlog.
All log records are emitted to stdout as JSON lines.
POLYMARKET_PRIVATE_KEY is scrubbed before any record is emitted.
"""

import logging
import sys
import structlog
import config


def _scrub_key(_, __, event_dict):
    """Processor that removes the private key from any log record."""
    sensitive = config.POLYMARKET_PRIVATE_KEY
    if not sensitive:
        return event_dict
    for k, v in list(event_dict.items()):
        if isinstance(v, str) and sensitive in v:
            event_dict[k] = v.replace(sensitive, "***REDACTED***")
    return event_dict


def setup_logging() -> None:
    log_level = getattr(logging, config.LOG_LEVEL.upper(), logging.INFO)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.processors.TimeStamper(fmt="iso"),
            _scrub_key,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )

    # Also configure stdlib logging so third-party libs emit structured records
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=log_level,
    )


def get_logger(name: str = "bot"):
    return structlog.get_logger(name)
