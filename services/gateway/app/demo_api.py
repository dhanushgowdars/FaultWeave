"""Engineer-controlled API for one ordered, evidence-backed live demonstration."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable
from datetime import UTC, datetime
from functools import lru_cache
from time import monotonic
from typing import Any
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from faultweave_common.schemas import IncidentAssistantRequest
from faultweave_common.security import authenticated_identity
from faultweave_common.transfer_http import call_service

from .demo_evidence import DemoDatabase, collect_evidence
from .demo_health_check import finish_paused_payments, prepare_accounts, run_health_check
from .demo_orchestration import (
    DEMO_CONTRACT_VERSION,
    DEMO_SCENARIOS,
    FINISHED_STATES,
    DemoApproval,
    DemoFaultControl,
    DemoSessionCreate,
    DemoSessionStore,
    append_demo_event,
    build_blind_comparison,
    build_mystery_comparison,
    demo_correlation,
    demo_request_id,
    is_health_check_key,
    is_sealed,
    neutral_text,
    new_session,
    public_session,
    session_id_for_key,
    timer_ended,
)
from .demo_workload import (
    DemoTelemetryNotReady,
    SustainedDemoWorkload,
    get_demo_workload_runner,
)
from .incident_assistant import GroundedIncidentAssistant, get_incident_assistant
from .intelligence_artifacts import get_frozen_artifacts
from .intelligence_live import LiveTelemetryBuffer, get_live_telemetry_buffer
from .root_cause import diagnose
from .transfer_intelligence import build_transfer_intelligence

router = APIRouter(prefix="/api/v1/demo", tags=["demo-orchestration"])

BRIDGE_WAIT_SECONDS = 4.0
BRIDGE_DOWN_MESSAGE = (
    "The telemetry bridge is NOT running, so the diagnosis cannot read service logs. "
    "Start it before the demo: .venv\\Scripts\\python.exe scripts/live_telemetry_bridge.py"
)
START_NEW_ONLY = "The fault timer ended, so nothing was fixed. Use Start new demo."
# An action that stopped halfway (for example a gateway restart) may be retried.
STALE_ACTION_SECONDS = 120


@lru_cache(maxsize=1)
def get_demo_store() -> DemoSessionStore:
    return DemoSessionStore()


@lru_cache(maxsize=1)
def get_demo_fault_control() -> DemoFaultControl:
    return DemoFaultControl()


@lru_cache(maxsize=1)
def get_demo_database() -> DemoDatabase:
    return DemoDatabase()


def _engineer(identity: dict = Depends(authenticated_identity)) -> dict:
    if identity["role"] != "engineer":
        raise HTTPException(status_code=403, detail="Engineer role required")
    return identity


class ServiceFailure(HTTPException):
    """A failed call that keeps what the gateway observed. Never any message text."""

    def __init__(
        self, status_code: int, detail: str, *, error_type: str, http_status: int | None = None
    ) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.error_type = error_type
        self.http_status = http_status

    @property
    def is_outage(self) -> bool:
        """No answer or a server error. A rejected request is not an outage."""
        return self.http_status is None or self.http_status >= 500


async def _service(
    target: str,
    path: str,
    authorization: str | None,
    payload: dict[str, Any] | None = None,
    method: str = "POST",
) -> dict[str, Any]:
    try:
        return await call_service(
            "gateway", target, path, authorization, payload=payload, method=method
        )
    except httpx.HTTPStatusError as exc:
        try:
            detail = neutral_text(
                str(exc.response.json().get("detail") or "Downstream operation rejected")
            )
        except ValueError:
            detail = "Downstream operation returned invalid evidence"
        raise ServiceFailure(
            exc.response.status_code if exc.response.status_code < 500 else 502,
            detail,
            error_type=type(exc).__name__,
            http_status=exc.response.status_code,
        ) from exc
    except httpx.RequestError as exc:
        raise ServiceFailure(
            503, "Required backend service is unavailable", error_type=type(exc).__name__
        ) from exc


async def _demo_customer_authorization() -> str:
    login = await _service(
        "authentication",
        "/internal/v1/auth/login",
        None,
        {
            "username": os.getenv("DEMO_USERNAME", "demo"),
            "password": os.getenv("DEMO_PASSWORD", "faultweave-demo"),
        },
    )
    return f"Bearer {login['access_token']}"


def _session_or_404(store: DemoSessionStore, session_id: str) -> dict[str, Any]:
    try:
        return store.load(session_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="Demo session not found") from exc


def _end_timer(value: dict[str, Any]) -> None:
    value["state"] = "TIMER_ENDED"
    append_demo_event(value, "fault_timer_ended", "NOT_FIXED", START_NEW_ONLY)


async def _current_session(store: DemoSessionStore, session_id: str) -> dict[str, Any]:
    """Load a session and record a fault that ran out before it was fixed."""
    session = _session_or_404(store, session_id)
    if not timer_ended(session):
        return session

    def update(value: dict[str, Any]) -> None:
        if timer_ended(value):
            _end_timer(value)

    return await store.mutate(session_id, update)


def _require(condition: bool, detail: str) -> None:
    if not condition:
        raise HTTPException(status_code=409, detail=detail)


def _require_open(session: dict[str, Any]) -> None:
    _require(session["state"] != "TIMER_ENDED" and not timer_ended(session), START_NEW_ONLY)
    _require(session["state"] != "ABANDONED", "This demo was closed. Use Start new demo.")


def _stale(value: dict[str, Any]) -> bool:
    updated = datetime.fromisoformat(value["updated_at"])
    return (datetime.now(UTC) - updated).total_seconds() > STALE_ACTION_SECONDS


async def _bridge_status(buffer: LiveTelemetryBuffer) -> dict[str, Any]:
    """Make one real request and check that its log comes back through the bridge."""
    probe = f"bridge-probe-{uuid4().hex[:16]}"
    with demo_correlation(probe, "login", fault_scope=False):
        await _demo_customer_authorization()
    deadline = monotonic() + BRIDGE_WAIT_SECONDS
    while True:
        if buffer.events_for_run(f"setup-{probe}"):
            return {"status": "RUNNING", "message": "Service logs are arriving."}
        if monotonic() >= deadline:
            return {"status": "NOT_RUNNING", "message": BRIDGE_DOWN_MESSAGE}
        await asyncio.sleep(0.2)


async def _balances(transfer: dict[str, Any], database: DemoDatabase) -> dict[str, Any] | None:
    """Both balances, read from the database so a broken Account cannot hide them."""
    numbers = {side: transfer[f"{side}_account_number"] for side in ("source", "destination")}
    found = await database.account_balances(list(numbers.values()))
    if found is None or any(number not in found for number in numbers.values()):
        return None
    return {side: found[number] for side, number in numbers.items()}


async def _money_proof(
    session: dict[str, Any], before: dict[str, Any], database: DemoDatabase
) -> dict[str, Any]:
    """Balances and record counts for this payment only, never the whole table."""
    after = await _balances(session["transfer"], database)
    records = await database.payment_records(session["transfer"]["idempotency_key"])
    return {
        "source_before_minor": before["source"]["balance_minor"],
        "source_after_minor": after["source"]["balance_minor"] if after else None,
        "destination_before_minor": before["destination"]["balance_minor"],
        "destination_after_minor": after["destination"]["balance_minor"] if after else None,
        "transfer_count": records["transfers"] if records else None,
        "ledger_record_count": records["ledger_records"] if records else None,
        "record_saved": bool(records["ledger_records"]) if records else None,
        "money_moved": bool(records["transfers"]) if records else None,
        "checked_at": datetime.now(UTC).isoformat(),
    }


async def _check_money_after_fix(
    store: DemoSessionStore, session: dict[str, Any], database: DemoDatabase
) -> dict[str, Any]:
    """Look again after the fix: a request that was stuck may have finished meanwhile."""
    snapshots = session["snapshots"]
    first = snapshots.get("money_after_execution")
    if not first or not snapshots.get("balances_before"):
        return session
    latest = await _money_proof(session, snapshots["balances_before"], database)
    known = None not in (first["transfer_count"], latest["transfer_count"])
    latest["money_moved_after_fix"] = (
        latest["transfer_count"] != first["transfer_count"] if known else None
    )
    latest["record_saved_after_fix"] = (
        first["ledger_record_count"] == 0 and latest["ledger_record_count"] == 1
    )

    def update(value: dict[str, Any]) -> None:
        shown = value["snapshots"].get("money_after_fix") or {}
        value["snapshots"]["money_after_fix"] = latest
        if latest["money_moved_after_fix"] and not shown.get("money_moved_after_fix"):
            append_demo_event(
                value,
                "money_moved_before_approval",
                "WARNING",
                "Money moved after the fix, before anyone approved it.",
            )
        elif latest["record_saved_after_fix"] and not shown.get("record_saved_after_fix"):
            append_demo_event(
                value,
                "record_saved_after_fix",
                "INFORMATION",
                (
                    "Money had already moved once, before the fix. After the fix, the waiting "
                    "Ledger request finished and saved its record. Approval confirms the "
                    "final result."
                ),
            )

    return await store.mutate(session["session_id"], update)


async def require_not_unfinished_demo(
    idempotency_key: Any, store: DemoSessionStore
) -> None:
    """Stop the general resume route from skipping the demo's fix and approval."""
    if is_health_check_key(idempotency_key):
        raise HTTPException(status_code=409, detail="Health check payments are managed by the demo")
    session_id = session_id_for_key(idempotency_key)
    if session_id is None:
        return
    try:
        session = store.load(session_id)
    except (KeyError, ValueError):
        return
    if session["state"] not in FINISHED_STATES:
        raise HTTPException(
            status_code=409,
            detail=(
                "This payment belongs to an unfinished demo. "
                "Apply the fix, pass the health check and approve it there."
            ),
        )


