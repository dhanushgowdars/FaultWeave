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
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

import asyncpg

from .intelligence_live import LiveTelemetryBuffer
from .root_cause import ObservedEvidence, ServiceLog

LOG_WAIT_SECONDS = 4.0
LOG_SETTLE_SECONDS = 1.0
_ERROR_TYPE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,79}$")
# Workflow step -> (service that makes the call, service that is called).
STEP_CALLS = {
    "customer_login": ("gateway", "authentication"),
    "transfer_request": ("gateway", "transaction"),
    "payment_execution": ("transaction", "payment"),
    "account_commit": ("payment", "account"),
    "ledger_posting": ("payment", "ledger"),
}
# The last step of a payment has no SUCCEEDED event of its own. It ends here.
STEP_ENDS = {"transfer_completed": "payment_execution"}
# Who calls each service first. Used to name the caller of a slow service.
CALLERS = {called: caller for caller, called in STEP_CALLS.values()}
FINISHED_REQUEST = frozenset({"http_request_completed", "http_request_failed"})
DATABASE_ERRORS = (OSError, KeyError, TimeoutError, asyncpg.PostgresError, asyncpg.InterfaceError)

LogProbe = Callable[[str], Awaitable[None]]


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
        name = "auth" if service == "authentication" else service
        url = os.getenv(f"{name.upper()}_SERVICE_URL", f"http://{name}-service:8000")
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
        except DATABASE_ERRORS:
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
        except DATABASE_ERRORS:
            return None
        return {key: int(value) for key, value in row.items()}

    async def account_balances(self, numbers: list[str]) -> dict[str, dict[str, Any]] | None:
        """Read balances without the Account service, which may be the broken one."""
        try:
            connection = await self._connect()
            try:
                rows = await connection.fetch(
                    """SELECT account_number, balance_minor, currency
                       FROM accounts.account_records WHERE account_number = ANY($1::text[])""",
                    numbers,
                )
            finally:
                await connection.close()
        except DATABASE_ERRORS:
            return None
        return {row["account_number"]: dict(row) for row in rows}

    async def saved_case(self, idempotency_key: str) -> dict[str, str] | None:
        """Find the payment case Transaction saved for this key. Empty when there is none."""
        try:
            connection = await self._connect()
            try:
                row = await connection.fetchrow(
                    """SELECT id, state FROM transactions.transfer_workflows
                       WHERE idempotency_key = $1""",
                    idempotency_key,
                )
            finally:
                await connection.close()
        except DATABASE_ERRORS:
            return None
        return dict(row) if row else {}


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
        step = STEP_ENDS.get(step, step)
        if step not in STEP_CALLS:
            continue
        at = datetime.fromisoformat(str(event["timestamp"]).replace("Z", "+00:00"))
        if status == "STARTED":
            started[step] = at
        elif status in {"SUCCEEDED", "FAILED"} and step in started:
            result[step] = round((at - started[step]).total_seconds() * 1000, 3)
    return result


async def _wait_for(
    buffer: LiveTelemetryBuffer,
    run_id: str,
    request_id: str,
    complete: Callable[[list[dict[str, Any]]], bool],
) -> tuple[bool, list[dict[str, Any]]]:
    """Wait a limited time until this payment's logs satisfy ``complete``."""
    deadline = monotonic() + LOG_WAIT_SECONDS
    while True:
        events = [
            item for item in buffer.events_for_run(run_id) if item.get("request_id") == request_id
        ]
        if complete(events):
            return True, events
        if monotonic() >= deadline:
            return False, []
        await asyncio.sleep(0.2)


async def _failure_logs(
    buffer: LiveTelemetryBuffer,
    run_id: str,
    request_id: str,
    caller: str,
    called: str,
    log_probe: LogProbe,
) -> tuple[bool, list[dict[str, Any]]]:
    """Collect the logs of a failed call, with proof that logs are arriving.

    Only with that proof does a missing log from the called service really mean
    that the service logged nothing. The proof is the caller's own log of this
    call or, when the gateway is the caller, a later harmless request to the
    same service.
    """
    if caller == "gateway":
        before = len(buffer.events_for_run(f"setup-{run_id}"))
        await log_probe(called)

        def proven(_: list[dict[str, Any]]) -> bool:
            later = buffer.events_for_run(f"setup-{run_id}")[before:]
            return any(
                item.get("service") == called and item.get("event_type") in FINISHED_REQUEST
                for item in later
            )
    else:

        def proven(events: list[dict[str, Any]]) -> bool:
            return any(
                item.get("service") == caller and item.get("downstream_service") == called
                for item in events
            )

    available, _ = await _wait_for(buffer, run_id, request_id, proven)
    if not available:
        return False, []
    await asyncio.sleep(LOG_SETTLE_SECONDS)
    return await _wait_for(buffer, run_id, request_id, lambda _: True)


