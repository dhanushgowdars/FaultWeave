"""Prove a service really works by sending a Rs 0.01 test payment through it.

The test payment uses the demo session's own run ID, because faults only affect
that run ID. It moves money between two dedicated accounts, never the demo's
sender or recipient, and its key prefix keeps it out of demo history and proof.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from .demo_evidence import step_durations
from .demo_orchestration import HEALTH_CHECK_KEY_PREFIX, demo_correlation
from .root_cause import SLOW_MS

ACCOUNT_A = "FW-HEALTH-CHECK-A"
ACCOUNT_B = "FW-HEALTH-CHECK-B"
TEST_AMOUNT_MINOR = 1
TOP_UP_MINOR = 1000
# Locks and connections need a moment to clear after the fix.
RETRY_SECONDS = 25.0
RETRY_PAUSE_SECONDS = 2.0
CLEANUP_NOTE = "Health check cleanup: finish the paused Rs 0.01 test payment."

Service = Callable[..., Awaitable[dict[str, Any]]]
Login = Callable[[], Awaitable[str]]


async def _account(service: Service, authorization: str, number: str) -> dict[str, Any]:
    payload = {"account_number": number}
    try:
        return await service("account", "/internal/v1/accounts/lookup", authorization, payload)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
    return await service("account", "/internal/v1/accounts/demo/create", authorization, payload)


async def prepare_accounts(service: Service, authorization: str, funding_account: str) -> None:
    """Make sure the two test accounts exist and hold a few paise.

    Call this before reading a run's "before" balance and outside the fault scope.
    """
    accounts = [await _account(service, authorization, name) for name in (ACCOUNT_A, ACCOUNT_B)]
    if max(item["balance_minor"] for item in accounts) >= 100:
        return
    top_up = await service(
        "transaction",
        "/internal/v1/transfers",
        authorization,
        {
            "source_account_number": funding_account,
            "destination_account_number": ACCOUNT_A,
            "amount_minor": TOP_UP_MINOR,
            "currency": "INR",
            "idempotency_key": f"{HEALTH_CHECK_KEY_PREFIX}topup-{uuid4().hex}",
        },
    )
    if top_up.get("state") != "COMPLETED":
        raise HTTPException(status_code=502, detail="Health check accounts could not be prepared")


def _failed(reason: str) -> dict[str, Any]:
    return {
        "passed": False,
        "reason": reason,
        "transfer_id": None,
        "paused": False,
        "slowest_step_ms": None,
        "own_ms": {},
    }


async def send_test_payment(service: Service, login: Login, session_id: str) -> dict[str, Any]:
    """Log the demo customer in, send one test payment and judge the result.

    Both use the session's run ID, so a fault in any of the services is noticed.
    """
    attempt = uuid4().hex[:12]
    # force_error_bucket picks a request ID that a partial error burst would hit,
    # so the check cannot pass by luck.
    with demo_correlation(session_id, f"health-{attempt}", force_error_bucket=True):
        started = monotonic()
        try:
            authorization = await login()
        except HTTPException as exc:
            return _failed(f"The demo customer could not log in (status {exc.status_code}).")
        login_ms = (monotonic() - started) * 1000
    try:
        # Setup scope: this lookup must not be mistaken for the check itself.
        with demo_correlation(session_id, "health-setup", fault_scope=False):
            first = await _account(service, authorization, ACCOUNT_A)
            second = await _account(service, authorization, ACCOUNT_B)
    except HTTPException as exc:
        return _failed(f"The test accounts could not be read (status {exc.status_code}).")
    source, destination = ACCOUNT_A, ACCOUNT_B
    if second["balance_minor"] > first["balance_minor"]:
        source, destination = destination, source
    with demo_correlation(session_id, f"health-{attempt}", force_error_bucket=True):
        started = monotonic()
        try:
            case = await service(
                "transaction",
                "/internal/v1/transfers",
                authorization,
                {
                    "source_account_number": source,
                    "destination_account_number": destination,
                    "amount_minor": TEST_AMOUNT_MINOR,
                    "currency": "INR",
                    "idempotency_key": f"{HEALTH_CHECK_KEY_PREFIX}{session_id}-{attempt}",
                },
            )
        except HTTPException as exc:
            return _failed(f"The test payment could not be sent (status {exc.status_code}).")
        payment_ms = (monotonic() - started) * 1000
    timings = _timings(case, login_ms, payment_ms)
    slowest = max(timings.values())
    saved = (case.get("evidence") or {}).get("payment") or {}
    recorded = bool((saved.get("evidence") or {}).get("ledger_posting"))
    if case.get("state") != "COMPLETED" or not recorded:
        passed, reason = False, "The test payment did not complete."
    elif slowest >= SLOW_MS:
        passed, reason = False, "The test payment completed, but a service is still too slow."
    else:
        passed, reason = True, "The test payment completed quickly and its record was saved."
    return {
        "passed": passed,
        "reason": reason,
        "transfer_id": case.get("id"),
        "paused": case.get("state") != "COMPLETED",
        "slowest_step_ms": slowest,
        "own_ms": timings,
    }


def _timings(case: dict[str, Any], login_ms: float, payment_ms: float) -> dict[str, float]:
    """Split the measured time by step. Outer steps exclude the steps inside them."""
    inner = step_durations((case.get("evidence") or {}).get("payment") or {})
    outer = step_durations(case).get("payment_execution")
    result = {"login": login_ms, **inner}
    if outer is None:
        result["transaction_and_payment"] = payment_ms - sum(inner.values())
    else:
        result["transaction"] = payment_ms - outer
        result["payment"] = outer - sum(inner.values())
    return {name: round(max(value, 0.0), 3) for name, value in result.items()}


async def run_health_check(service: Service, login: Login, session_id: str) -> dict[str, Any]:
    """Retry for a limited time and report every attempt."""
    attempts: list[dict[str, Any]] = []
    deadline = monotonic() + RETRY_SECONDS
    while True:
        attempts.append(await send_test_payment(service, login, session_id))
        if attempts[-1]["passed"] or monotonic() + RETRY_PAUSE_SECONDS >= deadline:
            break
        await asyncio.sleep(RETRY_PAUSE_SECONDS)
    return {"passed": attempts[-1]["passed"], "attempts": attempts}


async def finish_paused_payments(
    service: Service, engineer_authorization: str, session_id: str, transfer_ids: list[str]
) -> list[str]:
    """Complete paused test payments. Returns the ones that are still paused."""
    remaining = []
    for transfer_id in transfer_ids:
        try:
            with demo_correlation(session_id, "health-cleanup", fault_scope=False):
                result = await service(
                    "transaction",
                    f"/internal/v1/transfers/{transfer_id}/resume",
                    engineer_authorization,
                    {"note": CLEANUP_NOTE},
                )
            finished = result.get("state") == "COMPLETED"
        except HTTPException:
            finished = False
        if not finished:
            remaining.append(transfer_id)
    return remaining
