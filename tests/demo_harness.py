"""Run the demo against real service code and real fault injection, in process.

SQLite replaces PostgreSQL, so the database lock is emulated with the same
lease rule as production. Every other fault uses the production code path.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
from app import demo_api, demo_evidence, demo_health_check, demo_orchestration
from app.demo_orchestration import DemoFaultControl, DemoSessionStore
from app.intelligence_live import LiveTelemetryBuffer, get_live_telemetry_buffer
from app.main import app as gateway_app
from fastapi import FastAPI
from faultweave_common import fault_injection
from faultweave_common.logging import StructuredJsonFormatter, StructuredLogEvent
from faultweave_common.middleware import CorrelationMiddleware
from faultweave_common.security import create_access_token
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from services.account.app import main as account
from services.ledger.app import models as ledger_models
from services.ledger.app import transfer_api as ledger_api
from tests.test_transfer_integration import system

LEDGER_TIMEOUT_SECONDS = 2.5
SERVICES = ("gateway", "authentication", "auth", "transaction", "payment", "account", "ledger")
FAULT_SCENARIOS = demo_orchestration.MYSTERY_SCENARIO_IDS
TRUE_CAUSE = {
    "payment-service-unavailable": ("SERVICE_DOWN", "payment"),
    "ledger-service-unavailable": ("SERVICE_DOWN", "ledger"),
    "account-response-timeout": ("NO_REPLY", "account"),
    "ledger-response-timeout": ("NO_REPLY", "ledger"),
    "account-error-response": ("INTERNAL_ERROR", "account"),
    "ledger-error-response": ("INTERNAL_ERROR", "ledger"),
    "ledger-slow-database": ("SLOW_DATABASE", "ledger"),
    "ledger-database-lock": ("DATABASE_LOCK", "ledger"),
    "ledger-no-free-connections": ("NO_FREE_CONNECTIONS", "ledger"),
}


class _Bridge(logging.Handler):
    """Stands in for the telemetry bridge: service log line -> gateway buffer."""

    def __init__(self, service: str, buffer: LiveTelemetryBuffer) -> None:
        super().__init__()
        self.setFormatter(StructuredJsonFormatter(service=service, environment="test"))
        self.buffer = buffer
        self.running = True
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        line = self.format(record)
        self.lines.append(line)
        if self.running:
            self.buffer.ingest([StructuredLogEvent.model_validate(json.loads(line))])


class _TimeoutNetwork(httpx.AsyncBaseTransport):
    """Give up on Ledger like the real client, but let Ledger keep working."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner
        self.late: list[asyncio.Task] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != "ledger-service":
            return await self.inner.handle_async_request(request)
        task = asyncio.create_task(self.inner.handle_async_request(request))
        done, _ = await asyncio.wait({task}, timeout=LEDGER_TIMEOUT_SECONDS)
        if not done:
            self.late.append(task)
            raise httpx.ReadTimeout("no reply", request=request)
        return task.result()


class _Database:
    def __init__(self, factories: dict[str, Any], ledger_engine: Any) -> None:
        self.factories, self.ledger_engine = factories, ledger_engine
        self.waiting = 0

    async def service_activity(self, service: str) -> dict[str, int]:
        ledger = service == "ledger"
        return {
            "open_connections": self.ledger_engine.pool.checkedout() if ledger else 1,
            "in_progress": self.waiting if ledger else 0,
            "waiting_for_lock": self.waiting if ledger else 0,
        }

    async def payment_records(self, idempotency_key: str) -> dict[str, int]:
        async with self.factories["account"]() as session:
            ids = (
                await session.scalars(
                    select(account.Transfer.id).where(
                        account.Transfer.idempotency_key == idempotency_key
                    )
                )
            ).all()
        async with self.factories["ledger"]() as session:
            saved = await session.scalar(
                select(func.count())
                .select_from(ledger_models.TransferPosting)
                .where(ledger_models.TransferPosting.id.in_(ids))
            )
        return {"transfers": len(ids), "ledger_records": int(saved or 0)}


class Demo:
    def __init__(self, **values: Any) -> None:
        self.__dict__.update(values)
        self.responses: list[str] = []

    async def call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        response = await self.client.request(method, path, **kwargs)
        self.responses.append(response.text)
        return response

    async def step(self, session_id: str, action: str, **kwargs: Any) -> httpx.Response:
        return await self.call("POST", f"/api/v1/demo/sessions/{session_id}/{action}", **kwargs)

    async def start(self, **payload: Any) -> str:
        body = {"source_account_number": "FW-SOURCE", "amount_minor": 1000, **payload}
        created = await self.call("POST", "/api/v1/demo/sessions", json=body)
        assert created.status_code == 201, created.text
        session_id = created.json()["session_id"]
        armed = await self.step(session_id, "arm")
        assert armed.status_code == 200, armed.text
        return session_id

    async def run(self, **payload: Any) -> tuple[str, dict[str, Any]]:
        session_id = await self.start(**payload)
        executed = await self.step(session_id, "execute")
        assert executed.status_code == 200, executed.text
        return session_id, executed.json()

    async def test_payment(self, run_id: str) -> dict[str, Any]:
        """Send the health check's own test payment, whatever the session's state is."""
        token = await demo_api._demo_customer_authorization()
        return await demo_health_check.send_test_payment(demo_api._service, token, run_id)

    @property
    def log_text(self) -> str:
        return "\n".join(line for bridge in self.bridges for line in bridge.lines)

    @property
    def gateway_log_text(self) -> str:
        return "\n".join(self.bridges[0].lines)


