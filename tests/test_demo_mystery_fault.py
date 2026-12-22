"""Mystery mode must not leak the answer before the reveal."""

from __future__ import annotations

import asyncio
import hashlib
import json

import pytest
from app import demo_orchestration as d

from tests.demo_harness import FAULT_SCENARIOS, demo_system, nonce_for

FAULT_IDS = {item.fault_id for item in d.DEMO_SCENARIOS.values() if item.fault_id}
TITLES = {item.title for key, item in d.DEMO_SCENARIOS.items() if key in FAULT_SCENARIOS}
FORBIDDEN = {*FAULT_SCENARIOS, *FAULT_IDS, *TITLES, "controlled fault", "payment->"}


def leaks(text: str) -> list[str]:
    return [term for term in FORBIDDEN if term.lower() in text.lower()]


@pytest.mark.parametrize("scenario_id", FAULT_SCENARIOS)
def test_nothing_reveals_the_fault_before_the_reveal(tmp_path, monkeypatch, scenario_id):
    nonce = nonce_for(scenario_id)
    monkeypatch.setattr(d.secrets, "token_hex", lambda _: nonce)

    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            session_id = await demo.start(mode="MYSTERY")
            assert (await demo.step(session_id, "reveal")).status_code == 409
            result = (await demo.step(session_id, "execute")).json()
            transfer_id = result["session"]["transfer_id"]
            transfer = f"/api/v1/transfers/{transfer_id}"
            await demo.call("GET", "/api/v1/demo/readiness")
            await demo.call("GET", "/api/v1/demo/sessions")
            await demo.call("GET", f"/api/v1/demo/sessions/{session_id}")
            if transfer_id:
                await demo.call("GET", transfer)
                await demo.call("GET", f"{transfer}/evidence")
                exported = await demo.call("GET", f"{transfer}/evidence/export")
                assert exported.status_code == 409
                skip = await demo.call("POST", f"{transfer}/resume", json={"note": "Skip the fix"})
                assert skip.status_code == 409
            await demo.call("GET", "/api/v1/transfers")
            await demo.call("GET", "/api/v1/engineer/review-queue")
            assert (await demo.step(session_id, "apply-fix")).status_code == 200
            assert (await demo.step(session_id, "health-check")).status_code == 200

            everything = "\n".join(demo.responses)
            assert leaks(everything) == []
            assert nonce not in everything
            assert leaks(demo.gateway_log_text) == []
            sealed = json.loads(demo.responses[0])["scenario"]
            assert sealed["scenario_id"] == "SEALED_MYSTERY_FAULT"
            assert [sealed[key] for key in ("fault_id", "target", "expected_step")] == [None] * 3

            revealed = (await demo.step(session_id, "reveal")).json()
            comparison = revealed["comparison"]
            assert comparison["result"] == "CORRECT", comparison
            assert comparison["real"]["scenario_id"] == scenario_id
            assert comparison["commitment_verified"] is True
            if transfer_id:
                assert (await demo.call("GET", f"{transfer}/evidence/export")).status_code == 200

    asyncio.run(scenario())


def _saved_mystery(monkeypatch, scenario_id: str, cause: str, service: str | None) -> dict:
    nonce = nonce_for(scenario_id)
    monkeypatch.setattr(d.secrets, "token_hex", lambda _: nonce)
    session = d.new_session(d.DemoSessionCreate(mode="MYSTERY"), "engineer")
    session["diagnosis"] = {
        "cause": cause,
        "service": service,
        "title": "Test",
        "confidence": "MEDIUM",
    }
    return session


def test_wrong_and_unknown_answers_are_shown(monkeypatch):
    wrong = _saved_mystery(monkeypatch, "ledger-database-lock", "NO_REPLY", "ledger")
    comparison = d.build_mystery_comparison(wrong)
    assert comparison["result"] == "WRONG"
    assert (comparison["cause_correct"], comparison["service_correct"]) == (False, True)
    other = _saved_mystery(monkeypatch, "account-error-response", "INTERNAL_ERROR", "ledger")
    assert d.build_mystery_comparison(other)["result"] == "WRONG"
    unknown = _saved_mystery(monkeypatch, "ledger-database-lock", "UNKNOWN", "ledger")
    assert d.build_mystery_comparison(unknown)["result"] == "UNKNOWN"


def test_commitment_cannot_be_guessed_by_trying_every_fault():
    session = d.new_session(d.DemoSessionCreate(mode="MYSTERY"), "engineer")
    challenge = d.public_session(session)["challenge"]
    assert "secret_nonce" not in challenge
    assert len(session["challenge"]["secret_nonce"]) == 64
    version = challenge["selector_version"]
    guesses = {
        hashlib.sha256(text.encode()).hexdigest()
        for item in FAULT_SCENARIOS
        for text in (item, f"{version}:{item}", f"{version}::{item}")
    }
    assert challenge["commitment_sha256"] not in guesses


def test_mystery_reaches_all_26_faults_and_rejects_a_chosen_one():
    seen = {
        d.new_session(d.DemoSessionCreate(mode="MYSTERY"), "x")["scenario"]["scenario_id"]
        for _ in range(1500)
    }
    assert seen == set(FAULT_SCENARIOS) and len(seen) == 26
    with pytest.raises(ValueError, match="selects the fault on the server"):
        d.DemoSessionCreate(mode="MYSTERY", scenario_id="ledger-database-lock")


def test_mystery_cases_from_the_first_version_can_still_be_verified():
    nonce = "a" * 64
    scenario_id = d._blind_scenario_id_for_version(nonce, d.MYSTERY_V1_VERSION)
    challenge = {
        "selector_version": d.MYSTERY_V1_VERSION,
        "secret_nonce": nonce,
        "commitment_sha256": d._blind_commitment(
            nonce, scenario_id, selector_version=d.MYSTERY_V1_VERSION
        ),
    }
    assert scenario_id in d.MYSTERY_V1_SCENARIO_IDS and len(d.MYSTERY_V1_SCENARIO_IDS) == 9
    assert d.verify_blind_commitment(challenge, scenario_id)
