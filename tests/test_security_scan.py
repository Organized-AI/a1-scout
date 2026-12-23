"""Fail-closed tests for the A1 Scout pre-download security scanner."""
import contextlib
import io
import json
import struct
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

    def test_float64_metadata_does_not_misalign_the_template(self):
        self.assertEqual(S.parse_gguf_metadata(gguf("{{ messages }}"))["tokenizer.chat_template"], "{{ messages }}")

    def test_every_covered_gguf_is_inspected(self):
        files = {"a.gguf": gguf("{{ messages }}"), "z.gguf": gguf("{{ __import__ }}"), "mmproj.gguf": gguf(None), "bad.gguf": b"nope"}

        def scan(names, include=None):
            meta = {"gguf": {"chat_template": "{{ messages }}"}, "siblings": [{"rfilename": n} for n in names]}
            with patch.object(S, "fetch_range", side_effect=lambda url, n: files[url.rsplit("/", 1)[1]][:n]):
                return S.scan_l2_template("o/r", meta, "model", "a" * 40, include)[0]
        self.assertEqual(scan(["a.gguf", "z.gguf"]), "F")
        self.assertEqual(scan(["a.gguf", "z.gguf"], ["a.gguf"]), "A")
        self.assertEqual(scan(["a.gguf", "z.gguf"], ["z*"]), "F")
        self.assertEqual(scan(["a.gguf", "mmproj.gguf"]), "A")
        self.assertEqual(scan(["a.gguf", "bad.gguf"]), "C")
        self.assertEqual(scan(["z.gguf", "bad.gguf"]), "F")
        self.assertEqual(scan(["a.gguf"], ["missing"]), "C")
        self.assertEqual(scan(["a.gguf"], ["[a].gguf"]), "C")
        self.assertEqual(scan([f"q{i}.gguf" for i in range(25)]), "C")

    def run_main(self, *argv, meta_sha="a" * 40, sec_sha="a" * 40):
        names = [{"rfilename": "a.gguf"}]

        def fetch_json(url, timeout=30):
            if "securityStatus" in url:
                return {"sha": sec_sha, "securityRepoStatus": {"scansDone": True, "filesWithIssues": []}}
            if "blobs=true" in url:
                return {"sha": meta_sha, "siblings": [{"rfilename": "a.gguf", "size": 7, "lfs": {"sha256": "f" * 64}}]}
            return {"sha": meta_sha, "author": "bartowski", "siblings": names, "gguf": {"chat_template": "{{ messages }}"}}
        out = io.StringIO()
        with patch.object(S, "fetch_json", side_effect=fetch_json), \
             patch.object(S, "fetch_range", side_effect=lambda url, n: gguf("{{ messages }}")) as ranged, \
             patch.object(sys, "argv", ["security_scan.py", "bartowski/M-GGUF", *argv]), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
            S.main()
        return stop.exception.code, json.loads(out.getvalue() or "null"), ranged

    def test_report_names_the_commit_files_and_checksums_it_covers(self):
        code, rep, ranged = self.run_main("--include", "a.gguf")
        self.assertEqual((code, rep["overall"], rep["revision"], rep["scope"]), (0, "B", "a" * 40, {"include": ["a.gguf"]}))
        self.assertIn("/resolve/" + "a" * 40 + "/", ranged.call_args.args[0])   # never "main"
        self.assertEqual(rep["layers"]["L2_template"]["evidence"]["gguf_files"][0]["sha256"], "f" * 64)

    def test_metadata_or_scan_status_for_another_commit_never_clears(self):
        self.assertEqual(self.run_main("--revision", "b" * 40)[0], 3)
        self.assertEqual(self.run_main(sec_sha="b" * 40)[0], 1)


def gguf(template):
    """A GGUF header with a float64 value and a float64 array ahead of the template."""
    text = lambda t: struct.pack("<Q", len(t)) + t.encode()
    kv = [text("general.scale") + struct.pack("<Id", 12, 1.5),
          text("general.doubles") + struct.pack("<IIQdd", 9, 12, 2, 1.0, 2.0)]
    if template is not None:
        kv.append(text("tokenizer.chat_template") + struct.pack("<I", 8) + text(template))
    return b"GGUF" + struct.pack("<IQQ", 3, 0, len(kv)) + b"".join(kv)


if __name__ == "__main__":
    unittest.main()
