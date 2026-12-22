"""Offline checks for the isolated nine-family acceptance matrix."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from scripts import faultweave_v2_isolated_family_matrix as matrix


class FamilyMatrixTests(unittest.TestCase):
    def test_exact_nine_family_contract_and_isolated_database_scope(self):
        self.assertEqual(len(matrix.SPECS), 9)
        self.assertEqual(set(matrix.BY_FAMILY), {
            "AUTHENTICATION_FAILURE_BURST", "CONNECTION_POOL_EXHAUSTION",
            "DATABASE_HIGH_LATENCY", "DATABASE_LOCK_CONTENTION", "DATABASE_UNAVAILABLE",
            "DOWNSTREAM_ERROR_BURST", "DOWNSTREAM_TIMEOUT", "HIGH_LOAD",
            "SERVICE_UNAVAILABLE",
        })
        db = matrix.BY_FAMILY["DATABASE_UNAVAILABLE"]
        self.assertTrue(db.isolated_postgres_stop)
        self.assertEqual(db.target, "postgresql")
        self.assertFalse(any(s.isolated_postgres_stop for s in matrix.SPECS if s is not db))

    def test_family_specific_observable_effect_gates(self):
        auth = matrix.BY_FAMILY["AUTHENTICATION_FAILURE_BURST"]
        auth_rows = [{"status_code": 401, "latency_ms": 10} for _ in range(auth.count)]
        self.assertTrue(matrix.observed_effect(auth, auth_rows, [])["observed"])
        latency = matrix.BY_FAMILY["DATABASE_HIGH_LATENCY"]
        latency_rows = [{"status_code": 200, "latency_ms": 800} for _ in range(latency.count)]
        self.assertTrue(matrix.observed_effect(latency, latency_rows, [])["observed"])
        unavailable = matrix.BY_FAMILY["SERVICE_UNAVAILABLE"]
        failed = [{"status_code": 503 if i < 10 else 200, "latency_ms": 10}
                  for i in range(unavailable.count)]
        self.assertTrue(matrix.observed_effect(unavailable, failed, [])["observed"])
        healthy = [{"status_code": 200, "latency_ms": 10} for _ in range(unavailable.count)]
        self.assertFalse(matrix.observed_effect(unavailable, healthy, [])["observed"])

    def test_matrix_keeps_mismatches_in_final_status(self):
        rows = [{"status": "PASS"} for _ in matrix.SPECS]
        self.assertEqual(matrix.matrix_status(rows), "PASS")
        rows[4] = {"status": "MISMATCH"}
        self.assertEqual(matrix.matrix_status(rows), "COMPLETED_WITH_MISMATCHES")
        self.assertEqual(matrix.matrix_status(rows[:-1]), "INCOMPLETE")

    def test_mutating_matrix_requires_explicit_acknowledgement(self):
        with patch.object(matrix, "run_all", side_effect=AssertionError("must not run")):
            with self.assertRaisesRegex(RuntimeError, "explicit nine-family"):
                matrix.main(["--run-all"])


if __name__ == "__main__":
    unittest.main()