def nonce_for(scenario_id: str) -> str:
    for number in range(100_000):
        nonce = hashlib.sha256(f"mystery-test-{number}".encode()).hexdigest()
        version = demo_orchestration.MYSTERY_VERSION
        if demo_orchestration._blind_scenario_id_for_version(nonce, version) == scenario_id:
            return nonce
    raise AssertionError(scenario_id)


@asynccontextmanager
async def demo_system(tmp_path, monkeypatch):
    control_path = tmp_path / "control" / "active_fault.json"
    monkeypatch.setattr(fault_injection, "CONTROL_PATH", control_path)

    async def short_sleep(seconds: float) -> None:
        await asyncio.sleep(seconds / 20 if seconds >= 5 else seconds)

    class _Asyncio(SimpleNamespace):
        def __getattr__(self, name: str) -> Any:
            return getattr(asyncio, name)

    monkeypatch.setattr(fault_injection, "asyncio", _Asyncio(sleep=short_sleep))
    monkeypatch.setattr(fault_injection, "_POOL_LOCK", asyncio.Lock())
    monkeypatch.setattr(fault_injection, "_HELD_CONNECTIONS", {})
    monkeypatch.setattr(demo_evidence, "LOG_WAIT_SECONDS", 0.5)
    monkeypatch.setattr(demo_evidence, "LOG_SETTLE_SECONDS", 0.05)
    monkeypatch.setattr(demo_api, "BRIDGE_WAIT_SECONDS", 0.5)
    monkeypatch.setattr(demo_health_check, "RETRY_PAUSE_SECONDS", 0.3)
    monkeypatch.setenv("DEMO_USERNAME", "transfer-test")
    monkeypatch.setenv("DEMO_PASSWORD", "test-pass")

    async with system(tmp_path, monkeypatch) as (client, network, factories, _subject):
        ledger_engine = create_async_engine(
            factories["ledger"].kw["bind"].url,
            pool_size=5,
            max_overflow=10,
            pool_timeout=0.3,
            execution_options={"schema_translate_map": {"ledger": None}},
        )
        ledger_factory = async_sessionmaker(ledger_engine, expire_on_commit=False)
        database = _Database(factories, ledger_engine)

        async def ledger_session():
            # Same order as services/ledger/app/main.py.
            await fault_injection.apply_connection_pool_exhaustion(ledger_engine, "ledger")
            await fault_injection.apply_database_latency("ledger")
            async with ledger_factory() as session:
                fault = fault_injection.active_fault()
                if fault and fault["fault_id"] == "DATABASE_LOCK_CONTENTION":
                    database.waiting += 1
                    try:
                        await fault_injection._wait_for_fault_lease_end(fault)
                    finally:
                        database.waiting -= 1
                yield session

        ledger_app = FastAPI()
        ledger_app.add_middleware(CorrelationMiddleware, service="ledger")
        ledger_app.include_router(ledger_api.build_router(ledger_factory, ledger_session))
        network.apps["ledger-service"] = ledger_app
        timeouts = _TimeoutNetwork(network)
        monkeypatch.setattr("faultweave_common.transfer_http.transport", timeouts)

        store = DemoSessionStore(tmp_path / "demo")
        control = DemoFaultControl(control_path)
        buffer = LiveTelemetryBuffer()
        bridges = [_Bridge(name, buffer) for name in SERVICES]
        for name, bridge in zip(SERVICES, bridges, strict=True):
            logging.getLogger(f"faultweave.{name}").addHandler(bridge)
        overrides = {
            demo_api.get_demo_store: lambda: store,
            demo_api.get_demo_fault_control: lambda: control,
            demo_api.get_demo_database: lambda: database,
            get_live_telemetry_buffer: lambda: buffer,
        }
        gateway_app.dependency_overrides.update(overrides)
        client.headers["Authorization"] = (
            f"Bearer {create_access_token('test-engineer', role='engineer')}"
        )
        try:
            yield Demo(
                client=client,
                store=store,
                control=control,
                control_path=control_path,
                buffer=buffer,
                bridges=bridges,
                database=database,
                factories=factories,
            )
        finally:
            control_path.unlink(missing_ok=True)
            if timeouts.late:
                await asyncio.wait(timeouts.late, timeout=5)
            await asyncio.sleep(0.3)  # let held connections go back to the pool
            for name, bridge in zip(SERVICES, bridges, strict=True):
                logging.getLogger(f"faultweave.{name}").removeHandler(bridge)
            for dependency in overrides:
                gateway_app.dependency_overrides.pop(dependency, None)
            await ledger_engine.dispose()
