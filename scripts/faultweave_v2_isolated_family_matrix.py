"""Bounded live acceptance matrix for all nine frozen V2 fault families.

Every run targets the isolated 28110 stack, streams independently observed
telemetry to its in-memory research gateway, requests inference from the frozen
research shadow API and writes create-only evidence. The original gateway,
original PostgreSQL, model and verified dataset are never changed.

Runs are deliberately separated by the gateway's retention interval. A model
mismatch is preserved and the matrix continues; a safety, cleanup, provenance or
stack-recovery failure stops the batch.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import socket
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

from scripts import faultweave_v2_live_observer as observer
from scripts import faultweave_v2_live_observer_pilot as pilot

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / ".runtime" / "v2-isolated-fault-acceptance"
BATCH_OUT = ROOT / ".runtime" / "v2-isolated-family-matrix"
RECOVERY_COUNT = 8


@dataclass(frozen=True)
class FamilySpec:
    family: str
    target: str
    intensity: str
    rate: float
    count: int
    scenario: str = "valid"
    lease_seconds: int = 145
    max_concurrency: int = 32
    isolated_postgres_stop: bool = False


SPECS = (
    FamilySpec("AUTHENTICATION_FAILURE_BURST", "authentication", "mild", 5.0, 375, "invalid_login", max_concurrency=64),
    FamilySpec("CONNECTION_POOL_EXHAUSTION", "payment", "high", 1.5, 113),
    FamilySpec("DATABASE_HIGH_LATENCY", "payment", "medium", 1.5, 113),
    FamilySpec("DATABASE_LOCK_CONTENTION", "payment", "medium", 1.5, 113),
    FamilySpec("DATABASE_UNAVAILABLE", "postgresql", "mild", 1.5, 113, isolated_postgres_stop=True),
    FamilySpec("DOWNSTREAM_ERROR_BURST", "payment", "medium", 1.5, 113),
    FamilySpec("DOWNSTREAM_TIMEOUT", "payment->ledger", "medium", 1.5, 113),
    FamilySpec("HIGH_LOAD", "gateway", "mild", 12.0, 900, max_concurrency=128),
    FamilySpec("SERVICE_UNAVAILABLE", "payment", "medium", 1.5, 113),
)
BY_FAMILY = {item.family: item for item in SPECS}


def fail(message: str) -> None:
    raise RuntimeError("STOP: " + message)


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.floor((len(ordered) - 1) * fraction))]


def observed_effect(spec: FamilySpec, rows: list[dict], events: list[dict]) -> dict:
    statuses = [row.get("status_code") for row in rows]
    failures = sum(code is None or (type(code) is int and code >= 500) for code in statuses)
    rejections = sum(code == 401 for code in statuses)
    client_p95 = percentile([float(row.get("latency_ms") or 0) for row in rows], .95)
    gateway_p95 = percentile([float(event["latency_ms"]) for event in events
                              if event.get("service") == "gateway"
                              and event.get("event_type") == "http_request_completed"
                              and type(event.get("latency_ms")) in (int, float)], .95)
    service_p95 = percentile([float(event["latency_ms"]) for event in events
                              if type(event.get("latency_ms")) in (int, float)], .95)
    if spec.family == "AUTHENTICATION_FAILURE_BURST":
        effect = rejections >= math.ceil(spec.count * .9)
        rule = ">=90% client 401 responses at the admitted 5 RPS burst"
    elif spec.family == "DATABASE_HIGH_LATENCY":
        effect = service_p95 >= 500 or client_p95 >= 500
        rule = "correlated service or client p95 latency >=500ms"
    elif spec.family == "HIGH_LOAD":
        effect = failures >= 10 or gateway_p95 >= 700
        rule = ">=10 failures or correlated gateway p95 >=700ms at 12 RPS"
    elif spec.family in {"CONNECTION_POOL_EXHAUSTION", "DATABASE_LOCK_CONTENTION"}:
        effect = failures >= 10 or client_p95 >= 1000 or service_p95 >= 1000
        rule = ">=10 failures or p95 latency >=1000ms"
    elif spec.family == "DOWNSTREAM_TIMEOUT":
        effect = failures >= 10 or client_p95 >= 5000
        rule = ">=10 failures or client p95 latency >=5000ms"
    else:
        effect = failures >= 10
        rule = ">=10 failed client requests"
    return {"observed": effect, "rule": rule, "failed_client_requests": failures,
            "authentication_rejections": rejections,
            "client_p95_ms": round(client_p95, 3),
            "gateway_p95_ms": round(gateway_p95, 3),
            "service_p95_ms": round(service_p95, 3)}


def eligible_receipts(receipts: list[dict], *, activated: datetime, cleared: datetime) -> list[dict]:
    valid = []
    for item in receipts:
        start = datetime.fromisoformat(item["window_started_at"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(item["window_ended_at"].replace("Z", "+00:00"))
        if start.tzinfo is None or end.tzinfo is None or end - start != timedelta(seconds=60):
            fail("prediction receipt lacks an exact timezone-aware 60-second window")
        if start >= activated - timedelta(seconds=2) and end <= cleared and item["request_count"] >= 70 and item["event_count"] >= 70:
            valid.append(item)
    return valid


def preflight(spec: FamilySpec, *, wait_stale: bool) -> tuple[str, ...]:
    from experiments.faults.catalog import validate_known_fault
    from scripts import faultweave_v2_isolated_db as isolated
    from scripts.faultweave_v2_isolated_rolling_feeder import no_recent_data
    from scripts.faultweave_v2_isolated_unknown_capture import validate_primary_stack
    from scripts import faultweave_v2_candidate04_shadow_watch as watcher

    validate_known_fault(spec.family, spec.target, spec.intensity)
    if (observer.OUT / "active.lock").exists() or (observer.OUT / "active.lock").is_symlink():
        fail("old observer is active or its lock requires review")
    with socket.socket() as probe:
        try:
            probe.bind((observer.HOST, observer.PORT))
        except OSError:
            fail("observer port 28120 is occupied")
    isolated.inspect_healthy()
    validate_primary_stack()
    for path in (isolated.FIXTURE / "fault-control/active_fault.json", ROOT / "data/fault-control/active_fault.json"):
        if path.exists() or path.is_symlink():
            fail("an isolated or original fault lease is active")
    names = watcher.check_contract()
    attempts = 25 if wait_stale else 1
    for index in range(attempts):
        try:
            state = no_recent_data()
            break
        except (RuntimeError, ValueError) as error:
            if not wait_stale or "existing telemetry watermark is only" not in str(error) or index == attempts - 1:
                raise
            print("WAIT: earlier isolated telemetry is aging out; no reset or mixed window", flush=True)
            time.sleep(10)
    print("PASS:", spec.family, "preflight; stacks healthy, leases idle, buffer", state, flush=True)
    return names


def _receipt_rows(before: set[str], started: datetime) -> list[dict]:
    from scripts import faultweave_v2_candidate04_shadow_watch as watcher
    rows = []
    for path in watcher.OUT.glob("*.prediction.json"):
        if path.name in before:
            continue
        raw = path.read_bytes()
        data = json.loads(raw)
        if (watcher.parse_utc(data.get("created_at")) < started
                or data.get("model_sha256") != watcher.MODEL_SHA256
                or data.get("status") != "RESEARCH_ONLY_SHADOW_MONITOR"
                or data.get("training_eligible") is not False
                or data.get("window_seconds") != 60):
            fail("new frozen-model receipt failed provenance validation")
        rows.append({key: data[key] for key in ("window_started_at", "window_ended_at", "request_count", "event_count", "prediction")}
                    | {"receipt_sha256": hashlib.sha256(raw).hexdigest()})
    return rows


async def run_family(spec: FamilySpec) -> dict:
    from experiments.faults.lifecycle import FaultStateStore
    from experiments.runner import PlannedRequest, execute_plan
    from scripts import faultweave_v2_isolated_db as isolated
    from scripts.faultweave_v2_final_two_capture import raw_events_for
    from scripts.faultweave_v2_isolated_telemetry_bridge import write_new
    from scripts.faultweave_v2_isolated_unknown_capture import validate_primary_stack
    from scripts import faultweave_v2_candidate04_shadow_watch as watcher
    from services.gateway.app.intelligence_live import eligible_runtime_event

    names = preflight(spec, wait_stale=True)
    run_id = "v2observer-" + uuid4().hex[:16]
    store = observer.ObservationStore(run_id)
    before = {p.name for p in watcher.OUT.glob("*.prediction.json")}
    server = ThreadingHTTPServer((observer.HOST, observer.PORT), observer.make_handler(store))
    lock = observer.OUT / "active.lock"
    write_new(lock, {"run_id": run_id, "started_at": datetime.now(UTC).isoformat(),
                     "research_only": True, "training_eligible": False,
                     "matrix_family": spec.family})
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    stop_collecting = asyncio.Event()

    async def collect_loop() -> None:
        while not stop_collecting.is_set():
            await asyncio.sleep(5)
            print("OBSERVATION:", await asyncio.to_thread(observer.collect_once, store, names), flush=True)

    task = asyncio.create_task(collect_loop())
    fault = FaultStateStore(isolated.FIXTURE / "fault-control")
    activation = None
    postgres_stopped = False
    rows: list[dict] = []
    cleared = datetime.now(UTC)
    started = datetime.now(UTC)
    try:
        activation = fault.acquire(run_id=run_id, fault_id=spec.family, target=spec.target,
                                   intensity=spec.intensity, duration_seconds=spec.lease_seconds)
        activated = activation.activated_at
        if spec.isolated_postgres_stop:
            isolated.command("stop", "--timeout", "10", "postgres", timeout=45)
            postgres_stopped = True
        plan = [PlannedRequest(sequence=i + 1, offset_seconds=i / spec.rate,
                               scenario=spec.scenario, amount_minor=4000 + i % 100)
                for i in range(spec.count)]
        print("FAMILY RUN:", spec.family, run_id, f"{spec.count} requests @ {spec.rate:g} RPS", flush=True)
        try:
            rows = await asyncio.wait_for(execute_plan(plan, f"http://{observer.HOST}:{observer.PORT}",
                                                       run_id, 4404, spec.max_concurrency), timeout=125)
        finally:
            if postgres_stopped:
                isolated.command("up", "-d", "--no-deps", "--wait", "postgres", timeout=180)
                postgres_stopped = False
            fault.release(activation.activation_id)
            activation = None
            cleared = datetime.now(UTC)
        for _ in range(60):
            try:
                isolated.inspect_healthy(); break
            except RuntimeError:
                await asyncio.sleep(1)
        else:
            fail("isolated stack did not recover")
        recovery_id = "v2recovery-" + uuid4().hex[:16]
        recovery_plan = [PlannedRequest(sequence=10001 + i, offset_seconds=i / 1.5,
                                        scenario="valid", amount_minor=5000 + i)
                         for i in range(RECOVERY_COUNT)]
        recovery = await execute_plan(recovery_plan, "http://127.0.0.1:28110", recovery_id, 4405, 8)
        if len(recovery) != RECOVERY_COUNT or any(r.get("status_code") != 200 or r.get("expected_outcome") is not True or r.get("transport_error") for r in recovery):
            fail("isolated recovery transactions did not all complete")
        for _ in range(20):
            if task.done():
                await task
            await asyncio.sleep(3)
            observed, _, posted = store.snapshot()
            receipts = _receipt_rows(before, started)
            if len(observed) == spec.count and len(posted) == spec.count and receipts:
                break
        else:
            fail("complete client telemetry and a frozen-model receipt were not observed")
        isolated.inspect_healthy(); validate_primary_stack()
        if fault.active() is not None:
            fail("isolated fault lease did not clear")
        raw = raw_events_for(run_id, True)
        observed, _, _ = store.snapshot()
        related = [event for event in raw if event.get("run_id") == run_id
                   and event.get("request_id") in observed
                   and event.get("trace_id") == observed[event["request_id"]]["trace_id"]
                   and eligible_runtime_event(event)]
        if not related:
            fail("no independently correlated service evidence")
        effect = observed_effect(spec, rows, related)
        valid_receipts = eligible_receipts(_receipt_rows(before, started), activated=activated, cleared=cleared)
        if not valid_receipts:
            fail("no frozen receipt is wholly contained in the fault interval")
        predicted = any(item["prediction"] == spec.family for item in valid_receipts)
        failure_events = [event for event in related if event.get("outcome") == "failure"
                          or (type(event.get("status_code")) is int and event["status_code"] >= 400)]
        evidence = [{"timestamp": event.get("timestamp"), "service": event.get("service"),
                     "downstream_service": event.get("downstream_service"),
                     "event_type": event.get("event_type"),
                     "event_sha256": hashlib.sha256(json.dumps(event, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode()).hexdigest()}
                    for event in failure_events[:12]]
        status = "PASS" if effect["observed"] and predicted else "MISMATCH"
        result = {"run_id": run_id, "created_at": datetime.now(UTC).isoformat(),
                  "status": status, "expected_family": spec.family,
                  "fault_target": spec.target, "fault_intensity": spec.intensity,
                  "scheduled_rps": spec.rate, "total_client_requests": spec.count,
                  "observed_failed_client_requests": effect["failed_client_requests"],
                  "observed_effect": effect["observed"], "effect_evidence": effect,
                  "eligible_frozen_receipts": valid_receipts,
                  "family_predicted": predicted,
                  "correlated_service_event_count": len(related),
                  "failed_service_event_count": len(failure_events),
                  "service_failure_evidence_observed": bool(failure_events),
                  "first_failure_evidence": evidence,
                  "recovery_run_id": recovery_id,
                  "recovery_completed_requests": RECOVERY_COUNT,
                  "fault_cleared": True,
                  "isolated_postgresql_restored": True,
                  "frozen_model_sha256": watcher.MODEL_SHA256,
                  "training_eligible": False, "threshold_tuning_eligible": False,
                  "ground_truth_used_for_inference": False,
                  "original_gateway_written": False,
                  "original_postgresql_changed": False}
        OUT.mkdir(parents=True, exist_ok=True)
        report = OUT / (run_id + ".result.json")
        write_new(report, result)
        result["report_path"] = str(report)
        print("FAMILY ACCEPTANCE:", spec.family, status,
              "prediction", [r["prediction"] for r in valid_receipts], flush=True)
        return result
    finally:
        cleanup_error = None
        if postgres_stopped:
            try:
                isolated.command("up", "-d", "--no-deps", "--wait", "postgres", timeout=180)
            except Exception as error:
                cleanup_error = error
        if activation is not None:
            try:
                fault.release(activation.activation_id)
            except Exception as error:
                cleanup_error = cleanup_error or error
        stop_collecting.set(); task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
        server.shutdown(); server.server_close(); worker.join(timeout=5)
        try:
            await asyncio.to_thread(observer.collect_once, store, names)
            observed, _, posted = store.snapshot()
            if set(observed) <= posted:
                lock.unlink(missing_ok=True)
            else:
                print("STOP: observer lock preserved because observations remain unposted", flush=True)
        except Exception as error:
            print("STOP: final observer collection failed; lock preserved:", error, flush=True)
        if cleanup_error is not None:
            raise RuntimeError("isolated cleanup failed; inspect the isolated stack") from cleanup_error


def _write_new(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        fail("refusing to overwrite matrix evidence: " + str(path))
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def matrix_status(rows: list[dict]) -> str:
    if len(rows) != len(SPECS):
        return "INCOMPLETE"
    return "PASS" if all(row.get("status") == "PASS" for row in rows) else "COMPLETED_WITH_MISMATCHES"


async def run_all() -> dict:
    batch_id = "v2matrix-" + uuid4().hex[:16]
    started = datetime.now(UTC)
    intent = BATCH_OUT / (batch_id + ".intent.json")
    _write_new(intent, {"batch_id": batch_id, "created_at": started.isoformat(),
                        "families": [item.family for item in SPECS],
                        "research_only": True, "training_eligible": False,
                        "original_postgresql_changed": False})
    results = []
    for number, spec in enumerate(SPECS, start=1):
        print(f"\n=== FAMILY {number}/9: {spec.family} ===", flush=True)
        result = await run_family(spec)
        results.append(result)
    summary = {"batch_id": batch_id, "created_at": datetime.now(UTC).isoformat(),
               "status": matrix_status(results), "family_count": len(results),
               "pass_count": sum(row["status"] == "PASS" for row in results),
               "mismatch_count": sum(row["status"] == "MISMATCH" for row in results),
               "families": [{key: row.get(key) for key in
                   ("expected_family", "status", "run_id", "fault_target",
                    "observed_effect", "family_predicted", "report_path")}
                   for row in results],
               "frozen_model_sha256": results[0]["frozen_model_sha256"] if results else None,
               "training_performed": False, "dataset_writes": False,
               "original_gateway_written": False, "original_postgresql_changed": False}
    report = BATCH_OUT / (batch_id + ".result.json")
    _write_new(report, summary)
    print("\nMATRIX:", summary["status"], f'{summary["pass_count"]}/9 exact family passes', flush=True)
    print("CONSOLIDATED REPORT:", report, flush=True)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--run-all", action="store_true")
    parser.add_argument("--family", choices=tuple(BY_FAMILY), default="SERVICE_UNAVAILABLE")
    parser.add_argument("--acknowledge-nine-isolated-faults-and-bounded-traffic", action="store_true")
    args = parser.parse_args(argv)
    if args.preflight:
        preflight(BY_FAMILY[args.family], wait_stale=False)
        print("READ ONLY: no fault, traffic, inference, Docker stop or write performed")
        return 0
    if not args.acknowledge_nine_isolated_faults_and_bounded_traffic:
        fail("explicit nine-family isolated fault and traffic acknowledgement required")
    result = asyncio.run(run_all())
    return 0 if result["status"] == "PASS" else 3


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print("ISOLATED FAMILY MATRIX STOP:", error)
        raise SystemExit(2)