def is_sealed_payment(idempotency_key: Any, store: DemoSessionStore) -> bool:
    session_id = session_id_for_key(idempotency_key)
    if session_id is None:
        return False
    try:
        return is_sealed(store.load(session_id))
    except (KeyError, ValueError):
        return False


@router.get("/contract")
async def contract(_: dict = Depends(_engineer)) -> dict[str, Any]:
    return {
        "contract_version": DEMO_CONTRACT_VERSION,
        "business_records": "PostgreSQL transfer, account, payment and ledger evidence",
        "control_records": "Restart-persistent demo sequencing without financial authority",
        "automatic_recovery": False,
        "ground_truth_used_by_model_or_assistant": False,
        "blind_random_challenge": {
            "enabled": True,
            "selection": "server-side commit/reveal over accepted scenarios",
            "reveal_requires_analysis": True,
            "sustained_observable_workload": True,
            "model_window_required_before_analysis": True,
            "visible_transfer_count": 1,
        },
        "mystery_fault": {
            "selection": "server-side commit/reveal over 26 faults",
            "reveal_requires_diagnosis": True,
        },
        "ordered_actions": [
            "prepare",
            "arm_fault",
            "execute_transfer",
            "diagnose",
            "apply_fix",
            "health_check",
            "approve",
            "recover_and_verify",
        ],
    }


@router.get("/scenarios")
async def scenarios(_: dict = Depends(_engineer)) -> dict[str, Any]:
    return {
        "contract_version": DEMO_CONTRACT_VERSION,
        "items": [item.model_dump() for item in DEMO_SCENARIOS.values()],
    }


@router.get("/readiness")
async def readiness(
    _: dict = Depends(_engineer),
    control: DemoFaultControl = Depends(get_demo_fault_control),
    buffer: LiveTelemetryBuffer = Depends(get_live_telemetry_buffer),
    database: DemoDatabase = Depends(get_demo_database),
) -> dict[str, Any]:
    """Check everything the demo needs before it starts."""
    bridge = await _bridge_status(buffer)
    database_ok = await database.service_activity("ledger") is not None
    fault_active = control.read() is not None
    problems = []
    if bridge["status"] != "RUNNING":
        problems.append(bridge["message"])
    if not database_ok:
        problems.append("The database activity check is not working.")
    if fault_active:
        problems.append("A fault from an earlier demo is still active. Use Start new demo.")
    return {
        "ready": not problems,
        "problems": problems,
        "telemetry_bridge": bridge,
        "database_check": "WORKING" if database_ok else "NOT_WORKING",
        "fault_active": fault_active,
    }


