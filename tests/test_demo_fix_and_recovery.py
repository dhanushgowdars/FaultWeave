"""Each fault must be diagnosed, fixed, checked and recovered, in that order."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from app import demo_api

from tests.demo_harness import FAULT_SCENARIOS, TRUE_CAUSE, demo_system

NOTE = {"note": "Reviewed the evidence and the health check."}


def money(session: dict, name: str) -> dict:
    return session["snapshots"][name]


@pytest.mark.parametrize("scenario_id", FAULT_SCENARIOS)
def test_fault_is_diagnosed_fixed_checked_and_recovered_once(tmp_path, monkeypatch, scenario_id):
    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            session_id, result = await demo.run(scenario_id=scenario_id)
            session, diagnosis = result["session"], result["diagnosis"]
            slow = scenario_id.endswith("slow-database")
            early = scenario_id.startswith(("authentication", "transaction")) and not slow
            assert (session["transfer_id"] is None) is early
            assert session["state"] == ("COMPLETED_SLOW" if slow else "AWAITING_REVIEW")
            assert (diagnosis["cause"], diagnosis["service"]) == TRUE_CAUSE[scenario_id], diagnosis
            assert diagnosis["is_trained_ai"] is False
            assert diagnosis["evidence"] and diagnosis["other_possible_causes"]
            assert session["ai_prediction"]["status"] == "NOT_ENOUGH_TRAFFIC"
            assert demo.control.read() is not None, "the fault must stay active"

            # Nothing may move on before the fix, including the general resume route.
            for action in ("health-check", "recover"):
                assert (await demo.step(session_id, action)).status_code == 409
            assert (await demo.step(session_id, "approve", json=NOTE)).status_code == 409
            resume = f"/api/v1/transfers/{session['transfer_id']}/resume"
            if not early:
                assert (await demo.call("POST", resume, json=NOTE)).status_code == 409

            # The health check's own payment FAILS while the fault is active.
            before_fix = await demo.test_payment(session_id)
            assert before_fix["passed"] is False, before_fix
            if before_fix["paused"]:
                demo.store.save(
                    {
                        **demo.store.load(session_id),
                        "health_check": {"paused_payments": [before_fix["transfer_id"]]},
                    }
                )

            fixed = await demo.step(session_id, "apply-fix")
            assert fixed.status_code == 200, fixed.text
            assert demo.control.read() is None
            # The fix alone is not enough.
            assert (await demo.step(session_id, "approve", json=NOTE)).status_code == 409
            if not early:
                assert (await demo.call("POST", resume, json=NOTE)).status_code == 409

            # The same check PASSES after the fix and finishes its paused payment.
            checked = (await demo.step(session_id, "health-check")).json()
            assert checked["health_check"]["status"] == "PASSED", checked["health_check"]
            assert checked["health_check"]["paused_payments"] == []

            # No money may move between the fix and the approval.
            first, after_fix = (
                money(checked, "money_after_execution"),
                money(checked, "money_after_fix"),
            )
            assert after_fix["money_moved_after_fix"] is False
            for name in ("transfer_count", "source_after_minor", "destination_after_minor"):
                assert after_fix[name] == first[name]
            moved = slow or scenario_id.startswith("ledger")
            assert first["money_moved"] is moved
            late = scenario_id == "ledger-database-lock"
            assert after_fix["record_saved_after_fix"] is late
            assert ("record_saved_after_fix" in [e["action"] for e in checked["events"]]) is late

            if slow:
                proof = money(session, "money_after_execution")
                assert (await demo.step(session_id, "approve", json=NOTE)).status_code == 409
            else:
                assert (await demo.step(session_id, "recover")).status_code == 409
                approved = await demo.step(session_id, "approve", json=NOTE)
                assert approved.status_code == 200, approved.text
                if not early:
                    assert (await demo.call("POST", resume, json=NOTE)).status_code == 409
                results = await asyncio.gather(
                    *[demo.step(session_id, "recover") for _ in range(3)]
                )
                assert sorted(item.status_code for item in results) == [200, 409, 409]
                final = next(item for item in results if item.status_code == 200).json()
                assert final["session"]["state"] == "RECOVERED"
                assert final["session"]["verification"]["sent_for_the_first_time"] is early
                assert final["session"]["transfer_id"]
                proof = money(final["session"], "money_after_recovery")
            assert proof["source_before_minor"] - proof["source_after_minor"] == 1000
            assert proof["destination_after_minor"] - proof["destination_before_minor"] == 1000
            assert (proof["transfer_count"], proof["ledger_record_count"]) == (1, 1)

            history = (await demo.call("GET", "/api/v1/transfers?limit=100")).json()["items"]
            assert [item["idempotency_key"] for item in history] == [f"{session_id}-transfer"]

    asyncio.run(scenario())


def test_normal_payment_completes_with_no_problem_found(tmp_path, monkeypatch):
    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            created = await demo.call(
                "POST",
                "/api/v1/demo/sessions",
                json={"scenario_id": "normal-transfer", "source_account_number": "FW-SOURCE"},
            )
            result = (await demo.step(created.json()["session_id"], "execute")).json()
            assert result["session"]["state"] == "COMPLETED"
            assert result["diagnosis"]["cause"] == "NO_PROBLEM"

    asyncio.run(scenario())


def test_early_failure_is_a_real_case_without_a_payment_id(tmp_path, monkeypatch):
    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            session_id, result = await demo.run(scenario_id="authentication-service-unavailable")
            session = result["session"]
            assert session["state"] == "AWAITING_REVIEW"
            assert result["evidence"]["transfer_id"] is None
            assert "No money moved" in session["events"][-2]["detail"]
            steps = session["snapshots"]["gateway_steps"]
            assert [(item["step"], item["status"]) for item in steps] == [
                ("customer_login", "STARTED"),
                ("customer_login", "FAILED"),
            ]
            # The engineer can still log in: only the demo customer's login is affected.
            login = {"username": "transfer-engineer", "password": "engineer-pass"}
            assert (await demo.call("POST", "/api/v1/auth/login", json=login)).status_code == 200
            blocked = await demo.step(session_id, "analyze")
            assert blocked.status_code == 409 and "payment ID" in blocked.json()["detail"]

    asyncio.run(scenario())


def test_recovery_never_sends_an_early_payment_twice(tmp_path, monkeypatch):
    """The first attempt reaches Transaction, but the gateway loses the answer."""

    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            session_id, _ = await demo.run(scenario_id="transaction-error-response")
            await demo.step(session_id, "apply-fix")
            await demo.step(session_id, "health-check")
            await demo.step(session_id, "approve", json=NOTE)
            real, sent = demo_api._service, []

            async def losing(target, path, *args, **kwargs):
                answer = await real(target, path, *args, **kwargs)
                if path == "/internal/v1/transfers":
                    sent.append(path)
                    raise demo_api.ServiceFailure(503, "lost", error_type="ReadTimeout")
                return answer

            monkeypatch.setattr(demo_api, "_service", losing)
            assert (await demo.step(session_id, "recover")).status_code == 503
            assert demo.store.load(session_id)["state"] == "APPROVED"
            final = (await demo.step(session_id, "recover")).json()["session"]
            assert final["state"] == "RECOVERED" and len(sent) == 1
            proof = money(final, "money_after_recovery")
            assert (proof["transfer_count"], proof["ledger_record_count"]) == (1, 1)

    asyncio.run(scenario())


def test_money_moving_before_approval_is_reported(tmp_path, monkeypatch):
    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            session_id, _ = await demo.run(scenario_id="account-service-unavailable")
            await demo.step(session_id, "apply-fix")

            async def late_transfer(_key):
                return {"transfers": 1, "ledger_records": 0}

            monkeypatch.setattr(demo.database, "payment_records", late_transfer)
            checked = (await demo.step(session_id, "health-check")).json()
            assert money(checked, "money_after_fix")["money_moved_after_fix"] is True
            assert checked["events"][-1]["action"] == "money_moved_before_approval"

    asyncio.run(scenario())


def test_check_under_another_run_id_would_pass_by_mistake(tmp_path, monkeypatch):
    """Shows why the health check must use the demo session's own run ID."""

    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            session_id, _ = await demo.run(scenario_id="ledger-service-unavailable")
            assert (await demo.test_payment("demo-someoneelse"))["passed"] is True
            assert (await demo.test_payment(session_id))["passed"] is False

    asyncio.run(scenario())


