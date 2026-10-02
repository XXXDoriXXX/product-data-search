import logging
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal

import structlog

_trace_id: ContextVar[str | None] = ContextVar("trace_id", default=None)
_cost: ContextVar["CostLedger | None"] = ContextVar("cost_ledger", default=None)


@dataclass
class CostLedger:
    items: list[tuple[str, Decimal]] = field(default_factory=list)

    def add(self, item: str, usd: float | Decimal) -> None:
        self.items.append((item, Decimal(str(usd))))

    @property
    def total(self) -> Decimal:
        return sum((usd for _, usd in self.items), Decimal("0"))

    def breakdown(self) -> dict[str, float]:
        result: dict[str, Decimal] = {}
        for item, usd in self.items:
            result[item] = result.get(item, Decimal("0")) + usd
        return {k: float(v) for k, v in result.items()}


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            _add_trace_id,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level)),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def _add_trace_id(
    _logger: object, _method: str, event_dict: structlog.typing.EventDict
) -> structlog.typing.EventDict:
    trace_id = _trace_id.get()
    if trace_id and "trace_id" not in event_dict:
        event_dict["trace_id"] = trace_id
    return event_dict


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name)
    return logger


def current_trace_id() -> str | None:
    return _trace_id.get()


def current_cost() -> CostLedger | None:
    return _cost.get()


def record_cost(item: str, usd: float | Decimal) -> None:
    ledger = _cost.get()
    if ledger is not None and usd:
        ledger.add(item, usd)


@contextmanager
def request_scope(trace_id: str | None = None) -> Iterator[tuple[str, CostLedger]]:
    tid = trace_id or uuid.uuid4().hex
    ledger = CostLedger()
    trace_token = _trace_id.set(tid)
    cost_token = _cost.set(ledger)
    try:
        yield tid, ledger
    finally:
        _trace_id.reset(trace_token)
        _cost.reset(cost_token)
