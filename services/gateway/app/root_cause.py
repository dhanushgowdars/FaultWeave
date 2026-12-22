"""Evidence-based root-cause rules for one payment.

These are plain rules, not the trained AI model. The only input is
``ObservedEvidence``: a closed list of facts that any operator could observe.
It has no field for a scenario, a fault identity, a control file or free error
text, so none of those can influence the answer.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

METHOD = "EVIDENCE_RULES"
QUICK_MS = 1000.0
# A healthy service's own time was at most 0.67 s on the demo laptop (33 payments);
# a slow one was at least 1.5 s.
SLOW_MS = 1200.0
# For time that no service accounts for. The slowest normal login and payment, right
# after a gateway start, took 1.9 s in total, with 1.0 s of it between the services.
SLOW_TOTAL_MS = 2000.0
# Every service uses the shared pool settings: pool_size 5 + max_overflow 10.
SERVICE_CONNECTION_LIMIT = 15

SERVICE_NAMES = {
    "gateway": "API Gateway",
    "authentication": "Authentication",
    "transaction": "Transaction",
    "payment": "Payment",
    "account": "Account",
    "ledger": "Ledger",
}
CAUSE_TITLES = {
    "SERVICE_DOWN": "{service} is not available",
    "INTERNAL_ERROR": "{service} has an internal error",
    "NO_REPLY": "{caller} gets no reply from {service}",
    "SLOW_DATABASE": "{service}'s database work is slow",
    "DATABASE_LOCK": "{service} is stuck waiting for a database lock",
    "NO_FREE_CONNECTIONS": "{service} has no free database connections",
    "NO_PROBLEM": "No problem found",
    "UNKNOWN": "Unknown: the evidence is not enough",
}
Confidence = Literal["HIGH", "MEDIUM", "LOW", "NONE"]


class ServiceLog(BaseModel):
    """One request as logged by the affected service itself. No message text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status_code: int | None = None
    error_type: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_.]{0,79}$")
    latency_ms: float | None = None


class ObservedEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    payment_completed: bool
    affected_service: str | None = None
    calling_service: str | None = None
    status_code: int | None = None
    error_type: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_.]{0,79}$")
    response_ms: float | None = None
    # False means "we could not look", which is different from "nothing was logged".
    logs_available: bool = False
    service_logs: tuple[ServiceLog, ...] = ()
    # Time the affected service itself spent waiting for other services.
    downstream_ms: float | None = None
    # Completed payments: each service's own time, without waiting for others.
    # None means at least one service's log is missing, so they cannot be compared.
    own_ms: dict[str, float] | None = None
    # Login plus payment, as measured by the gateway.
    total_ms: float | None = None
    # None means the database could not be checked.
    requests_waiting_for_lock: int | None = None
    requests_in_progress: int | None = None
    open_connections: int | None = None
    record_saved: bool | None = None
    money_moved: bool | None = None


def _seconds(value: float | None) -> str:
    if value is None:
        return "an unknown time"
    return f"{value:.0f} ms" if value < 1000 else f"{value / 1000:.1f} seconds"


def _is_timeout(error_type: str | None) -> bool:
    return "timeout" in (error_type or "").lower()


