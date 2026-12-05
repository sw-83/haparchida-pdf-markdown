# SPDX-License-Identifier: AGPL-3.0-only
"""The benchmark in examples/benchmark.py: every check must pass on the synthetic PDFs."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))

import benchmark  # noqa: E402


class BenchmarkTests(unittest.TestCase):
    def test_all_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            checks = benchmark.run_benchmark(Path(tmp))
        failed = [f"{c.category}: {c.measure} {c.found:g}/{c.expected:g}" for c in checks if not c.passed]
        self.assertEqual(failed, [])
        self.assertGreaterEqual(len(checks), 25)


if __name__ == "__main__":
    unittest.main()
