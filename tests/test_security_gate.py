"""Scout agent must independently enforce the security grade before downloads."""
import json
import sys
import tempfile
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
            "sec_report": json.dumps({"overall": grade, "revision": sha, "scope": {"include": None}})}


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
        with patch.object(A, "api", return_value={"overall": "C"}) as scan, patch.object(A, "hf_download") as dl:
            self.assertEqual(A.apply_update(plan, report, 0, 100, 0), 0)
        scan.assert_called_once()
        self.assertIn("security grade C", report["waiting"][0]["why"])
        dl.assert_not_called()

    def test_a_grade_for_other_files_does_not_clear(self):
        def pick(scope, include=None):
            rep = {"revision": SHA, **({} if scope is Ellipsis else {"scope": scope})}
            return {"kind": "model", "sec_grade": "A", "sha": SHA, "extra": {"include": include} if include else {},
                    "sec_report": json.dumps(rep)}
        self.assertFalse(A.security_clear(pick(...)))                 # graded before reports named their files
        self.assertFalse(A.security_clear(pick({})))
        self.assertFalse(A.security_clear(pick({"include": ["a.gguf"]})))
        self.assertFalse(A.security_clear(pick({"include": None}, ["a.gguf"])))
        self.assertFalse(A.security_clear(pick({"include": ["a.gguf"]}, ["b.gguf"])))
        self.assertFalse(A.security_clear(pick({"include": "a.gguf"}, ["a.gguf"])))
        self.assertTrue(A.security_clear(pick({"include": ["b", "a"]}, ["a", "b"])))

    def test_a_cleared_c_passes_only_for_the_commit_and_files_that_were_reviewed(self):
        def pick(grade="C", include=None, sha=SHA, **cleared):
            mark = {"grade": "C", "revision": SHA, "include": include, "at": "t", **cleared}
            return {"kind": "model", "repo": "o/r", "sec_grade": grade, "sha": sha, "extra": {"include": include} if include else {},
                    "sec_report": json.dumps({"overall": grade, "revision": sha, "scope": {"include": include}, "cleared": mark})}
        self.assertTrue(A.security_clear(pick()))
        self.assertTrue(A.security_clear(pick(include=["a.gguf"])))
        self.assertFalse(A.security_clear(graded("model", "C")))
        for grade in ("D", "E", "F", None):
            self.assertFalse(A.security_clear(pick(grade)))
        self.assertFalse(A.security_clear(pick(sha="c" * 40)))
        self.assertFalse(A.security_clear(pick(revision="c" * 40)))
        self.assertFalse(A.security_clear(pick(include=["a.gguf"], grade="C") | {"extra": {"include": ["b.gguf"]}}))
        self.assertFalse(A.security_clear(pick(include=["a.gguf"]) | {"extra": {}}))
        bad = pick(); rep = json.loads(bad["sec_report"])
        for mark in (True, {}, {"grade": "C"}, {"grade": "C", "revision": SHA}, {"grade": "D", "revision": SHA, "include": None}):
            self.assertFalse(A.security_clear({**bad, "sec_report": json.dumps({**rep, "cleared": mark})}), mark)

        base = {"repo": "o/r", "kind": "model", "overall": "C", "revision": SHA, "scope": {"include": None}}
        ok = {"grade": "C", "revision": SHA, "include": None}
        for extra, passes in (({}, False), ({"cleared": ok}, True), ({"cleared": {**ok, "revision": "c" * 40}}, False), ({"cleared": ok, "overall": "D"}, False)):
            with patch.object(A, "api", return_value={**base, **extra}):
                self.assertEqual(A.security_preflight("o/r", "model", SHA) is None, passes, extra)

    def test_held_processor_files_are_asked_for_again_until_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            stash = Path(tmp).resolve() / "stash"; d = stash / "models/hf/whisper-x"; d.mkdir(parents=True)
            (d / "config.json").write_text(json.dumps({"model_type": "whisper"}))
            info = lambda url: {"sha": SHA} if url.endswith("openai/whisper-x") else {"cardData": {"base_model": "openai/whisper-x"}}
            fetch = lambda url, out: bool(out.write_text("{}"))
            with patch.object(A, "STASH", stash), patch.object(A, "STATE", Path(tmp) / "state.json"), patch.object(A, "log"), \
                 patch.object(A, "_hf_json", side_effect=info), patch.object(A, "_hf_get_file", side_effect=fetch), \
                 patch.object(A, "security_preflight", return_value="held") as gate:
                self.assertIsNone(A.complete_whisper_processor(d, "o/whisper-x"))
                A.retry_held_processors()
                self.assertEqual(A.load_state()["processor_held"], {"models/hf/whisper-x": "o/whisper-x"})
                self.assertFalse((d / "preprocessor_config.json").exists())
                gate.return_value = None
                A.retry_held_processors()
                self.assertTrue((d / "preprocessor_config.json").exists())
                self.assertEqual(A.load_state()["processor_held"], {})

    def test_preflight_clears_only_the_revision_and_files_it_asked_about(self):
        new, inc = "2" * 40, ["q4.gguf"]
        good = {"repo": "o/r", "kind": "model", "overall": "B", "revision": new, "scope": {"include": inc}}
        def ask(rep, revision=new):
            with patch.object(A, "api", return_value=rep) as call:
                return A.security_preflight("o/r", "model", revision, inc), call
        held, call = ask(good)
        self.assertIsNone(held)
        self.assertEqual(call.call_args.args[2], {"repo": "o/r", "kind": "model", "revision": new, "include": inc})
        for bad in ({"revision": SHA}, {"scope": {"include": None}}, {"scope": None}, {"repo": "o/x"}, {"kind": "dataset"},
                    {"overall": "C"}, {"overall": None}):
            with self.subTest(bad=bad):
                self.assertIn("held for review", ask({**good, **bad})[0])
        self.assertIn("held for review", ask([])[0])
        held, call = ask(good, "main")
        self.assertIn("no exact revision", held)
        call.assert_not_called()
        with patch.object(A, "api", side_effect=OSError("down")):
            self.assertIn("unavailable", A.security_preflight("o/r", "model", new, inc))

    def test_a_cleared_update_keeps_its_include_list_in_the_new_pin(self):
        new, inc = "2" * 40, ["q4.gguf"]
        with tempfile.TemporaryDirectory() as tmp:
            stash = Path(tmp).resolve() / "stash"
            old = stash / "models/hf/m"; old.mkdir(parents=True); (old / "q4.gguf").write_bytes(b"old")
            (stash / "manifests").mkdir()
            plan = {"repo": "o/r", "kind": "model", "path": "models/hf/m", "revision": SHA, "new": new, "include": inc,
                    "changed": ["q4.gguf"], "download_bytes": 3, "total_bytes": 3, "new_tree": {"q4.gguf": ("x", 3)}}
            rep = {"repo": "o/r", "kind": "model", "overall": "B", "revision": new, "scope": {"include": inc}}
            def download(args, dest, total):
                self.assertEqual(args[args.index("--revision") + 1], new)
                self.assertEqual(args[args.index("--include") + 1], "q4.gguf")
                (dest / "q4.gguf").write_bytes(b"new")
                return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
            report = {"waiting": [], "updated": []}
            with patch.object(A, "STASH", stash), patch.object(A, "api", return_value=rep), patch.object(A, "log"), \
                 patch.object(A, "activity"), patch.object(A, "free_bytes", return_value=1e12), \
                 patch.object(A, "keep_awake", side_effect=lambda x: x), patch.object(A, "hf_download", side_effect=download):
                self.assertEqual(A.apply_update(plan, report, 0, 100, 0), 3)
            self.assertEqual(report["waiting"], [])
            pins = json.loads((stash / "manifests/scout-pins.json").read_text())
            self.assertEqual((pins[-1]["revision"], pins[-1]["include"]), (new, inc))


if __name__ == "__main__":
    unittest.main()
