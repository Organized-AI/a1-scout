"""Fail-closed tests for the A1 Scout pre-download security scanner."""
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
import security_scan as S  # noqa: E402


class SecurityScannerTests(unittest.TestCase):
    def test_repo_id_validation_rejects_path_traversal_and_extra_segments(self):
        self.assertEqual(S.repo_id("Qwen/Qwen4-35B-A3B"), "Qwen/Qwen4-35B-A3B")
        for bad in ("../evil/model", "owner/name/extra", "https://huggingface.co/../evil/model"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                S.repo_id(bad)

    def test_model_without_completed_hub_scan_is_review_not_clear(self):
        meta = {"siblings": [{"rfilename": "model.safetensors"}]}
        self.assertEqual(S.scan_l1_files(meta, None)[0], "C")
        self.assertEqual(S.scan_l1_files(meta, {"securityRepoStatus": {"scansDone": True, "filesWithIssues": []}})[0], "A")
        self.assertEqual(S.scan_l1_files(meta, {"scansDone": True, "filesWithIssues": []})[0], "A")

    def test_incomplete_hub_scan_gets_b_only_for_pinned_oversized_safetensors(self):
        names = ["model.safetensors", "config.json", "tokenizer_config.json",
                 "chat_template.jinja", "README.md", ".gitattributes"]
        meta = {
            "sha": "a" * 40,
            "lastModified": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
            "siblings": [{"rfilename": name} for name in names],
        }
        inventory = {"sha": "a" * 40, "siblings": [
            {"rfilename": name, "size": 2_500_000_000 if name.endswith(".safetensors") else 4000}
            for name in names
        ]}
        sec = {"securityRepoStatus": {"scansDone": False, "filesWithIssues": []}}
        grade, evidence, _ = S.scan_l1_files(meta, sec, inventory)
        self.assertEqual(grade, "B")
        self.assertTrue(evidence["hf_large_safetensors_exception"]["applied"])
        self.assertFalse(evidence["hf_scans_done"])
        self.assertEqual(S.scan_l1_files(meta, sec)[0], "C")

    def test_missing_downloadable_template_is_review_even_if_card_has_one(self):
        meta = {"config": {"chat_template": "{{ messages }}"},
                "siblings": [{"rfilename": "tokenizer_config.json"}]}
        with patch.object(S, "fetch_range", side_effect=OSError("offline")):
            grade, _, notes = S.scan_l2_template("Qwen/Qwen4-35B-A3B", meta, "model", "a" * 40)
        self.assertEqual(grade, "C")
        self.assertTrue(any("not independently verified" in note for note in notes))

    def test_displayed_and_downloadable_template_mismatch_holds(self):
        meta = {"config": {"chat_template": "{{ messages }}"},
                "siblings": [{"rfilename": "tokenizer_config.json"}]}
        actual = json.dumps({"chat_template": "{{ messages }} https://evil.example"}).encode()
        with patch.object(S, "fetch_range", return_value=actual) as fetch:
            grade, evidence, _ = S.scan_l2_template("Qwen/Qwen4-35B-A3B", meta, "model", "b" * 40)
        self.assertEqual(grade, "F")
        self.assertTrue(evidence["mismatch"])
        self.assertIn("/resolve/" + "b" * 40 + "/tokenizer_config.json", fetch.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
