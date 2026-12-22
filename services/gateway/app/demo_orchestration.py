"""Persisted, evidence-first orchestration for the judge-facing live demo."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal
from uuid import uuid4

from faultweave_common.logging import reset_correlation_context, set_correlation_context
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DEMO_CONTRACT_VERSION = "21.0"
DEMO_ROOT = Path(os.getenv("FAULTWEAVE_DEMO_ROOT", "/faultweave-demo"))
FAULT_CONTROL_PATH = Path(os.getenv("FAULT_CONTROL_PATH", "/faultweave-control/active_fault.json"))
BLIND_CHALLENGE_VERSION = "phase19a-v1"
MODEL_READY_SELECTOR_VERSION = "phase19b4-research-v1"
MODEL_READY_BLIND_SCENARIO_IDS = (
    "normal-transfer",
    "payment-service-unavailable",
    "ledger-service-unavailable",
    "ledger-response-timeout",
    "account-error-response",
)
BLIND_SCENARIO_IDS = (
    "normal-transfer",
    "payment-service-unavailable",
    "ledger-service-unavailable",
    "account-response-timeout",
    "ledger-response-timeout",
    "account-error-response",
)

MYSTERY_VERSION = "mystery-v2"
# Kept so that mystery cases saved by the first version can still be verified.
MYSTERY_V1_VERSION = "mystery-v1"
MYSTERY_V1_SCENARIO_IDS = (
    "payment-service-unavailable",
    "ledger-service-unavailable",
    "account-response-timeout",
    "ledger-response-timeout",
    "account-error-response",
    "ledger-error-response",
    "ledger-slow-database",
    "ledger-database-lock",
    "ledger-no-free-connections",
)
# The presenter needs time to explain. The fault still ends by itself in case
# the laptop or gateway stops, but an ended timer never counts as a fix.
FAULT_LIFETIME_SECONDS = 900
HEALTH_CHECK_KEY_PREFIX = "healthcheck-"
FINISHED_STATES = frozenset({"RECOVERED", "COMPLETED"})
_TRANSFER_KEY = re.compile(r"^(demo-[a-zA-Z0-9]+)-transfer$")
_REVEALING_TEXT = re.compile(
    r"(?i)\s*(?:during|by|from)?\s*\b(?:a\s+)?controlled (?:fault|downstream timeout)"
)


class DemoScenario(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario_id: str
    title: str
    summary: str
    fault_id: str | None = None
    target: str | None = None
    intensity: str | None = None
    expected_step: str | None = None
    expected_funds_status: str
    recommended: bool = False


def _scenario(**values: Any) -> DemoScenario:
    return DemoScenario(**values)


# Every service offers the same five failures. Ledger also offers a database lock.
# Other services get no lock: a stuck request there can still move money after
# the fix, before anyone approved it.
_CALLER = {
    "authentication": "gateway",
    "transaction": "gateway",
    "payment": "transaction",
    "account": "payment",
}
_STEP = {
    "authentication": "customer_login",
    "transaction": "transfer_request",
    "payment": "payment_execution",
    "account": "account_commit",
}
_FAILURES = {
    "service-unavailable": (
        "SERVICE_UNAVAILABLE", "high", "{name} service unavailable",
        "{name} refuses every request.",
    ),
    "response-timeout": (
        "DOWNSTREAM_TIMEOUT", "medium", "{name} does not reply",
        "{caller} asks and gets no answer.",
    ),
    "error-response": (
        "DOWNSTREAM_ERROR_BURST", "high", "{name} internal error", "{name} answers with an error.",
    ),
    "slow-database": (
        "DATABASE_HIGH_LATENCY", "high", "{name} database is slow",
        "The payment completes, but {name} takes too long.",
    ),
    "no-free-connections": (
        "CONNECTION_POOL_EXHAUSTION", "high", "{name} connection pool is full",
        "{name} cannot get a database connection.",
    ),
}
_ORIGINAL_IDS = frozenset(
    {"payment-service-unavailable", "account-response-timeout", "account-error-response"}
)


def _added_scenarios() -> dict[str, DemoScenario]:
    result = {}
    for service, caller in _CALLER.items():
        names = {
            "name": service.capitalize(),
            "caller": "API Gateway" if caller == "gateway" else caller.capitalize(),
        }
        for suffix, (fault_id, intensity, title, summary) in _FAILURES.items():
            scenario_id = f"{service}-{suffix}"
            if scenario_id in _ORIGINAL_IDS:
                continue
            slow = fault_id == "DATABASE_HIGH_LATENCY"
            early = caller == "gateway"
            result[scenario_id] = _scenario(
                scenario_id=scenario_id,
                title=title.format(**names),
                summary=summary.format(**names),
                fault_id=fault_id,
                target=f"{caller}->{service}" if fault_id == "DOWNSTREAM_TIMEOUT" else service,
                intensity=intensity,
                expected_step=None if slow else _STEP[service],
                expected_funds_status=(
                    "COMMITTED" if slow else "NOT_ATTEMPTED" if early else "UNKNOWN"
                ),
            )
    return result


DEMO_SCENARIOS = MappingProxyType(
    {
        "normal-transfer": _scenario(
            scenario_id="normal-transfer",
            title="Successful account-to-account transfer",
            summary="Authenticate, validate, move funds once, post a balanced journal and finish.",
            expected_funds_status="COMMITTED",
            recommended=True,
        ),
        "payment-service-unavailable": _scenario(
            scenario_id="payment-service-unavailable",
            title="Payment service unavailable",
            summary="Transaction cannot confirm that Payment accepted the instruction.",
            fault_id="SERVICE_UNAVAILABLE",
            target="payment",
            intensity="high",
            expected_step="payment_execution",
            expected_funds_status="UNKNOWN",
            recommended=True,
        ),
        "ledger-service-unavailable": _scenario(
            scenario_id="ledger-service-unavailable",
            title="Ledger unavailable after funds commit",
            summary="Funds commit once, but Payment cannot obtain the journal confirmation.",
            fault_id="SERVICE_UNAVAILABLE",
            target="ledger",
            intensity="high",
            expected_step="ledger_posting",
            expected_funds_status="COMMITTED",
            recommended=True,
        ),
        "account-response-timeout": _scenario(
            scenario_id="account-response-timeout",
            title="Account dependency timeout",
            summary="Payment cannot confirm the account commit outcome and pauses for review.",
            fault_id="DOWNSTREAM_TIMEOUT",
            target="payment->account",
            intensity="medium",
            expected_step="account_commit",
            expected_funds_status="UNKNOWN",
        ),
        "ledger-response-timeout": _scenario(
            scenario_id="ledger-response-timeout",
            title="Ledger confirmation timeout",
            summary="Committed funds are preserved while the journal confirmation is reconciled.",
            fault_id="DOWNSTREAM_TIMEOUT",
            target="payment->ledger",
            intensity="medium",
            expected_step="ledger_posting",
            expected_funds_status="COMMITTED",
        ),
        "account-error-response": _scenario(
            scenario_id="account-error-response",
            title="Account service error response",
            summary="A controlled account error stops the workflow before commit is confirmed.",
            fault_id="DOWNSTREAM_ERROR_BURST",
            target="account",
            intensity="high",
            expected_step="account_commit",
            expected_funds_status="UNKNOWN",
        ),
        "ledger-error-response": _scenario(
            scenario_id="ledger-error-response",
            title="Ledger internal error",
            summary="Money moves once, then Ledger answers with an internal error.",
            fault_id="DOWNSTREAM_ERROR_BURST",
            target="ledger",
            intensity="high",
            expected_step="ledger_posting",
            expected_funds_status="COMMITTED",
        ),
        "ledger-slow-database": _scenario(
            scenario_id="ledger-slow-database",
            title="Ledger database is slow",
            summary="The payment completes, but saving the Ledger record is slow.",
            fault_id="DATABASE_HIGH_LATENCY",
            target="ledger",
            intensity="high",
            expected_step=None,
            expected_funds_status="COMMITTED",
        ),
        "ledger-database-lock": _scenario(
            scenario_id="ledger-database-lock",
            title="Ledger waits for a database lock",
            summary="Money moves once, then Ledger is stuck behind a database lock.",
            fault_id="DATABASE_LOCK_CONTENTION",
            target="ledger",
            intensity="high",
            expected_step="ledger_posting",
            expected_funds_status="COMMITTED",
        ),
        "ledger-no-free-connections": _scenario(
            scenario_id="ledger-no-free-connections",
            title="Ledger connection pool is full",
            summary="Money moves once, but Ledger cannot get a database connection.",
            fault_id="CONNECTION_POOL_EXHAUSTION",
            target="ledger",
            intensity="high",
            expected_step="ledger_posting",
            expected_funds_status="COMMITTED",
        ),
        **_added_scenarios(),
    }
)
MYSTERY_SCENARIO_IDS = tuple(key for key, item in DEMO_SCENARIOS.items() if item.fault_id)

# Used only after a reveal, to mark the diagnosis right or wrong.
_TRUE_CAUSE = MappingProxyType(
    {
        "SERVICE_UNAVAILABLE": "SERVICE_DOWN",
        "DOWNSTREAM_ERROR_BURST": "INTERNAL_ERROR",
        "DOWNSTREAM_TIMEOUT": "NO_REPLY",
        "DATABASE_HIGH_LATENCY": "SLOW_DATABASE",
        "DATABASE_LOCK_CONTENTION": "DATABASE_LOCK",
        "CONNECTION_POOL_EXHAUSTION": "NO_FREE_CONNECTIONS",
    }
)


class DemoSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["CONTROLLED", "MYSTERY", "BLIND_RANDOM"] = "CONTROLLED"
    scenario_id: str | None = None
    source_account_number: str = Field(default="FW-DEMO-001", min_length=3, max_length=40)
    destination_account_number: str | None = Field(default=None, min_length=3, max_length=40)
    amount_minor: int = Field(default=1000, gt=0, le=100_000_000)
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    sender_name: str = Field(default="Demo sender", min_length=2, max_length=80)
    recipient_name: str = Field(default="Demo recipient", min_length=2, max_length=80)
    payment_channel: Literal["UPI", "DEBIT_CARD", "NET_BANKING"] = "UPI"
    purpose: str = Field(default="FaultWeave demonstration", min_length=2, max_length=120)

    @field_validator("sender_name", "recipient_name", "purpose", mode="before")
    @classmethod
    def normalize_presentation_text(cls, value: Any) -> Any:
        return " ".join(value.split()) if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_mode_and_scenario(self) -> DemoSessionCreate:
        if self.mode == "CONTROLLED" and not self.scenario_id:
            raise ValueError("controlled mode requires scenario_id")
        if self.mode == "BLIND_RANDOM" and self.scenario_id is not None:
            raise ValueError("blind random mode selects the scenario on the server")
        if self.mode == "MYSTERY" and self.scenario_id is not None:
            raise ValueError("mystery mode selects the fault on the server")
        return self


class DemoApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(min_length=10, max_length=500)

    @field_validator("note", mode="before")
    @classmethod
    def strip_note(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class DemoSessionStore:
    """Atomic JSON persistence for non-financial demo control metadata."""

    def __init__(self, root: Path = DEMO_ROOT) -> None:
        self.root = root
        self._lock = asyncio.Lock()

    def _path(self, session_id: str) -> Path:
        if not session_id.startswith("demo-") or not session_id[5:].isalnum():
            raise ValueError("invalid demo session identifier")
        return self.root / "sessions" / f"{session_id}.json"

    def load(self, session_id: str) -> dict[str, Any]:
        path = self._path(session_id)
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise KeyError(session_id) from exc
        except json.JSONDecodeError as exc:
            raise RuntimeError("stored demo session is invalid") from exc
        if value.get("session_id") != session_id:
            raise RuntimeError("stored demo session identity changed")
        return value

    def save(self, session: dict[str, Any]) -> dict[str, Any]:
        session_id = str(session["session_id"])
        path = self._path(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        session["updated_at"] = datetime.now(UTC).isoformat()
        encoded = json.dumps(session, indent=2, sort_keys=True) + "\n"
        temporary = path.with_suffix(f".{uuid4().hex}.tmp")
        temporary.write_text(encoded, encoding="utf-8", newline="\n")
        os.replace(temporary, path)
        return session

    def list(self, *, limit: int = 25) -> list[dict[str, Any]]:
        """Return recent, valid demo sessions without inventing presentation history."""
        sessions: list[dict[str, Any]] = []
        directory = self.root / "sessions"
        if not directory.exists():
            return sessions
        for path in directory.glob("demo-*.json"):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(value, dict) or value.get("session_id") != path.stem:
                continue
            sessions.append(value)
        sessions.sort(
            key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""),
            reverse=True,
        )
        return sessions[:limit]

    async def mutate(self, session_id: str, operation) -> dict[str, Any]:
        async with self._lock:
            session = self.load(session_id)
            result = operation(session)
            if result is not None:
                session = result
            return self.save(session)


def _selector_pool(selector_version: str) -> tuple[str, ...]:
    if selector_version == BLIND_CHALLENGE_VERSION:
        return BLIND_SCENARIO_IDS
    if selector_version == MODEL_READY_SELECTOR_VERSION:
        return MODEL_READY_BLIND_SCENARIO_IDS
    if selector_version == MYSTERY_VERSION:
        return MYSTERY_SCENARIO_IDS
    if selector_version == MYSTERY_V1_VERSION:
        return MYSTERY_V1_SCENARIO_IDS
    raise ValueError("unknown blind selector version")


def _blind_scenario_id_for_version(secret_nonce: str, selector_version: str) -> str:
    pool = _selector_pool(selector_version)
    digest = hashlib.sha256(f"{selector_version}:{secret_nonce}".encode()).digest()
    return pool[int.from_bytes(digest[:8], "big") % len(pool)]


def _blind_scenario_id(secret_nonce: str) -> str:
    """Original Phase 19A selector remains byte-for-byte compatible."""
    return _blind_scenario_id_for_version(secret_nonce, BLIND_CHALLENGE_VERSION)


def _blind_commitment(
    secret_nonce: str, scenario_id: str, *, selector_version: str = BLIND_CHALLENGE_VERSION
) -> str:
    return hashlib.sha256(
        f"{selector_version}:{secret_nonce}:{scenario_id}".encode()
    ).hexdigest()


def verify_blind_commitment(challenge: dict[str, Any], scenario_id: str) -> bool:
    nonce = challenge.get("secret_nonce") or challenge.get("revealed_nonce")
    if not isinstance(nonce, str) or not nonce:
        return False
    selector_version = str(challenge.get("selector_version") or BLIND_CHALLENGE_VERSION)
    try:
        selected = _blind_scenario_id_for_version(nonce, selector_version)
    except ValueError:
        return False
    if not secrets.compare_digest(selected, scenario_id):
        return False
    return secrets.compare_digest(
        str(challenge.get("commitment_sha256") or ""),
        _blind_commitment(nonce, scenario_id, selector_version=selector_version),
    )


def new_session(payload: DemoSessionCreate, created_by: str) -> dict[str, Any]:
    challenge: dict[str, Any] | None = None
    if payload.mode in {"BLIND_RANDOM", "MYSTERY"}:
        selector_version = (
            MYSTERY_VERSION
            if payload.mode == "MYSTERY"
            else MODEL_READY_SELECTOR_VERSION
            if os.getenv("FAULTWEAVE_MODEL_READY_BLIND_POOL", "0") == "1"
            else BLIND_CHALLENGE_VERSION
        )
        if selector_version == MODEL_READY_SELECTOR_VERSION:
            # Check that a changed scenario catalog cannot silently make the pool invalid.
            from .phase19b3_observability import _unobservable
            expected = {item for item in BLIND_SCENARIO_IDS if not _unobservable(item)}
            if set(MODEL_READY_BLIND_SCENARIO_IDS) != expected:
                raise ValueError("model-ready blind pool no longer matches research-path coverage")
        secret_nonce = secrets.token_hex(32)
        scenario_id = _blind_scenario_id_for_version(secret_nonce, selector_version)
        scenario = DEMO_SCENARIOS[scenario_id]
        challenge = {
            "selector_version": selector_version,
            "pool_size": len(_selector_pool(selector_version)),
            "commitment_sha256": _blind_commitment(
                secret_nonce, scenario_id, selector_version=selector_version
            ),
            "secret_nonce": secret_nonce,
            "revealed_at": None,
        }
    else:
        try:
            scenario = DEMO_SCENARIOS[str(payload.scenario_id)]
        except KeyError as exc:
            raise ValueError("unsupported demo scenario") from exc
    now = datetime.now(UTC).isoformat()
    session_id = f"demo-{uuid4().hex[:16]}"
    destination = payload.destination_account_number or f"FW-{session_id[5:].upper()}"
    session = {
        "contract_version": DEMO_CONTRACT_VERSION,
        "session_id": session_id,
        "mode": payload.mode,
        "state": "PREPARED",
        "scenario": scenario.model_dump(),
        "challenge": challenge,
        "transfer": {
            "source_account_number": payload.source_account_number,
            "destination_account_number": destination,
            "amount_minor": payload.amount_minor,
            "currency": payload.currency,
            "idempotency_key": f"{session_id}-transfer",
        },
        "presentation": {
            "sender_name": payload.sender_name,
            "recipient_name": payload.recipient_name,
            "payment_channel": payload.payment_channel,
            "purpose": payload.purpose,
        },
        "transfer_id": None,
        "created_by": created_by,
        "created_at": now,
        "updated_at": now,
        "analysis_status": "NOT_REQUESTED",
        "diagnosis": None,
        "fix": {"status": "NOT_APPLIED", "applied_at": None},
        "health_check": {"status": "NOT_RUN", "attempts": []},
        "approval": None,
        "verification": None,
        "snapshots": {},
        "events": [],
    }
    append_demo_event(
        session,
        "session_prepared",
        "READY",
        (
            "Blind challenge committed on the server; its scenario remains sealed."
            if payload.mode == "BLIND_RANDOM"
            else "Mystery fault locked in on the server. It stays hidden until the reveal."
            if payload.mode == "MYSTERY"
            else "Demo case prepared; no transfer or fault has executed yet."
        ),
    )
    return session


def append_demo_event(
    session: dict[str, Any], action: str, status: str, detail: str
) -> dict[str, Any]:
    events = session.setdefault("events", [])
    event = {
        "sequence": len(events) + 1,
        "timestamp": datetime.now(UTC).isoformat(),
        "action": action,
        "status": status,
        "detail": detail,
    }
    events.append(event)
    return event


class DemoFaultControl:
    """Exclusive, bounded fault activation shared with the application services."""

    def __init__(self, path: Path = FAULT_CONTROL_PATH) -> None:
        self.path = path

    def read(self) -> dict[str, Any] | None:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            expires = datetime.fromisoformat(str(value["expires_at"]).replace("Z", "+00:00"))
        except (FileNotFoundError, KeyError, ValueError, json.JSONDecodeError):
            return None
        if expires <= datetime.now(UTC):
            self.path.unlink(missing_ok=True)
            return None
        return value

    def arm(
        self, session: dict[str, Any], *, duration_seconds: int = FAULT_LIFETIME_SECONDS
    ) -> dict[str, Any]:
        scenario = session["scenario"]
        if scenario["fault_id"] is None:
            raise ValueError("normal scenario has no fault to arm")
        active = self.read()
        if active is not None and active.get("run_id") != session["session_id"]:
            raise RuntimeError("another demo fault is already active")
        now = datetime.now(UTC)
        activation = {
            "schema_version": "1.0",
            "activation_id": uuid4().hex,
            "run_id": session["session_id"],
            "fault_id": scenario["fault_id"],
            "target": scenario["target"],
            "intensity": scenario["intensity"],
            "duration_seconds": duration_seconds,
            "activated_at": now.isoformat(),
            "expires_at": (now + timedelta(seconds=duration_seconds)).isoformat(),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(f".{uuid4().hex}.tmp")
        temporary.write_text(
            json.dumps(activation, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        if active is None and self.path.exists():
            temporary.unlink(missing_ok=True)
            raise RuntimeError("another demo fault became active")
        os.replace(temporary, self.path)
        return activation

    def require_owned(self, session_id: str) -> dict[str, Any]:
        active = self.read()
        if active is None or active.get("run_id") != session_id:
            raise RuntimeError("demo fault is not armed or has expired")
        return active

    def clear(self, session_id: str) -> None:
        active = self.read()
        if active is None:
            return
        if active.get("run_id") != session_id:
            raise RuntimeError("refusing to clear another session's fault")
        self.path.unlink(missing_ok=True)


def session_id_for_key(idempotency_key: Any) -> str | None:
    """Return the demo session that owns a transfer, using its idempotency key."""
    match = _TRANSFER_KEY.fullmatch(str(idempotency_key or ""))
    return match.group(1) if match else None


def is_health_check_key(idempotency_key: Any) -> bool:
    return str(idempotency_key or "").startswith(HEALTH_CHECK_KEY_PREFIX)


def is_sealed(session: dict[str, Any]) -> bool:
    challenge = session.get("challenge")
    return isinstance(challenge, dict) and challenge.get("revealed_at") is None


def neutral_text(value: Any) -> Any:
    """Remove wording that says a failure was injected. Facts are kept."""
    if isinstance(value, dict):
        return {key: neutral_text(item) for key, item in value.items()}
    if isinstance(value, list):
        return [neutral_text(item) for item in value]
    return _REVEALING_TEXT.sub("", value) if isinstance(value, str) else value


def timer_ended(session: dict[str, Any], *, now: datetime | None = None) -> bool:
    """True when the fault ran out by itself before anyone applied the fix."""
    activation = session.get("activation") or {}
    if (
        session.get("mode") == "BLIND_RANDOM"
        or activation.get("cleared_at") is not None
        or not activation.get("expires_at")
        or (session.get("fix") or {}).get("status") == "APPLIED"
        or session["state"] in {"TIMER_ENDED", "ABANDONED", "EXECUTION_ERROR", "RECOVERED"}
    ):
        return False
    expires = datetime.fromisoformat(str(activation["expires_at"]).replace("Z", "+00:00"))
    return expires <= (now or datetime.now(UTC))


def _request_id(session_id: str, action: str, *, force_error_bucket: bool) -> str:
    for sequence in range(1, 10_000):
        candidate = f"{session_id}-{action}-{sequence:04d}"
        bucket = int(hashlib.sha256(candidate.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        if not force_error_bucket or bucket < 0.9:
            return candidate
    raise RuntimeError("unable to create a controlled request identity")


def demo_request_id(session_id: str, action: str) -> str:
    """The request ID ``demo_correlation`` uses when ``force_error_bucket`` is set."""
    return _request_id(session_id, action, force_error_bucket=True)


@contextmanager
def demo_correlation(
    session_id: str,
    action: str,
    *,
    fault_scope: bool = True,
    force_error_bucket: bool = False,
):
    tokens = set_correlation_context(
        session_id if fault_scope else f"setup-{session_id}",
        _request_id(session_id, action, force_error_bucket=force_error_bucket),
        str(uuid4()),
    )
    try:
        yield
    finally:
        reset_correlation_context(tokens)


def public_session(session: dict[str, Any]) -> dict[str, Any]:
    """Return the UI contract without protected fault-control internals or secrets."""
    result = json.loads(json.dumps(session))
    result.pop("created_by", None)
    if result.get("approval"):
        result["approval"].pop("approved_by", None)
    snapshots = result.get("snapshots", {})
    if "assistant" in snapshots:
        snapshots["assistant"].pop("evidence_index", None)
    challenge = result.get("challenge")
    if isinstance(challenge, dict):
        challenge.pop("secret_nonce", None)
        if challenge.get("revealed_at") is None:
            result.pop("activation", None)
            if result.get("state") in {"FAULT_ARMED", "EXECUTING"}:
                result["state"] = "RUNNING"
            mystery = result.get("mode") == "MYSTERY"
            result["scenario"] = {
                "scenario_id": "SEALED_MYSTERY_FAULT" if mystery else "SEALED_RANDOM_CHALLENGE",
                "title": "Mystery fault" if mystery else "Blind random challenge",
                "summary": (
                    f"The server picked one of {challenge.get('pool_size', 9)} faults and "
                    "locked its choice. It stays hidden until the diagnosis is saved."
                    if mystery
                    else "The backend committed one verified scenario. Its identity remains sealed "
                    "until evidence analysis is complete."
                ),
                "fault_id": None,
                "target": None,
                "intensity": None,
                "expected_step": None,
                "expected_funds_status": "SEALED",
                "recommended": True,
            }
            result = neutral_text(result)
    # The trained AI and the evidence rules are always reported separately.
    result["ai_prediction"] = _ai_prediction(snapshots)
    return result


def _ai_prediction(snapshots: dict[str, Any]) -> dict[str, Any]:
    model = (snapshots.get("intelligence") or {}).get("model") or {}
    label = ((model.get("result") or {}).get("classification") or {}).get("label")
    evaluated = model.get("status") == "EVALUATED"
    return {
        "source": "TRAINED_AI_MODEL",
        "status": "EVALUATED" if evaluated else "NOT_ENOUGH_TRAFFIC",
        "label": label if evaluated else None,
        "detail": (
            "Prediction from 60 seconds of traffic."
            if evaluated
            else "The trained AI needs 60 seconds of traffic. One payment is not enough."
        ),
    }


def build_mystery_comparison(session: dict[str, Any]) -> dict[str, Any]:
    """Compare the already saved diagnosis with the real fault, right or wrong."""
    if session.get("mode") != "MYSTERY" or not session.get("challenge"):
        raise ValueError("session is not a mystery fault")
    scenario = session["scenario"]
    if not verify_blind_commitment(session["challenge"], scenario["scenario_id"]):
        raise RuntimeError("mystery fault commitment verification failed")
    diagnosis = session.get("diagnosis")
    if not diagnosis:
        raise ValueError("diagnose the payment before the reveal")
    real_cause = _TRUE_CAUSE[scenario["fault_id"]]
    real_service = str(scenario["target"]).rsplit("->", 1)[-1]
    cause_right = diagnosis["cause"] == real_cause
    service_right = diagnosis["service"] == real_service
    return {
        "commitment_verified": True,
        "real": {
            "title": scenario["title"],
            "scenario_id": scenario["scenario_id"],
            "fault_id": scenario["fault_id"],
            "cause": real_cause,
            "service": real_service,
        },
        "diagnosed": {
            "title": diagnosis["title"],
            "cause": diagnosis["cause"],
            "service": diagnosis["service"],
            "confidence": diagnosis["confidence"],
        },
        "cause_correct": cause_right,
        "service_correct": service_right,
        "result": (
            "CORRECT"
            if cause_right and service_right
            else "UNKNOWN"
            if diagnosis["cause"] == "UNKNOWN"
            else "WRONG"
        ),
    }


def build_blind_comparison(session: dict[str, Any]) -> dict[str, Any]:
    if session.get("mode") != "BLIND_RANDOM" or not session.get("challenge"):
        raise ValueError("session is not a blind random challenge")
    scenario = session["scenario"]
    challenge = session["challenge"]
    if not verify_blind_commitment(challenge, scenario["scenario_id"]):
        raise RuntimeError("blind challenge commitment verification failed")

    intelligence = (session.get("snapshots") or {}).get("intelligence") or {}
    model = intelligence.get("model") or {}
    model_result = model.get("result") or {}
    classification = model_result.get("classification") or {}
    predicted_label = classification.get("label")
    expected_label = scenario.get("fault_id") or "NORMAL"
    origin = intelligence.get("probable_origin") or {}
    facts = intelligence.get("operational_facts") or {}
    observed_step = origin.get("step") or facts.get("observed_step")
    expected_step = scenario.get("expected_step")
    return {
        "commitment_verified": True,
        "selector_version": challenge["selector_version"],
        "injected_scenario": {
            "scenario_id": scenario["scenario_id"],
            "fault_id": scenario.get("fault_id"),
            "target": scenario.get("target"),
            "expected_step": expected_step,
        },
        "model_comparison": {
            "status": model.get("status", "UNAVAILABLE"),
            "predicted_label": predicted_label,
            "expected_label": expected_label,
            "match": predicted_label == expected_label if predicted_label else None,
            "ground_truth_used_by_model": False,
        },
        "workflow_comparison": {
            "observed_service": origin.get("service") or facts.get("observed_service"),
            "observed_step": observed_step,
            "expected_step": expected_step,
            "step_match": (
                observed_step == expected_step
                if expected_step is not None
                else not bool(facts.get("failure_observed"))
            ),
            "basis": "persisted workflow evidence collected before reveal",
        },
    }
