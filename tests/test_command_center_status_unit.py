"""Run with unittest, without starting services or loading any model artifact."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys
import types
import unittest

gateway = Path(__file__).resolve().parents[1] / "services" / "gateway" / "app"
package = types.ModuleType("stage1_gateway")
package.__path__ = [str(gateway)]
sys.modules[package.__name__] = package
live = types.ModuleType("stage1_gateway.intelligence_live")


class LiveWindowNotReady(Exception):
    pass


live.LiveWindowNotReady = LiveWindowNotReady
sys.modules[live.__name__] = live
spec = importlib.util.spec_from_file_location(
    "stage1_gateway.command_center_status", gateway / "command_center_status.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

NOW = datetime(2026, 10, 15, 12, tzinfo=UTC)
INCIDENT = {
    "incident_id": "inc-1", "state": "ACTIVE",
    "updated_at": NOW.isoformat(),
    "classification": {"label": "HIGH_LOAD"},
    "localization": {"probable_origin": "gateway", "method": "earlier_ranking"},
}


class Buffer:
    def __init__(self, age=None, ready=True):
        self.age = age
        self.ready = ready
        self.snapshot_calls = 0

    def observation_status(self):
        return {"last_event_at": (NOW - timedelta(seconds=self.age)).isoformat() if self.age is not None else None}

    def snapshot(self, seconds, *, require_client_requests):
        self.snapshot_calls += 1
        assert seconds == 60 and require_client_requests
        if not self.ready:
            raise LiveWindowNotReady("not complete")
        return {"event_count": 120, "request_count": 12, "coverage_seconds": 60.0,
                "request_observation_source": "client_observed"}


class Manager:
    def incidents(self):
        return [INCIDENT]

    def current_incident(self):
        return INCIDENT


class CommandCenterStatusTests(unittest.TestCase):
    def test_fresh_window_is_read_only_and_labels_earlier_model(self):
        buffer = Buffer(age=4)
        result = module.command_center_snapshot(buffer, Manager(), now=NOW)
        self.assertEqual(result["telemetry"]["status"], "READY")
        self.assertEqual(result["telemetry"]["request_count"], 12)
        self.assertEqual(result["incident_feed"]["source_model"], "earlier_gateway_frozen_model")
        self.assertEqual(result["candidate04"]["status"], "NOT_CONNECTED")
        self.assertEqual(buffer.snapshot_calls, 1)

    def test_stale_data_never_requests_an_inference_window(self):
        buffer = Buffer(age=45)
        result = module.command_center_snapshot(buffer, Manager(), now=NOW)
        self.assertEqual(result["telemetry"]["status"], "STALE")
        self.assertEqual(result["incident_feed"]["status"], "UNVERIFIED")
        self.assertEqual(buffer.snapshot_calls, 0)

    def test_no_or_incomplete_telemetry_is_unverified(self):
        self.assertEqual(module.command_center_snapshot(Buffer(), Manager(), now=NOW)["telemetry"]["status"], "UNOBSERVED")
        self.assertEqual(module.command_center_snapshot(Buffer(age=2, ready=False), Manager(), now=NOW)["telemetry"]["status"], "INSUFFICIENT")

        class NoRequests(Buffer):
            def snapshot(self, seconds, *, require_client_requests):
                return {"event_count": 120, "request_count": 0, "coverage_seconds": 60.0,
                        "request_observation_source": "client_observed"}

        self.assertEqual(module.command_center_snapshot(NoRequests(age=2), Manager(), now=NOW)["telemetry"]["status"], "INSUFFICIENT")

    def test_future_timestamp_is_rejected(self):
        result = module.command_center_snapshot(Buffer(age=-30), Manager(), now=NOW)
        self.assertEqual(result["telemetry"]["status"], "CLOCK_SKEW")

    def test_old_incident_is_not_presented_as_current_even_with_fresh_events(self):
        class OldManager(Manager):
            def current_incident(self):
                return {**INCIDENT, "updated_at": (NOW - timedelta(minutes=2)).isoformat()}

        result = module.command_center_snapshot(Buffer(age=2), OldManager(), now=NOW)
        self.assertEqual(result["telemetry"]["status"], "READY")
        self.assertEqual(result["incident_feed"]["status"], "UNVERIFIED")


if __name__ == "__main__":
    unittest.main()