def diagnose(evidence: ObservedEvidence) -> dict[str, Any]:
    e = evidence
    service = SERVICE_NAMES.get(e.affected_service or "", "The service")
    caller = SERVICE_NAMES.get(e.calling_service or "", "The caller")
    log = e.service_logs[-1] if e.service_logs else None
    facts: list[str] = []
    missing: list[str] = []

    def result(cause: str, confidence: Confidence, others: list[str]) -> dict[str, Any]:
        return {
            "method": METHOD,
            "is_trained_ai": False,
            "cause": cause,
            "title": CAUSE_TITLES[cause].format(service=service, caller=caller),
            "service": e.affected_service if cause != "NO_PROBLEM" else None,
            "confidence": confidence,
            "evidence": facts,
            "missing_evidence": missing,
            "other_possible_causes": others,
            "observed": e.model_dump(mode="json"),
        }

    # What the caller saw.
    if e.status_code is not None and not e.payment_completed:
        facts.append(
            f"{service} answered {caller} with status {e.status_code} "
            f"after {_seconds(e.response_ms)}."
        )
    elif _is_timeout(e.error_type):
        facts.append(
            f"{caller} got no answer from {service} and gave up after {_seconds(e.response_ms)}."
        )
    elif e.error_type:
        facts.append(f"{caller} could not reach {service} ({e.error_type}).")
    elif e.payment_completed:
        facts.append(f"The payment completed in {_seconds(e.total_ms)}.")

    # What the affected service itself logged.
    if not e.logs_available:
        missing.append(
            "Service logs were not available. Check that the telemetry bridge is running."
        )
    elif e.payment_completed:
        pass
    elif log is None:
        facts.append(f"{service} logged no finished request for this payment.")
    else:
        shown = f"status {log.status_code}" if log.status_code is not None else "no status"
        error = f" and error type {log.error_type}" if log.error_type else ""
        facts.append(f"{service}'s own log shows {shown}{error} after {_seconds(log.latency_ms)}.")

    # What the database shows (general facts only).
    if e.payment_completed:
        pass
    elif e.requests_waiting_for_lock is None:
        missing.append("The database activity could not be checked.")
    elif e.requests_waiting_for_lock:
        facts.append(f"PostgreSQL shows a {service} request waiting for a lock.")
    else:
        facts.append(f"PostgreSQL shows no {service} request waiting for a lock.")
    full_pool = (e.open_connections or 0) >= SERVICE_CONNECTION_LIMIT
    if full_pool:
        facts.append(
            f"{service} is holding all {SERVICE_CONNECTION_LIMIT} of its database connections."
        )
    if e.money_moved is False:
        facts.append("The database shows that no money moved.")
    if e.record_saved is not None and e.money_moved is not False:
        facts.append(
            "The Ledger record was saved."
            if e.record_saved
            else "The Ledger record was not saved."
        )

    if e.payment_completed:
        return _completed(e, result, facts)

    if e.affected_service is None:
        return result("UNKNOWN", "NONE", [])

    if e.status_code == 503:
        confirmed = log is not None and log.status_code == 503
        return result(
            "SERVICE_DOWN",
            "HIGH" if confirmed else "MEDIUM",
            [f"{service} is overloaded and refusing work", f"{service} is restarting"],
        )

    if e.status_code is not None and e.status_code >= 500:
        if log is not None and _is_timeout(log.error_type):
            return result(
                "NO_FREE_CONNECTIONS",
                "HIGH" if full_pool else "MEDIUM",
                [f"{service}'s database is too slow to accept connections"],
            )
        if log is not None and (log.latency_ms or 0) < QUICK_MS:
            return result(
                "INTERNAL_ERROR",
                "HIGH",
                [f"A bug or bad setting in {service}", f"A dependency of {service} failed quickly"],
            )
        if log is None and e.response_ms is not None and e.response_ms < QUICK_MS:
            return result(
                "INTERNAL_ERROR", "LOW", [f"{service}'s database rejected the request"]
            )
        return result(
            "UNKNOWN",
            "NONE",
            [f"{service} has no free database connections", f"{service} has an internal error"],
        )

    if _is_timeout(e.error_type):
        if e.requests_waiting_for_lock:
            return result(
                "DATABASE_LOCK", "HIGH", [f"A long database job is blocking {service}"]
            )
        # "No reply" needs proof that we looked in both places and found nothing.
        if (
            e.logs_available
            and log is None
            and e.requests_waiting_for_lock == 0
            and not e.requests_in_progress
        ):
            return result(
                "NO_REPLY",
                "MEDIUM",
                [f"The network between {caller} and {service}", f"{service} is frozen"],
            )
        return result(
            "UNKNOWN",
            "NONE",
            [
                f"The connection between {caller} and {service} timed out",
                f"{service} is waiting for a database lock",
                f"{service} is very slow",
            ],
        )

    return result(
        "UNKNOWN", "NONE", [f"The network between {caller} and {service}", f"{service} is down"]
    )


def _completed(
    e: ObservedEvidence, result: Callable[..., dict[str, Any]], facts: list[str]
) -> dict[str, Any]:
    """A finished payment is judged by comparing every service's own time."""
    total = e.total_ms or 0
    if e.own_ms is None:
        if total < SLOW_TOTAL_MS:
            return result("NO_PROBLEM", "MEDIUM", [])
        return result("UNKNOWN", "NONE", ["One service is slow", "The laptop was briefly busy"])
    ranked = sorted(e.own_ms.items(), key=lambda item: item[1], reverse=True)
    facts.append(
        "Own time of each service, without waiting for others: "
        + ", ".join(f"{SERVICE_NAMES.get(name, name)} {_seconds(ms)}" for name, ms in ranked)
        + "."
    )
    slow = [name for name, ms in ranked if ms >= SLOW_MS]
    if len(slow) == 1:
        name = SERVICE_NAMES.get(slow[0], slow[0])
        return result(
            "SLOW_DATABASE",
            "MEDIUM",
            [f"{name} itself is overloaded", "The laptop was briefly busy"],
        )
    if slow:
        return result(
            "UNKNOWN", "NONE", ["Several services are slow", "The laptop was briefly busy"]
        )
    if total - sum(e.own_ms.values()) >= SLOW_TOTAL_MS:
        facts.append("The extra time was spent between the services.")
        return result("UNKNOWN", "NONE", ["The network is slow", "The laptop was briefly busy"])
    return result("NO_PROBLEM", "HIGH", [])
