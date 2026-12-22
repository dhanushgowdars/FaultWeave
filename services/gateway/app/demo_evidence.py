"""Collect observable facts for the diagnosis, read only.

Sources: the saved payment case, structured service logs delivered by the
telemetry bridge, and general PostgreSQL activity counters. Error text, lock
keys, query text, scenario data and fault control data are never read here.
"""

from __future__ import annotations

import asyncio
import os
import re
import socket
from datetime import datetime
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

import asyncpg

from .intelligence_live import LiveTelemetryBuffer
from .root_cause import SLOW_MS, ObservedEvidence, ServiceLog

LOG_WAIT_SECONDS = 4.0
LOG_SETTLE_SECONDS = 1.0
_ERROR_TYPE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,79}$")
# Workflow step -> (service that makes the call, service that is called).
STEP_CALLS = {
    "payment_execution": ("transaction", "payment"),
    "account_commit": ("payment", "account"),
    "ledger_posting": ("payment", "ledger"),
}


class DemoDatabase:
    """Short read-only PostgreSQL checks. Returns None when a check is impossible."""

    async def _connect(self) -> asyncpg.Connection:
        url = os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://", 1)
        return await asyncpg.connect(
            url,
            timeout=3,
            command_timeout=3,
            server_settings={"default_transaction_read_only": "on"},
        )

    @staticmethod
    def _address(service: str) -> str:
        url = os.getenv(f"{service.upper()}_SERVICE_URL", f"http://{service}-service:8000")
        return socket.gethostbyname(urlsplit(url).hostname or "")

    async def service_activity(self, service: str) -> dict[str, int] | None:
        """Keep the lower of two samples, so a brief health check is not evidence."""
        first = await self._activity_sample(service)
        await asyncio.sleep(0.3)
        second = await self._activity_sample(service)
        if first is None or second is None:
            return None
        return {key: min(first[key], second[key]) for key in first}

    async def _activity_sample(self, service: str) -> dict[str, int] | None:
        """Count one service's connections. Deliberately excludes keys and query text."""
        try:
            address = await asyncio.to_thread(self._address, service)
            connection = await self._connect()
            try:
                row = await connection.fetchrow(
                    """SELECT count(*) AS open_connections,
                              count(*) FILTER (WHERE state = 'active') AS in_progress,
                              count(*) FILTER (
                                  WHERE state = 'active' AND wait_event_type = 'Lock'
                              ) AS waiting_for_lock
                       FROM pg_stat_activity
                       WHERE datname = current_database() AND client_addr = $1::text::inet""",
                    address,
                )
            finally:
                await connection.close()
        except (OSError, KeyError, TimeoutError, asyncpg.PostgresError, asyncpg.InterfaceError):
            return None
        return {key: int(value) for key, value in row.items()}

    async def payment_records(self, idempotency_key: str) -> dict[str, int] | None:
        """Count money movements and Ledger records for this one payment only."""
        try:
            connection = await self._connect()
            try:
                row = await connection.fetchrow(
                    """SELECT count(DISTINCT t.id) AS transfers,
                              count(DISTINCT p.id) AS ledger_records
                       FROM accounts.transfers t
                       LEFT JOIN ledger.transfer_postings p ON p.id = t.id
                       WHERE t.idempotency_key = $1""",
                    idempotency_key,
                )
            finally:
                await connection.close()
        except (OSError, KeyError, TimeoutError, asyncpg.PostgresError, asyncpg.InterfaceError):
            return None
        return {key: int(value) for key, value in row.items()}


def _error_type(value: Any) -> str | None:
    text = str(value or "")
    return text if _ERROR_TYPE.fullmatch(text) else None


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def step_durations(evidence: dict[str, Any]) -> dict[str, float]:
    """Milliseconds from the last STARTED event to the outcome of each step."""
    started: dict[str, datetime] = {}
    result: dict[str, float] = {}
    for event in evidence.get("timeline") or evidence.get("events") or []:
        step, status = event.get("step"), event.get("status")
        if step not in STEP_CALLS:
            continue
        at = datetime.fromisoformat(str(event["timestamp"]).replace("Z", "+00:00"))
        if status == "STARTED":
            started[step] = at
        elif status in {"SUCCEEDED", "FAILED"} and step in started:
            result[step] = round((at - started[step]).total_seconds() * 1000, 3)
    return result