def test_failed_health_check_keeps_recovery_blocked(tmp_path, monkeypatch):
    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            monkeypatch.setattr("app.demo_health_check.RETRY_SECONDS", 0.5)
            session_id, result = await demo.run(scenario_id="ledger-service-unavailable")
            control_file = demo.control_path.read_text(encoding="utf-8")
            await demo.step(session_id, "apply-fix")
            demo.control_path.write_text(control_file, encoding="utf-8")  # the fix did not hold
            failed = (await demo.step(session_id, "health-check")).json()["health_check"]
            assert failed["status"] == "FAILED"
            assert failed["paused_payments"]
            assert (await demo.step(session_id, "approve", json=NOTE)).status_code == 409
            demo.control_path.unlink()
            passed = (await demo.step(session_id, "health-check")).json()["health_check"]
            assert passed["status"] == "PASSED"
            assert passed["paused_payments"] == []

    asyncio.run(scenario())


def test_ended_timer_is_never_a_fix(tmp_path, monkeypatch):
    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            session_id, result = await demo.run(scenario_id="ledger-service-unavailable")
            session = demo.store.load(session_id)
            session["activation"]["expires_at"] = (
                datetime.now(UTC) - timedelta(seconds=1)
            ).isoformat()
            demo.store.save(session)
            shown = (await demo.call("GET", f"/api/v1/demo/sessions/{session_id}")).json()
            assert shown["state"] == "TIMER_ENDED"
            assert shown["fix"]["status"] == "NOT_APPLIED"
            for action in ("apply-fix", "health-check", "recover", "analyze"):
                blocked = await demo.step(session_id, action)
                assert blocked.status_code == 409
                assert "Start new demo" in blocked.json()["detail"]
            assert (await demo.step(session_id, "approve", json=NOTE)).status_code == 409
            resume = f"/api/v1/transfers/{result['session']['transfer_id']}/resume"
            assert (await demo.call("POST", resume, json=NOTE)).status_code == 409
            restarted = await demo.call("POST", f"/api/v1/demo/start-new?session_id={session_id}")
            assert restarted.json()["closed_sessions"] == [session_id]
            await demo.run(scenario_id="ledger-error-response")

    asyncio.run(scenario())