@router.post("/start-new")
async def start_new_demo(
    authorization: str = Header(...),
    session_id: str | None = Query(default=None, max_length=60),
    _: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
    control: DemoFaultControl = Depends(get_demo_fault_control),
) -> dict[str, Any]:
    """Close an unfinished demo and clear the fault it left behind."""
    active = control.read()
    owner = str(active.get("run_id")) if active else None
    if owner is not None and not owner.startswith("demo-"):
        raise HTTPException(
            status_code=409, detail="The active fault belongs to a research experiment, not a demo"
        )
    if session_id is not None:
        _session_or_404(store, session_id)
    targets = [item for item in dict.fromkeys((owner, session_id)) if item]
    sessions = {}
    for item in targets:
        try:
            sessions[item] = store.load(item)
        except (KeyError, ValueError):
            continue
        checking = (sessions[item].get("health_check") or {}).get("status") == "RUNNING"
        busy = checking or sessions[item]["state"] in {"EXECUTING", "RECOVERING"}
        _require(
            not busy or _stale(sessions[item]),
            "A payment is still running. Wait for it to stop, then try again.",
        )
    if owner is not None:
        control.clear(owner)
    closed = []
    for item, session in sessions.items():
        paused = (session.get("health_check") or {}).get("paused_payments") or []
        remaining = await finish_paused_payments(_service, authorization, item, paused)

        def update(value: dict[str, Any], still_paused: list[str] = remaining) -> None:
            value.setdefault("health_check", {})["paused_payments"] = still_paused
            if value["state"] in FINISHED_STATES | {"ABANDONED", "COMPLETED_SLOW"}:
                return
            value["state"] = "ABANDONED"
            if value.get("activation") and value["activation"].get("cleared_at") is None:
                value["activation"]["cleared_at"] = datetime.now(UTC).isoformat()
            append_demo_event(
                value, "demo_closed", "CLOSED", "Closed by Start new demo. It was not recovered."
            )

        updated = await store.mutate(item, update)
        if updated["state"] == "ABANDONED":
            closed.append(item)
    return {"ready": True, "fault_cleared": owner is not None, "closed_sessions": closed}


@router.post("/sessions", status_code=201)
async def create_session(
    payload: DemoSessionCreate,
    identity: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
) -> dict[str, Any]:
    try:
        session = new_session(payload, identity["subject"])
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    store.save(session)
    return public_session(session)


