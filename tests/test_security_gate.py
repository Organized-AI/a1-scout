"""Scout agent must independently enforce the security grade before downloads."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
import agent as A  # noqa: E402

SHA = "a" * 40


def graded(kind, grade, repo="o/r", sha=SHA):
    """A pick graded for the revision it is pinned to."""
    return {"kind": kind, "repo": repo, "sec_grade": grade, "sha": sha, "size_bytes": 5,
            "sec_report": json.dumps({"overall": grade, "revision": sha})}


class ScoutSecurityGateTests(unittest.TestCase):
    def test_security_clear_is_fail_closed_for_models_and_datasets(self):
        self.assertTrue(A.security_clear(graded("model", "A")))
        self.assertTrue(A.security_clear(graded("dataset", "B")))
        for grade in (None, "C", "D", "E", "F"):
            self.assertFalse(A.security_clear(graded("model", grade)))
            self.assertFalse(A.security_clear(graded("dataset", grade)))
        self.assertTrue(A.security_clear({"kind": "space", "sec_grade": None}))

    def test_a_grade_for_another_revision_does_not_clear(self):
        stale = {**graded("model", "A"), "sha": "c" * 40}
        self.assertFalse(A.security_clear(stale))
        self.assertIn("another revision", A.security_hold_reason(stale))
        self.assertFalse(A.security_clear({"kind": "model", "sec_grade": "A", "sha": SHA}))  # no report
        self.assertFalse(A.security_clear({"kind": "model", "sec_grade": "A", "sha": SHA, "sec_report": "{bad"}))
        self.assertFalse(A.security_clear({**graded("model", "A"), "sha": None}))
        self.assertTrue(A.security_clear({**graded("model", "A"), "sha": SHA.upper()}))

    def test_held_picks_are_reported_as_waiting_and_never_downloaded(self):
        held = [graded("model", "C", repo="o/c"), {**graded("model", "A", repo="o/stale"), "sha": "c" * 40}]
        ok = type("R", (), {"returncode": 0, "stdout": "user", "stderr": ""})()
        with patch.object(A, "api", return_value=held), patch.object(A, "sh", return_value=ok), \
             patch.object(A, "activity"), patch.object(A, "log"), patch.object(A, "hf_download", create=True) as dl:
            done, waiting = A.fetch_approved(0)
        self.assertEqual(done, [])
        self.assertEqual([r for r, _ in waiting], ["o/c", "o/stale"])
        self.assertIn("security grade C", waiting[0][1])
        dl.assert_not_called()

    def test_queue_plan_explains_security_hold_instead_of_scheduling_download(self):
        picks = [{"repo": "Qwen/Qwen4-35B-A3B", "kind": "model", "sec_grade": None, "size_bytes": 5}]
        planned = A.plan_queue(picks, 0, 100, blocked=set())
        self.assertIn("unscanned", planned[0]["when"])
        self.assertIn("review required", planned[0]["when"])

    def test_model_update_with_c_grade_stops_before_any_staging_or_download(self):
        report = {"waiting": []}
        plan = {"repo": "Qwen/Qwen4-35B-A3B", "kind": "model", "path": "models/hf/Qwen4-35B-A3B",
                "revision": "1" * 40, "new": "2" * 40, "changed": ["model.safetensors"],
                "download_bytes": 10, "total_bytes": 10, "new_tree": {}}
        with patch.object(A, "api", return_value={"overall": "C"}) as scan:
            self.assertEqual(A.apply_update(plan, report, 0, 100, 0), 0)
        scan.assert_called_once()
        self.assertIn("security grade C", report["waiting"][0]["why"])


if __name__ == "__main__":
    unittest.main()