async def _wait_for_logs(
    buffer: LiveTelemetryBuffer, run_id: str, request_id: str, caller: str, called: str
) -> tuple[bool, list[dict[str, Any]]]:
    """Wait until the caller's own log of this call arrives.

    That log proves the bridge is delivering, so a missing log from the called
    service then really means the service logged nothing.
    """

    def this_payment() -> list[dict[str, Any]]:
        events = buffer.events_for_run(run_id)
        return [item for item in events if item.get("request_id") == request_id]

    def seen(events: list[dict[str, Any]]) -> bool:
        return any(
            item.get("service") == caller and item.get("downstream_service") == called
            for item in events
        )

    deadline = monotonic() + LOG_WAIT_SECONDS
    while True:
        if seen(this_payment()):
            await asyncio.sleep(LOG_SETTLE_SECONDS)
            return True, this_payment()
        if monotonic() >= deadline:
            return False, []
        await asyncio.sleep(0.2)


async def collect_evidence(
    case: dict[str, Any],
    *,
    run_id: str,
    request_id: str,
    idempotency_key: str,
    buffer: LiveTelemetryBuffer,
    database: DemoDatabase,
) -> ObservedEvidence:
    completed = case.get("state") == "COMPLETED"
    durations = step_durations(case)
    failure = ((case.get("case_history") or {}).get("failures") or [{}])[-1]
    error = failure.get("error") or {}
    if completed:
        # The last two calls are inside payment_execution, so judge them first.
        inner = {k: v for k, v in durations.items() if k != "payment_execution"}
        slowest = max(inner, key=inner.get, default=None)
        outer = durations.get("payment_execution", 0.0)
        if (inner.get(slowest, 0.0) < SLOW_MS) and outer - sum(inner.values()) >= SLOW_MS:
            slowest = "payment_execution"
        step = slowest
    else:
        step = failure.get("step")
    caller, called = STEP_CALLS.get(step or "", (None, None))

    # Look at the database first: a stuck request is only visible while it is stuck.
    activity = await database.service_activity(called) if called else None
    records = await database.payment_records(idempotency_key)
    available, events = (False, [])
    if caller and called:
        available, events = await _wait_for_logs(buffer, run_id, request_id, caller, called)

    own = [
        ServiceLog(
            status_code=item.get("status_code"),
            error_type=_error_type(item.get("error_type")),
            latency_ms=_number(item.get("latency_ms")),
        )
        for item in events
        if item.get("service") == called
        and item.get("event_type") in {"http_request_completed", "http_request_failed"}
        and item.get("method") == "POST"
    ]
    downstream = [
        _number(item.get("latency_ms")) or 0.0
        for item in events
        if item.get("service") == called and item.get("downstream_service")
    ]
    call = next(
        (
            _number(item.get("latency_ms"))
            for item in reversed(events)
            if item.get("service") == caller and item.get("downstream_service") == called
        ),
        None,
    )
    return ObservedEvidence(
        payment_completed=completed,
        affected_service=called,
        calling_service=caller,
        status_code=error.get("http_status") if not completed else None,
        error_type=_error_type(error.get("error_type")) if not completed else None,
        response_ms=call if call is not None else durations.get(step or ""),
        logs_available=available,
        service_logs=tuple(own),
        downstream_ms=sum(downstream) if available else None,
        requests_waiting_for_lock=(activity or {}).get("waiting_for_lock"),
        requests_in_progress=(activity or {}).get("in_progress"),
        open_connections=(activity or {}).get("open_connections"),
        record_saved=(records["ledger_records"] > 0) if records is not None else None,
    )