def test_fault_removed_by_something_else_is_not_a_fix(tmp_path, monkeypatch):
    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            session_id, _ = await demo.run(scenario_id="ledger-service-unavailable")
            demo.control_path.unlink()
            assert (await demo.step(session_id, "apply-fix")).status_code == 409
            assert demo.store.load(session_id)["state"] == "TIMER_ENDED"

    asyncio.run(scenario())


def test_start_new_demo_clears_a_fault_left_behind(tmp_path, monkeypatch):
    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            first, _ = await demo.run(scenario_id="ledger-service-unavailable")
            ready = (await demo.call("GET", "/api/v1/demo/readiness")).json()
            assert ready["ready"] is False and ready["fault_active"] is True
            restarted = (await demo.call("POST", "/api/v1/demo/start-new")).json()
            assert restarted == {"ready": True, "fault_cleared": True, "closed_sessions": [first]}
            assert (await demo.call("GET", "/api/v1/demo/readiness")).json()["ready"] is True
            second, _ = await demo.run(scenario_id="ledger-error-response")
            assert second != first

    asyncio.run(scenario())


def test_start_new_demo_never_clears_a_research_experiment(tmp_path, monkeypatch):
    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            session = {
                "session_id": "research-run-1",
                "scenario": {
                    "fault_id": "SERVICE_UNAVAILABLE",
                    "target": "ledger",
                    "intensity": "high",
                },
            }
            demo.control.arm(session)
            assert (await demo.call("POST", "/api/v1/demo/start-new")).status_code == 409
            assert demo.control.read()["run_id"] == "research-run-1"

    asyncio.run(scenario())


@pytest.mark.parametrize("scenario_id", ["ledger-response-timeout", "ledger-no-free-connections"])
def test_missing_bridge_is_reported_and_gives_unknown(tmp_path, monkeypatch, scenario_id):
    async def scenario():
        async with demo_system(tmp_path, monkeypatch) as demo:
            for bridge in demo.bridges:
                bridge.running = False
            ready = (await demo.call("GET", "/api/v1/demo/readiness")).json()
            assert ready["ready"] is False
            assert "NOT running" in ready["problems"][0]
            session_id, result = await demo.run(scenario_id=scenario_id)
            assert result["session"]["telemetry_bridge"]["status"] == "NOT_RUNNING"
            if scenario_id == "ledger-response-timeout":
                assert result["diagnosis"]["cause"] == "UNKNOWN"
            else:
                assert result["diagnosis"]["confidence"] != "HIGH"
            assert result["diagnosis"]["missing_evidence"]

    asyncio.run(scenario())
