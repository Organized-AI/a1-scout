"""speed-republish sends saved rows the Worker lacks, once, keeping their machine labels. Fixtures only; no network."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
import speed_republish as R

FIXTURES = ROOT / "tests" / "fixtures" / "speed_republish"
JORDAN = "m4_jordans-mac-mini_via_Tailnet_from_m1"
CLAW = "m4_claws-mac-mini_via_Tailnet_from_m1"


class FakeWorker:
    """GET /api/bench/speed with machine, limit and before; POST stores by uid, like the real route."""
    def __init__(self, page=200):
        self.rows, self.calls, self.fail, self.page = [], [], None, page

    def api(self, path, method="GET", body=None):
        self.calls.append((method, path))
        if self.fail:
            raise self.fail
        if method == "POST":
            assert path == "/api/bench/speed", path
            if any(r["uid"] == body["uid"] for r in self.rows):
                return {"ok": True, "duplicate": True}
            self.rows.append({**body, "id": len(self.rows) + 1})
            return {"ok": True, "duplicate": False}
        query = dict(p.split("=") for p in path.split("?")[1].split("&"))
        limit, before = int(query["limit"]), int(query.get("before", 10 ** 9))
        found = sorted((r for r in self.rows if r["machine"] == query["machine"] and r["id"] < before), key=lambda r: -r["id"])
        page = found[:min(limit, self.page)]
        more = len(found) > len(page)
        return {"rows": page, "has_more": more, "next_before": page[-1]["id"] if more else None}


class SpeedRepublish(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "state"
        shutil.copytree(FIXTURES, self.state)
        self.worker = FakeWorker()
        self.A = SimpleNamespace(STATE_DIR=self.state, api=self.worker.api, log=lambda *a: None, LOCK=self.state / "scout.lock")

    def posted(self):
        return [p for m, p in self.worker.calls if m == "POST"]

    def test_default_sources_are_this_macs_rows_and_the_tailnet_files(self):
        self.assertEqual(R.default_sources(self.state), [str(self.state / "bench/speed/*.json"), str(self.state / "speedlab-2026-11-27/tailnet-*.json")])

    def test_labels_keep_their_words_and_spaces_become_underscores(self):
        self.assertEqual(R.machine_label("m4 jordans-mac-mini via Tailnet from m1"), JORDAN)
        self.assertEqual(R.machine_label("m1"), "m1")
        self.assertIsNone(R.machine_label("m4 (office)"))
        self.assertIsNone(R.machine_label("x" * 81))
        self.assertIsNone(R.machine_label(""))

    def test_first_run_sends_every_saved_row_with_its_machine_label(self):
        out = R.republish(self.A)
        self.assertEqual((out["found"], out["ready"], out["already_stored"], out["to_send"], out["posted"]), (20, 20, 0, 20, 20))
        self.assertEqual(out["machines"], ["m1", CLAW, JORDAN])
        self.assertEqual(out["problems"], [])
        by_machine = {}
        for r in self.worker.rows:
            by_machine[r["machine"]] = by_machine.get(r["machine"], 0) + 1
        self.assertEqual(by_machine, {"m1": 4, JORDAN: 8, CLAW: 8})
        self.assertTrue(all(p == "/api/bench/speed" for p in self.posted()))
        self.assertFalse(any("output" in r for r in self.worker.rows))

    def test_second_run_sends_nothing(self):
        R.republish(self.A)
        before = len(self.posted())
        out = R.republish(self.A)
        self.assertEqual((out["already_stored"], out["to_send"], out["posted"]), (20, 0, 0))
        self.assertEqual(len(self.posted()), before, "no POST at all when every uid is stored")

    def test_only_the_rows_the_worker_lacks_are_sent(self):
        saved = json.loads((self.state / "speedlab-2026-11-27/tailnet-jordans-mac-mini.json").read_text())
        for row in saved[:3]:
            self.worker.api("/api/bench/speed", "POST", {**row, "machine": JORDAN})
        self.worker.calls.clear()
        out = R.republish(self.A)
        self.assertEqual((out["already_stored"], out["to_send"], out["posted"]), (3, 17, 17))
        self.assertEqual(len(self.posted()), 17)
        self.assertEqual(len({r["uid"] for r in self.worker.rows}), 20)

    def test_stored_uids_are_read_through_every_page(self):
        self.worker.page = 3
        R.republish(self.A)
        self.worker.calls.clear()
        out = R.republish(self.A)
        self.assertEqual(out["to_send"], 0)
        gets = [p for m, p in self.worker.calls if m == "GET" and f"machine={JORDAN}" in p]
        self.assertEqual(len(gets), 3, "8 stored rows at 3 a page is 3 reads")
        self.assertIn("&before=", gets[1])

    def test_dry_run_reads_and_reports_but_sends_nothing(self):
        out = R.republish(self.A, dry_run=True)
        self.assertEqual((out["to_send"], out["posted"], out["dry_run"]), (20, 0, True))
        self.assertEqual(self.posted(), [])
        self.assertEqual(self.worker.rows, [])

    def test_offline_rows_wait_in_the_speed_queue_and_go_out_once_later(self):
        real = self.worker.api
        def offline_posts(path, method="GET", body=None):
            if method == "POST":
                raise urllib.error.URLError("offline")
            return real(path, method, body)
        self.A.api = offline_posts
        out = R.republish(self.A)
        self.assertEqual((out["posted"], out["queued"]), (0, 20))
        queue = self.state / "bench" / "pending-speed.jsonl"
        self.assertEqual(len(queue.read_text().splitlines()), 20)
        self.A.api = real
        again = R.republish(self.A)
        self.assertEqual(again["flushed"], 20)
        self.assertEqual(len({r["uid"] for r in self.worker.rows}), 20)
        self.assertEqual(len(self.worker.rows), 20, "the same uid is never stored twice")
        self.assertFalse(queue.exists())

    def test_when_stored_rows_cannot_be_read_nothing_is_sent(self):
        self.worker.fail = urllib.error.URLError("offline")
        with self.assertRaises(urllib.error.URLError):
            R.republish(self.A)
        self.assertEqual(self.posted(), [])

    def test_bad_files_and_rows_are_reported_and_skipped(self):
        (self.state / "bench/speed/broken.json").write_text("{not json")
        (self.state / "bench/speed/partial.json").write_text(json.dumps({"uid": "partial-1", "machine": "m1"}))
        (self.state / "bench/speed/label.json").write_text(json.dumps({"uid": "label-1", "machine": "m4 (office)", "model": "m", "bank": "b", "task_id": "t", "target": "omlx", "phase": "prefill", "workload": "chat"}))
        (self.state / "bench/speed/list.json").write_text(json.dumps(["not a row"]))
        out = R.republish(self.A)
        self.assertEqual(out["posted"], 20)
        text = "\n".join(out["problems"])
        self.assertIn("broken.json: not readable JSON", text)
        self.assertIn("partial-1 is missing model, bank, task_id, target, phase, workload", text)
        self.assertIn("label-1 has a machine label the Worker cannot store", text)
        self.assertIn("list.json: item 0 is not a measurement", text)
        self.assertEqual(len(out["problems"]), 4)

    def test_a_uid_saved_in_two_files_is_sent_once(self):
        first = sorted((self.state / "bench/speed").glob("*.json"))[0]
        shutil.copy(first, self.state / "bench/speed/copy.json")
        out = R.republish(self.A)
        self.assertEqual((out["found"], out["ready"], out["posted"]), (21, 20, 20))

    def test_source_override_reads_only_those_files(self):
        out = R.republish(self.A, [str(self.state / "speedlab-2026-11-27/tailnet-claws-*.json")])
        self.assertEqual((out["found"], out["machines"]), (8, [CLAW]))

    def test_command_prints_a_summary_and_refuses_while_a_run_holds_the_lock(self):
        import contextlib, fcntl, io
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            out = R.main(["--dry-run"], self.A)
        self.assertEqual(json.loads(buffer.getvalue())["to_send"], 20)
        self.assertEqual(out["posted"], 0)
        with open(self.A.LOCK, "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                self.assertIsNone(R.main([], self.A))
        self.assertIn("scout.lock is held", buffer.getvalue())
        self.assertEqual(self.posted(), [])


if __name__ == "__main__":
    unittest.main()


class AsciiLabels(unittest.TestCase):
    def test_a_label_with_an_accented_letter_is_refused_like_the_worker_refuses_it(self):
        self.assertIsNone(R.machine_label("m4 caf\u00e9"))
        self.assertEqual(R.machine_label("m4 jordans-mac-mini via Tailnet from m1"), "m4_jordans-mac-mini_via_Tailnet_from_m1")