def _all_logged(first_calls: Iterable[str]) -> Callable[[list[dict[str, Any]]], bool]:
    """True once every call of the payment has its matching finished-request log."""

    def complete(events: list[dict[str, Any]]) -> bool:
        services = [item for item in events if item.get("service") != "gateway"]
        calls = Counter(list(first_calls))
        calls.update(item["downstream_service"] for item in services if _is_call(item))
        done = Counter(
            item.get("service") for item in services if item.get("event_type") in FINISHED_REQUEST
        )
        expected = {*first_calls, "payment", "account", "ledger"}
        return all(calls[name] and done[name] >= calls[name] for name in expected)

    return complete


def _is_call(event: dict[str, Any]) -> bool:
    return bool(event.get("downstream_service"))


def _own_times(events: list[dict[str, Any]]) -> dict[str, float]:
    """Each service's time for its requests, minus the time it waited for others."""
    own: Counter[str] = Counter()
    for item in events:
        latency = _number(item.get("latency_ms")) or 0.0
        if item.get("service") == "gateway":
            continue
        if _is_call(item):
            own[item["service"]] -= latency
        elif item.get("event_type") in FINISHED_REQUEST:
            own[item["service"]] += latency
    return {name: round(max(value, 0.0), 3) for name, value in own.items()}


async def collect_evidence(
    case: dict[str, Any],
    *,
    run_id: str,
    request_id: str,
    idempotency_key: str,
    buffer: LiveTelemetryBuffer,
    database: DemoDatabase,
    gateway_ms: dict[str, float],
    log_probe: LogProbe,
) -> ObservedEvidence:
    """``gateway_ms`` holds how long the gateway waited for each service it called."""
    if case.get("state") == "COMPLETED":
        return await _completed_evidence(
            run_id, request_id, idempotency_key, buffer, database, gateway_ms
        )
    failure = ((case.get("case_history") or {}).get("failures") or [{}])[-1]
    error = failure.get("error") or {}
    step = str(failure.get("step") or "")
    caller, called = STEP_CALLS.get(step, (None, None))

    # Look at the database first: a stuck request is only visible while it is stuck.
    activity = await database.service_activity(called) if called else None
    records = await database.payment_records(idempotency_key)
    available, events = (False, [])
    if caller and called:
        available, events = await _failure_logs(
            buffer, run_id, request_id, caller, called, log_probe
        )
    own = tuple(
        ServiceLog(
            status_code=item.get("status_code"),
            error_type=_error_type(item.get("error_type")),
            latency_ms=_number(item.get("latency_ms")),
        )
        for item in events
        if item.get("service") == called
        and item.get("event_type") in FINISHED_REQUEST
        and item.get("method") == "POST"
    )
    waits = [
        _number(item.get("latency_ms")) or 0.0
        for item in events
        if item.get("service") == called and _is_call(item)
    ]
    call = next(
        (
            _number(item.get("latency_ms"))
            for item in reversed(events)
            if item.get("service") == caller and item.get("downstream_service") == called
        ),
        None,
    )
    if caller == "gateway":
        call = gateway_ms.get(str(called))
    return ObservedEvidence(
        payment_completed=False,
        affected_service=called,
        calling_service=caller,
        status_code=error.get("http_status"),
        error_type=_error_type(error.get("error_type")),
        response_ms=call if call is not None else step_durations(case).get(step),
        logs_available=available,
        service_logs=own,
        downstream_ms=sum(waits) if available else None,
        requests_waiting_for_lock=(activity or {}).get("waiting_for_lock"),
        requests_in_progress=(activity or {}).get("in_progress"),
        open_connections=(activity or {}).get("open_connections"),
        record_saved=(records["ledger_records"] > 0) if records is not None else None,
        money_moved=(records["transfers"] > 0) if records is not None else None,
    )


async def _completed_evidence(
    run_id: str,
    request_id: str,
    idempotency_key: str,
    buffer: LiveTelemetryBuffer,
    database: DemoDatabase,
    gateway_ms: dict[str, float],
) -> ObservedEvidence:
    """Find the slowest service by its own time, not by who was waiting for whom."""
    records = await database.payment_records(idempotency_key)
    available, events = await _wait_for(buffer, run_id, request_id, _all_logged(gateway_ms))
    own = _own_times(events) if available else None
    slowest = max(own, key=own.get) if own else None
    mine = [item for item in events if item.get("service") == slowest]
    waited = sum(_number(item.get("latency_ms")) or 0.0 for item in mine if _is_call(item))
    logs = tuple(
        ServiceLog(
            status_code=item.get("status_code"),
            error_type=_error_type(item.get("error_type")),
            latency_ms=_number(item.get("latency_ms")),
        )
        for item in mine
        if item.get("event_type") in FINISHED_REQUEST
    )
    return ObservedEvidence(
        payment_completed=True,
        affected_service=slowest,
        calling_service=CALLERS.get(slowest or ""),
        response_ms=sum(item.latency_ms or 0.0 for item in logs) if own else None,
        logs_available=available,
        service_logs=logs,
        downstream_ms=waited if own else None,
        own_ms=own,
        total_ms=round(sum(gateway_ms.values()), 3),
        record_saved=(records["ledger_records"] > 0) if records is not None else None,
        money_moved=(records["transfers"] > 0) if records is not None else None,
    )
