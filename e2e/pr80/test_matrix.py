"""Verify that a passing result belongs to the configured run and peers."""

from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from inputs import SOURCES
from matrix import acceptance, first_phase


class AcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.test_commit = "test-branch-commit"
        self.case = asdict(next(iter(first_phase())))
        self.packages = {"pr": {"source": SOURCES["pr"], "sha256": "verified-digest"}}
        self.row = {**self.case, "status": "passed", "test_commit": self.test_commit, "packages": self.packages}

    def result(self, **changes):
        with TemporaryDirectory() as directory:
            shard = Path(directory) / "x11-cold-100-100"
            shard.mkdir()
            (shard / "results.json").write_text(json.dumps([{**self.row, **changes}]))
            report, _ = acceptance(Path(directory), test_commit=self.test_commit, packages=self.packages)
        return next(row for row in report if row["id"] == self.case["id"])

    def test_matching_result_passes(self):
        self.assertEqual(self.result()["status"], "passed")

    def test_passing_result_with_wrong_metadata_is_rejected(self):
        for changes, reason in (
            ({"test_commit": "stale-commit"}, "different test commit"),
            ({"controller_dpi": 200}, "controller_dpi"),
            ({"packages": {}}, "package manifests"),
            ({"packages": {"pr": {"source": "stale-source", "sha256": "verified-digest"}}}, "package manifests"),
            ({"packages": {"pr": {"source": SOURCES["pr"], "sha256": "wrong-digest"}}}, "package manifests"),
        ):
            with self.subTest(changes=changes):
                result = self.result(**changes)
                self.assertEqual(result["status"], "failed")
                self.assertIn(reason, result["reason"])


if __name__ == "__main__":
    unittest.main()
