"""Rules of the evidence-based diagnosis, without any service running."""

from __future__ import annotations

import inspect

import pytest
from app import demo_evidence, root_cause
from app.root_cause import ObservedEvidence, ServiceLog, diagnose
from pydantic import ValidationError

FAILED = {
    "payment_completed": False,
    "affected_service": "ledger",
    "calling_service": "payment",
    "logs_available": True,
    "requests_waiting_for_lock": 0,
    "requests_in_progress": 0,
    "open_connections": 2,
}


def test_timeout_and_lock_are_not_separated_by_duration():
    for waited in (3_000.0, 6_000.0, 15_000.0, 40_000.0):
        base = {**FAILED, "error_type": "ReadTimeout", "response_ms": waited}
        assert diagnose(ObservedEvidence(**base))["cause"] == "NO_REPLY"
        stuck = {**base, "requests_waiting_for_lock": 1, "requests_in_progress": 1}
        assert diagnose(ObservedEvidence(**stuck))["cause"] == "DATABASE_LOCK"


@pytest.mark.parametrize(
    "change",
    [
        {"logs_available": False},
        {"requests_waiting_for_lock": None},
        {"requests_in_progress": 1},
        {"service_logs": (ServiceLog(status_code=200, latency_ms=9000.0),)},
    ],
)
def test_timeout_without_full_proof_is_unknown(change):
    evidence = {**FAILED, "error_type": "ReadTimeout", "response_ms": 6000.0, **change}
    result = diagnose(ObservedEvidence(**evidence))
    assert (result["cause"], result["confidence"]) == ("UNKNOWN", "NONE")
    assert len(result["other_possible_causes"]) >= 2


def test_slow_500_without_logs_is_unknown():
    evidence = {**FAILED, "status_code": 500, "response_ms": 5300.0, "logs_available": False}
    assert diagnose(ObservedEvidence(**evidence))["cause"] == "UNKNOWN"


def test_normal_cold_start_is_not_called_slow():
    # 480 ms was the slowest normal Ledger call measured on the demo laptop.
    evidence = {**FAILED, "payment_completed": True, "response_ms": 480.0}
    assert diagnose(ObservedEvidence(**evidence))["cause"] == "NO_PROBLEM"


@pytest.mark.parametrize(
    "extra", ["scenario_id", "fault_id", "target", "detail", "message", "lock_key", "query"]
)
def test_evidence_has_no_place_for_the_answer(extra):
    with pytest.raises(ValidationError):
        ObservedEvidence(**FAILED, **{extra: "anything"})


def test_error_type_cannot_carry_free_text():
    with pytest.raises(ValidationError):
        ObservedEvidence(**FAILED, error_type="Service unavailable during controlled fault")
    assert demo_evidence._error_type("controlled downstream timeout") is None


def test_diagnosis_code_never_touches_fault_or_scenario_data():
    source = inspect.getsource(root_cause) + inspect.getsource(demo_evidence)
    for name in (
        "DEMO_SCENARIOS",
        "DemoFaultControl",
        "active_fault",
        "fault_injection",
        "FAULT_CONTROL",
        '"detail"',
        '"message"',
        "objid",
        "pg_locks",
        "a.query",
    ):
        assert name not in source, name