@router.get("/sessions")
async def list_sessions(
    _: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
    limit: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    return {
        "contract_version": DEMO_CONTRACT_VERSION,
        "items": [
            public_session(await _current_session(store, item["session_id"]))
            for item in store.list(limit=limit)
        ],
    }


@router.get("/sessions/{session_id}")
async def get_session(
    session_id: str,
    _: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
) -> dict[str, Any]:
    return public_session(await _current_session(store, session_id))


@router.post("/sessions/{session_id}/arm")
async def arm_fault(
    session_id: str,
    _: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
    control: DemoFaultControl = Depends(get_demo_fault_control),
    buffer: LiveTelemetryBuffer = Depends(get_live_telemetry_buffer),
) -> dict[str, Any]:
    session = await _current_session(store, session_id)
    if session.get("mode") == "BLIND_RANDOM":
        raise HTTPException(
            status_code=409,
            detail="Blind challenge faults are armed internally by the run action",
        )
    if session["state"] not in {"PREPARED", "FAULT_ARMED"}:
        raise HTTPException(status_code=409, detail="Fault cannot be armed from current state")
    if session["scenario"]["fault_id"] is None:
        raise HTTPException(status_code=409, detail="Normal scenario does not inject a fault")
    bridge = await _bridge_status(buffer)
    try:
        activation = control.arm(session)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    def update(value: dict[str, Any]) -> None:
        value["state"] = "FAULT_ARMED"
        value["telemetry_bridge"] = bridge
        value["activation"] = {
            "activation_id": activation["activation_id"],
            "armed_at": activation["activated_at"],
            "expires_at": activation["expires_at"],
            "cleared_at": None,
        }
        append_demo_event(
            value,
            "fault_armed",
            "READY",
            "The fault is ready for this demo only. No payment has run yet.",
        )

    return public_session(await store.mutate(session_id, update))


async def _normalized_evidence(transfer_id: str, authorization: str) -> dict[str, Any]:
    return neutral_text(
        await _service(
            "transaction",
            f"/internal/v1/transfers/{transfer_id}/evidence",
            authorization,
            method="GET",
        )
    )


async def _raw_evidence(transfer_id: str, authorization: str) -> dict[str, Any]:
    return neutral_text(
        await _service(
            "transaction",
            f"/internal/v1/transfers/{transfer_id}",
            authorization,
            method="GET",
        )
    )


class _GatewaySteps:
    """The gateway's own two calls, with the real time of each start and end."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.milliseconds: dict[str, float] = {}
        self.failure: dict[str, Any] | None = None

    async def call(self, step: str, service: str, request: Awaitable[Any]) -> Any:
        """Return the answer, or None after an outage. Anything else is raised."""
        self._add(step, service, "STARTED")
        started = monotonic()
        try:
            return await request
        except ServiceFailure as exc:
            if not exc.is_outage:
                raise
            error = {"step": step, "error_type": exc.error_type}
            if exc.http_status is not None:
                error["http_status"] = exc.http_status
            self.failure = {
                "observed_at": datetime.now(UTC).isoformat(),
                "service": service,
                "step": step,
                "error": error,
                "funds_status": "NOT_ATTEMPTED",
            }
            return None
        finally:
            self.milliseconds[service] = round((monotonic() - started) * 1000, 3)
            self._add(step, service, "FAILED" if self.failure else "SUCCEEDED")

    def _add(self, step: str, service: str, status: str) -> None:
        self.events.append(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "recorded_by": "gateway",
                "service": service,
                "step": step,
                "status": status,
            }
        )


def _unsaved_case(transfer: dict[str, Any], steps: _GatewaySteps) -> dict[str, Any]:
    """A payment that failed before Transaction could save it. It has no payment ID."""
    return {
        "schema_version": "1.0",
        "transfer_id": None,
        "state": "NOT_ACCEPTED",
        "transfer": transfer,
        "funds_status": "NOT_ATTEMPTED",
        "requires_review": True,
        "timeline": [],
        "case_history": {"failures": [steps.failure], "reviews": [], "recoveries": []},
        "investigation": {
            "requires_review": True,
            "observed_failure_service": steps.failure["service"],
            "observed_error": steps.failure["error"],
            "cause_status": "observed_failure_root_cause_unconfirmed",
        },
        "journal": None,
        "evidence_sources": {"workflow": "gateway"},
    }


async def _log_probe(session_id: str, service: str) -> None:
    """Make a service write one log line, without its database and outside any fault."""
    try:
        with demo_correlation(session_id, "log-probe", fault_scope=False):
            await _service(service, "/internal/v1/log-probe", None, method="GET")
    except HTTPException:
        pass  # 404 is the expected answer; only the log line matters.


async def _send_payment(
    session: dict[str, Any], steps: _GatewaySteps, authorization: str, database: DemoDatabase
) -> dict[str, Any]:
    """Log the customer in and send the payment, both inside the fault scope."""
    session_id, transfer = session["session_id"], session["transfer"]
    # The same rule for every fault, so the request ID reveals nothing.
    with demo_correlation(session_id, "execute", force_error_bucket=True):
        if session.get("mode") == "BLIND_RANDOM":
            # The trained AI was evaluated on traffic without this login.
            with demo_correlation(session_id, "login", fault_scope=False):
                customer = await _demo_customer_authorization()
        else:
            customer = await steps.call(
                "customer_login", "authentication", _demo_customer_authorization()
            )
        started = (
            await steps.call(
                "transfer_request",
                "transaction",
                _service("transaction", "/internal/v1/transfers", customer, transfer),
            )
            if customer
            else None
        )
    if started is None:
        # No answer does not prove that nothing was saved, so look.
        saved = await database.saved_case(transfer["idempotency_key"])
        _require(saved is not None, "The database could not be checked after the failure")
        if not saved:
            return _unsaved_case(transfer, steps)
        started = saved
    evidence = await _normalized_evidence(str(started["id"]), authorization)
    _require(
        evidence["state"] in {"COMPLETED", "REQUIRES_REVIEW"},
        "The payment ended in an unexpected state",
    )
    return evidence


async def _execute_session(
    session_id: str,
    authorization: str,
    store: DemoSessionStore,
    control: DemoFaultControl,
    buffer: LiveTelemetryBuffer,
    database: DemoDatabase,
) -> dict[str, Any]:
    """Run the payment once, then diagnose it while any fault is still active."""
    session = await _current_session(store, session_id)
    _require_open(session)
    scenario = session["scenario"]
    has_fault = scenario["fault_id"] is not None
    expected_states = {"FAULT_ARMED"} if has_fault else {"PREPARED", "CHALLENGE_RUNNING"}
    if has_fault and session["state"] in expected_states:
        try:
            control.require_owned(session_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    def start(value: dict[str, Any]) -> None:
        _require(value["state"] in expected_states, "Transfer cannot execute from current state")
        value["state"] = "EXECUTING"

    await store.mutate(session_id, start)
    transfer = session["transfer"]
    steps = _GatewaySteps()
    try:
        # Preparation is outside the fault scope. The payment has its own login later.
        with demo_correlation(session_id, "setup", fault_scope=False):
            setup_authorization = await _demo_customer_authorization()
            await prepare_accounts(_service, setup_authorization, transfer["source_account_number"])
            await _service(
                "account",
                "/internal/v1/accounts/lookup",
                setup_authorization,
                {"account_number": transfer["source_account_number"]},
            )
            await _service(
                "account",
                "/internal/v1/accounts/demo/create",
                setup_authorization,
                {"account_number": transfer["destination_account_number"]},
            )
        before = await _balances(transfer, database)
        _require(before is not None, "The balances could not be read from the database")
        evidence = await _send_payment(session, steps, authorization, database)
        transfer_id = evidence["transfer_id"]
        observed = await collect_evidence(
            evidence,
            run_id=session_id,
            request_id=demo_request_id(session_id, "execute"),
            idempotency_key=transfer["idempotency_key"],
            buffer=buffer,
            database=database,
            gateway_ms=steps.milliseconds,
            log_probe=lambda service: _log_probe(session_id, service),
        )
        diagnosis = diagnose(observed)
        diagnosis["collected_at"] = datetime.now(UTC).isoformat()
        proof = await _money_proof(session, before, database)
    except Exception:
        if has_fault:
            control.clear(session_id)

        def failure_update(value: dict[str, Any]) -> None:
            value["state"] = "EXECUTION_ERROR"
            if value.get("activation"):
                value["activation"]["cleared_at"] = datetime.now(UTC).isoformat()
            append_demo_event(
                value,
                "transfer_execution_error",
                "FAILED",
                "The demo stopped unexpectedly and its fault was cleared. Use Start new demo.",
            )

        await store.mutate(session_id, failure_update)
        raise

    # The state comes from what was observed, never from the chosen scenario.
    if transfer_id is None:
        next_state, status = "AWAITING_REVIEW", "REQUIRES_REVIEW"
        moved = {
            True: "Money moved.",
            False: "No money moved.",
            None: "It could not be checked whether money moved.",
        }[proof["money_moved"]]
        detail = f"The payment failed before it got a payment ID. {moved}"
    elif evidence["state"] == "REQUIRES_REVIEW":
        next_state, status = "AWAITING_REVIEW", "REQUIRES_REVIEW"
        detail = "The payment failed and is paused. The cause is still present."
    elif diagnosis["cause"] != "NO_PROBLEM":
        next_state, status = "COMPLETED_SLOW", "SLOW"
        detail = "The payment completed, but it was slow. The cause is still present."
    else:
        next_state, status = "COMPLETED", "SUCCEEDED"
        detail = "The payment completed. Money moved and the record was saved."

    def update(value: dict[str, Any]) -> None:
        value["transfer_id"] = transfer_id
        value["state"] = next_state
        value["diagnosis"] = diagnosis
        value["snapshots"]["balances_before"] = before
        value["snapshots"]["evidence_after_execution"] = evidence
        value["snapshots"]["money_after_execution"] = proof
        value["snapshots"]["gateway_steps"] = steps.events
        append_demo_event(value, "transfer_executed", status, detail)
        append_demo_event(value, "payment_diagnosed", diagnosis["confidence"], diagnosis["title"])

    updated = await store.mutate(session_id, update)
    return {"session": public_session(updated), "evidence": evidence, "diagnosis": diagnosis}


@router.post("/sessions/{session_id}/execute")
async def execute_transfer(
    session_id: str,
    authorization: str = Header(...),
    _: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
    control: DemoFaultControl = Depends(get_demo_fault_control),
    buffer: LiveTelemetryBuffer = Depends(get_live_telemetry_buffer),
    database: DemoDatabase = Depends(get_demo_database),
) -> dict[str, Any]:
    session = _session_or_404(store, session_id)
    if session.get("mode") == "BLIND_RANDOM":
        raise HTTPException(
            status_code=409,
            detail="Use the blind run action so scenario identity remains sealed",
        )
    return await _execute_session(session_id, authorization, store, control, buffer, database)


@router.post("/sessions/{session_id}/run")
async def run_blind_challenge(
    session_id: str,
    authorization: str = Header(...),
    _: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
    control: DemoFaultControl = Depends(get_demo_fault_control),
    workload: SustainedDemoWorkload = Depends(get_demo_workload_runner),
    buffer: LiveTelemetryBuffer = Depends(get_live_telemetry_buffer),
    database: DemoDatabase = Depends(get_demo_database),
) -> dict[str, Any]:
    session = _session_or_404(store, session_id)
    if session.get("mode") != "BLIND_RANDOM":
        raise HTTPException(status_code=409, detail="Session is not a blind random challenge")
    if session["state"] != "PREPARED":
        raise HTTPException(status_code=409, detail="Blind challenge has already started")

    profile = workload.profile
    # Preserve legacy short-run behavior; only >=70s uses the audited v1 policy.
    phase19b2_enabled = workload.config.challenge_seconds >= 70
    baseline_started_at = datetime.now(UTC)

    def workload_start(value: dict[str, Any]) -> None:
        if value["state"] != "PREPARED":
            raise ValueError("blind challenge has already started")
        value["state"] = "BASELINE_RUNNING"
        value["snapshots"]["model_workload"] = {
            "status": "RUNNING",
            "profile": profile,
            "phases": [],
        }
        append_demo_event(
            value,
            "blind_workload_started",
            "RUNNING",
            (
                "Observable baseline traffic started. The committed challenge identity "
                "remains sealed."
            ),
        )

    try:
        await store.mutate(session_id, workload_start)
        if phase19b2_enabled:
            # Durable policy prevents a later rolling-window fallback.
            def mark_challenge_only_policy(value: dict[str, Any]) -> None:
                value["snapshots"]["model_window_policy"] = "challenge_only_v1"
            await store.mutate(session_id, mark_challenge_only_policy)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    baseline = await workload.run_phase(session_id, "baseline", workload.config.baseline_seconds)
    try:
        bridge_window = await workload.require_recent_events(baseline_started_at)
    except DemoTelemetryNotReady as exc:
        telemetry_reason = str(exc)

        def telemetry_failure(value: dict[str, Any]) -> None:
            value["state"] = "TELEMETRY_NOT_READY"
            value["analysis_status"] = "TELEMETRY_NOT_READY"
            value["snapshots"]["model_workload"] = {
                "status": "TELEMETRY_NOT_READY",
                "profile": profile,
                "phases": [baseline],
                "reason": telemetry_reason,
            }
            append_demo_event(
                value,
                "telemetry_preflight_failed",
                "BLOCKED",
                "Current service-event telemetry was not available; no challenge ran.",
            )

        await store.mutate(session_id, telemetry_failure)
        raise HTTPException(status_code=409, detail=telemetry_reason) from exc

    session = _session_or_404(store, session_id)
    activation: dict[str, Any] | None = None
    if session["scenario"]["fault_id"] is not None:
        try:
            activation = control.arm(
                session,
                duration_seconds=max(90, round(workload.config.challenge_seconds + 30)),
            )
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        def arm_update(value: dict[str, Any]) -> None:
            value["state"] = "FAULT_ARMED"
            value["activation"] = {
                "activation_id": activation["activation_id"],
                "armed_at": activation["activated_at"],
                "expires_at": activation["expires_at"],
                "cleared_at": None,
            }
            append_demo_event(
                value,
                "blind_challenge_started",
                "RUNNING",
                "The committed condition is active; its identity remains sealed.",
            )

        await store.mutate(session_id, arm_update)
    else:

        def normal_start_update(value: dict[str, Any]) -> None:
            value["state"] = "CHALLENGE_RUNNING"
            append_demo_event(
                value,
                "blind_challenge_started",
                "RUNNING",
                "The committed condition is active; its identity remains sealed.",
            )

        await store.mutate(session_id, normal_start_update)

    phase19b2_model: dict[str, Any] | None = None
    phase19b2_reason: str | None = None
    try:
        execution = await _execute_session(
            session_id, authorization, store, control, buffer, database
        )
        challenge = await workload.run_phase(
            session_id, "challenge", workload.config.challenge_seconds
        )
        # The frozen model sees only observables. Evaluate before cleanup/recovery.
        if phase19b2_enabled:
            try:
                from .phase19b2_window import infer_observable
                bounded_snapshot = await workload.require_challenge_model_window(challenge)
                candidate_model = infer_observable(bounded_snapshot, get_frozen_artifacts())
                # Blind observational proof only. No scenario/label/fault-control access.
                from .phase19b3_observability import collect_observable_evidence
                candidate_model["observability"] = collect_observable_evidence(
                    workload.buffer, session_id, bounded_snapshot
                )
                def preserve_model_before_recovery(value: dict[str, Any]) -> None:
                    value["snapshots"]["phase19b2_challenge_model"] = candidate_model
                await store.mutate(session_id, preserve_model_before_recovery)
                phase19b2_model = candidate_model
            except (DemoTelemetryNotReady, RuntimeError, ValueError) as exc:
                phase19b2_reason = f"{type(exc).__name__}: {exc}"
    finally:
        if activation is not None:
            control.clear(session_id)

            def cleared(value: dict[str, Any]) -> None:
                if value.get("activation"):
                    value["activation"]["cleared_at"] = datetime.now(UTC).isoformat()

            await store.mutate(session_id, cleared)

    recovery = await workload.run_phase(session_id, "recovery", workload.config.recovery_seconds)
    try:
        if phase19b2_enabled:
            if phase19b2_model is None:
                raise DemoTelemetryNotReady(
                    phase19b2_reason or "challenge-only v1 inference was unavailable"
                )
            model_window = phase19b2_model["window"]
        else:
            model_window = await workload.require_model_window()
    except DemoTelemetryNotReady as exc:
        window_reason = str(exc)

        def window_failure(value: dict[str, Any]) -> None:
            value["analysis_status"] = "TELEMETRY_NOT_READY"
            value["snapshots"]["model_workload"] = {
                "status": "TELEMETRY_NOT_READY",
                "profile": profile,
                "phases": [baseline, challenge, recovery],
                "bridge_preflight": bridge_window,
                "reason": window_reason,
            }
            append_demo_event(
                value,
                "model_window_not_ready",
                "BLOCKED",
                "The transfer evidence is safe, but a complete model window is unavailable.",
            )

        await store.mutate(session_id, window_failure)
        raise HTTPException(status_code=409, detail=window_reason) from exc

    def workload_ready(value: dict[str, Any]) -> None:
        value["analysis_status"] = "WINDOW_READY"
        value["snapshots"]["model_workload"] = {
            "status": "READY",
            "profile": profile,
            "phases": [baseline, challenge, recovery],
            "bridge_preflight": bridge_window,
            "model_window": model_window,
            "ground_truth_used": False,
        }
        append_demo_event(
            value,
            "model_window_ready",
            "READY",
            "A genuine 60-second observable window is ready for frozen-model analysis.",
        )

    updated = await store.mutate(session_id, workload_ready)
    return {
        "session": public_session(updated),
        "evidence": execution["evidence"],
        "workload": updated["snapshots"]["model_workload"],
    }


@router.post("/sessions/{session_id}/analyze")
async def analyze_session(
    session_id: str,
    authorization: str = Header(...),
    _: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
    assistant: GroundedIncidentAssistant = Depends(get_incident_assistant),
) -> dict[str, Any]:
    session = await _current_session(store, session_id)
    _require_open(session)
    _require(
        session["state"] != "AWAITING_REVIEW" or bool(session.get("transfer_id")),
        "This payment failed before it got a payment ID. Use the evidence-based diagnosis.",
    )
    if session["state"] not in {
        "AWAITING_REVIEW",
        "APPROVED",
        "RECOVERED",
        "COMPLETED",
        "COMPLETED_SLOW",
    } or not session.get("transfer_id"):
        raise HTTPException(status_code=409, detail="No executed transfer is available to analyze")
    transfer_id = session["transfer_id"]
    normalized = await _normalized_evidence(transfer_id, authorization)
    raw = await _raw_evidence(transfer_id, authorization)
    saved_snapshot = session.get("snapshots") or {}
    saved_model = saved_snapshot.get("phase19b2_challenge_model")
    if session.get("mode") != "BLIND_RANDOM":
        # One payment is not 60 seconds of traffic. Never borrow another run's window.
        saved_model = {
            "status": "NOT_ENOUGH_TRAFFIC",
            "reason": "The trained AI needs 60 seconds of traffic; this demo sent one payment.",
            "scope": "single_payment",
            "result": None,
        }
    if saved_snapshot.get("model_window_policy") == "challenge_only_v1" and (
        not isinstance(saved_model, dict) or saved_model.get("status") != "EVALUATED"
    ):
        raise HTTPException(status_code=409, detail="Challenge-only model decision not ready")
    try:
        if saved_model is None:
            intelligence = build_transfer_intelligence(
                raw, get_live_telemetry_buffer(), get_frozen_artifacts()
            )
        else:
            intelligence = build_transfer_intelligence(
                raw, get_live_telemetry_buffer(), get_frozen_artifacts(),
                model_override=saved_model,
            )
    except Exception as exc:
        intelligence = {
            "decision_authority": {
                "workflow_and_journal": "authoritative",
                "machine_learning": "temporarily unavailable",
                "ground_truth_used": False,
            },
            "model": {"status": "UNAVAILABLE", "reason": type(exc).__name__, "result": None},
        }
    if session.get("mode") == "BLIND_RANDOM" and intelligence["model"]["status"] != "EVALUATED":
        raise HTTPException(
            status_code=409,
            detail=(
                "Blind challenge analysis requires an evaluated frozen-model window; "
                f"observed {intelligence['model']['status']}"
            ),
        )
    explanation = await assistant.explain(
        normalized, intelligence, IncidentAssistantRequest(focus="overview")
    )
    # GroundedIncidentAssistant returns its validated API-ready dictionary.
    # Keep compatibility with protocol-conforming test/providers that return a
    # Pydantic response object, but never require a second serialization pass.
    assistant_json = (
        explanation.model_dump(mode="json") if hasattr(explanation, "model_dump") else explanation
    )

    def update(value: dict[str, Any]) -> None:
        value["analysis_status"] = "READY"
        value["snapshots"]["latest_evidence"] = normalized
        value["snapshots"]["intelligence"] = intelligence
        value["snapshots"]["assistant"] = assistant_json
        append_demo_event(
            value,
            "case_analyzed",
            "READY",
            "Evidence, frozen-model channel and grounded explanation are ready for review.",
        )

    updated = await store.mutate(session_id, update)
    return {
        "session": public_session(updated),
        "evidence": normalized,
        "intelligence": intelligence,
        "assistant": assistant_json,
        "diagnosis": session.get("diagnosis"),
    }


@router.post("/sessions/{session_id}/reveal")
async def reveal_blind_challenge(
    session_id: str,
    _: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
) -> dict[str, Any]:
    session = await _current_session(store, session_id)
    if session.get("mode") not in {"BLIND_RANDOM", "MYSTERY"}:
        raise HTTPException(status_code=409, detail="Session is not a blind random challenge")
    _require_open(session)
    if session["mode"] == "MYSTERY":
        _require(bool(session.get("diagnosis")), "Diagnose the payment before the reveal")
    elif session.get("analysis_status") != "READY":
        raise HTTPException(
            status_code=409,
            detail="Complete evidence analysis before revealing the committed scenario",
        )
    if session["challenge"].get("revealed_at") is not None:
        return {
            "session": public_session(session),
            "comparison": session["snapshots"]["challenge_comparison"],
        }
    try:
        comparison = (
            build_mystery_comparison(session)
            if session["mode"] == "MYSTERY"
            else build_blind_comparison(session)
        )
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    revealed_at = datetime.now(UTC).isoformat()

    def update(value: dict[str, Any]) -> None:
        if value["challenge"].get("revealed_at") is not None:
            return
        value["challenge"]["revealed_at"] = revealed_at
        value["challenge"]["revealed_nonce"] = value["challenge"].pop("secret_nonce")
        value["snapshots"]["challenge_comparison"] = comparison
        append_demo_event(
            value,
            "challenge_revealed",
            "VERIFIED",
            (
                "The real cause was revealed after the analysis was saved; its cryptographic "
                "commitment was verified."
            ),
        )

    updated = await store.mutate(session_id, update)
    return {"session": public_session(updated), "comparison": comparison}


@router.post("/sessions/{session_id}/apply-fix")
async def apply_fix(
    session_id: str,
    _: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
    control: DemoFaultControl = Depends(get_demo_fault_control),
) -> dict[str, Any]:
    """Remove the cause. This alone proves nothing; the health check does that."""
    session = await _current_session(store, session_id)
    if (session.get("fix") or {}).get("status") == "APPLIED":
        return public_session(session)
    _require_open(session)
    _require(
        session["state"] in {"AWAITING_REVIEW", "COMPLETED", "COMPLETED_SLOW"},
        "There is no diagnosed payment to fix",
    )
    activation = session.get("activation") or {}
    if activation and activation.get("cleared_at") is None:
        try:
            control.require_owned(session_id)
        except RuntimeError:
            # Someone or something else removed the fault, so a fix cannot be proven.
            await store.mutate(session_id, _end_timer)
            raise HTTPException(status_code=409, detail=START_NEW_ONLY) from None
        control.clear(session_id)

    def update(value: dict[str, Any]) -> None:
        now = datetime.now(UTC).isoformat()
        value["fix"] = {"status": "APPLIED", "applied_at": now}
        value.setdefault("health_check", {"status": "NOT_RUN", "attempts": []})
        if value.get("activation") and value["activation"].get("cleared_at") is None:
            value["activation"]["cleared_at"] = now
        append_demo_event(
            value, "fix_applied", "NEEDS_CHECK", "Fix applied. The service still has to be checked."
        )

    return public_session(await store.mutate(session_id, update))


@router.post("/sessions/{session_id}/health-check")
async def health_check(
    session_id: str,
    authorization: str = Header(...),
    _: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
    database: DemoDatabase = Depends(get_demo_database),
) -> dict[str, Any]:
    """Log the demo customer in and send a real Rs 0.01 test payment."""
    await _current_session(store, session_id)

    def start(value: dict[str, Any]) -> None:
        _require_open(value)
        _require(
            value["state"] in {"AWAITING_REVIEW", "COMPLETED", "COMPLETED_SLOW"},
            "The health check cannot run in the current state",
        )
        _require(
            (value.get("fix") or {}).get("status") == "APPLIED",
            "Apply the fix before the health check",
        )
        check = value.setdefault("health_check", {})
        _require(
            check.get("status") != "RUNNING" or _stale(value), "The health check is already running"
        )
        check["status"] = "RUNNING"

    session = await store.mutate(session_id, start)
    paused = list(session["health_check"].get("paused_payments") or [])
    try:
        outcome = await run_health_check(_service, _demo_customer_authorization, session_id)
    except HTTPException as exc:
        outcome = {
            "passed": False,
            "attempts": [{"passed": False, "reason": f"The check could not run: {exc.detail}"}],
        }
    paused += [item["transfer_id"] for item in outcome["attempts"] if item.get("paused")]
    if outcome["passed"] and paused:
        paused = await finish_paused_payments(_service, authorization, session_id, paused)

    def finish(value: dict[str, Any]) -> None:
        value["health_check"] = {
            "status": "PASSED" if outcome["passed"] else "FAILED",
            "checked_at": datetime.now(UTC).isoformat(),
            "method": "Demo login and Rs 0.01 test payment between two health check accounts",
            "attempts": outcome["attempts"],
            "paused_payments": paused,
        }
        append_demo_event(
            value,
            "health_checked",
            value["health_check"]["status"],
            outcome["attempts"][-1]["reason"],
        )

    checked = await store.mutate(session_id, finish)
    return public_session(await _check_money_after_fix(store, checked, database))


@router.post("/sessions/{session_id}/approve")
async def approve_recovery(
    session_id: str,
    payload: DemoApproval,
    identity: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
    database: DemoDatabase = Depends(get_demo_database),
) -> dict[str, Any]:
    current = await _current_session(store, session_id)
    if (current.get("health_check") or {}).get("status") == "PASSED":
        # The last look before the decision, so the engineer approves what is true now.
        await _check_money_after_fix(store, current, database)

    def update(value: dict[str, Any]) -> None:
        _require_open(value)
        _require(value["state"] == "AWAITING_REVIEW", "Only a paused case can be approved")
        _require(
            value.get("mode") != "BLIND_RANDOM" or value["analysis_status"] == "READY",
            "Inspect and explain evidence before approval",
        )
        _require(
            (value.get("fix") or {}).get("status") == "APPLIED", "Apply the fix before approval"
        )
        _require(
            (value.get("health_check") or {}).get("status") == "PASSED",
            "The health check must pass before approval",
        )
        value["state"] = "APPROVED"
        value["approval"] = {
            "decision": "RESUME_SAME_TRANSFER",
            "note": payload.note,
            "approved_by": identity["subject"],
            "approved_at": value["updated_at"],
        }
        append_demo_event(
            value,
            "recovery_approved",
            "APPROVED",
            "Engineer approved finishing the same payment once. Recovery has not run yet.",
        )

    return public_session(await store.mutate(session_id, update))


@router.post("/sessions/{session_id}/recover")
async def recover_session(
    session_id: str,
    authorization: str = Header(...),
    _: dict = Depends(_engineer),
    store: DemoSessionStore = Depends(get_demo_store),
    control: DemoFaultControl = Depends(get_demo_fault_control),
    database: DemoDatabase = Depends(get_demo_database),
) -> dict[str, Any]:
    await _current_session(store, session_id)

    def start(value: dict[str, Any]) -> None:
        _require_open(value)
        retry = value["state"] == "RECOVERING" and _stale(value)
        _require(
            value["state"] == "APPROVED" or retry,
            "Engineer approval is required before recovery",
        )
        _require(
            (value.get("fix") or {}).get("status") == "APPLIED"
            and (value.get("health_check") or {}).get("status") == "PASSED",
            "Apply the fix and pass the health check before recovery",
        )
        _require(control.read() is None, "Clear the active fault before recovery")
        value["state"] = "RECOVERING"

    # Only one request can move APPROVED to RECOVERING, so a double click runs once.
    session = await store.mutate(session_id, start)
    try:
        evidence, proof = await _recover_once(session, authorization, database)
    except Exception:

        def undo(value: dict[str, Any]) -> None:
            value["state"] = "APPROVED"
            append_demo_event(
                value, "recovery_failed", "FAILED", "Recovery was not confirmed. Try again."
            )

        await store.mutate(session_id, undo)
        raise

    def update(value: dict[str, Any]) -> None:
        value["state"] = "RECOVERED"
        value["transfer_id"] = evidence["transfer_id"]
        value["verification"] = {
            "status": "VERIFIED",
            "same_transfer_id": evidence["transfer_id"],
            "same_idempotency_key": session["transfer"]["idempotency_key"],
            "sent_for_the_first_time": session["transfer_id"] is None,
            "single_funds_movement": True,
            "balanced_journal": True,
            "source_balance_minor": proof["source_after_minor"],
            "destination_balance_minor": proof["destination_after_minor"],
        }
        value["snapshots"]["evidence_after_recovery"] = evidence
        value["snapshots"]["money_after_recovery"] = proof
        append_demo_event(
            value,
            "recovery_verified",
            "VERIFIED",
            "The same payment finished. Money moved once and the record was saved.",
        )

    updated = await store.mutate(session_id, update)
    return {"session": public_session(updated), "evidence": evidence}


async def _finish_payment(
    session: dict[str, Any], authorization: str, database: DemoDatabase
) -> tuple[str, bool]:
    """Finish the same payment once. Returns its ID and whether it had a saved case."""
    session_id, transfer = session["session_id"], session["transfer"]
    transfer_id = session["transfer_id"]
    if transfer_id is None:
        # An earlier recovery attempt may have reached Transaction, so look first.
        saved = await database.saved_case(transfer["idempotency_key"])
        _require(saved is not None, "The database could not be checked before recovery")
        transfer_id = saved.get("id")
    with demo_correlation(session_id, "recover"):
        if transfer_id is None:
            result = await _service(
                "transaction",
                "/internal/v1/transfers",
                await _demo_customer_authorization(),
                transfer,
            )
        else:
            result = await _service(
                "transaction",
                f"/internal/v1/transfers/{transfer_id}/resume",
                authorization,
                {"note": session["approval"]["note"]},
            )
    _require(result["state"] == "COMPLETED", "Reviewed transfer did not complete")
    return str(transfer_id or result["id"]), session["transfer_id"] is not None


async def _recover_once(
    session: dict[str, Any], authorization: str, database: DemoDatabase
) -> tuple[dict[str, Any], dict[str, Any]]:
    transfer_id, had_case = await _finish_payment(session, authorization, database)
    evidence = await _normalized_evidence(transfer_id, authorization)
    proof = await _money_proof(session, session["snapshots"]["balances_before"], database)
    history = evidence["case_history"]
    amount = session["transfer"]["amount_minor"]
    journal_entries = (evidence.get("journal") or {}).get("entries") or []
    verified = (
        evidence["state"] == "COMPLETED"
        and evidence["funds_status"] == "COMMITTED"
        # A payment that was never saved before has no earlier failure to review there.
        and (not had_case or (bool(history["reviews"]) and bool(history["recoveries"])))
        and proof["source_after_minor"] == proof["source_before_minor"] - amount
        and proof["destination_after_minor"] == proof["destination_before_minor"] + amount
        and proof["transfer_count"] == 1
        and proof["ledger_record_count"] == 1
        and len(journal_entries) == 2
        and {entry["direction"] for entry in journal_entries} == {"DEBIT", "CREDIT"}
    )
    _require(verified, "Recovery evidence did not pass financial checks")
    return evidence, proof
