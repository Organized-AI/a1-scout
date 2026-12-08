"""A1 Bench on llama.cpp: the GGUF map, discovery, runtime choice, llama-server stream parsing, and both runners
against a fake llama-server. No model loads and nothing touches the A1: GGUFs are a few bytes in a temp "stash".

    cd ~/nvme-stash/a1-scout && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_bench_llama -v
"""
import json, os, signal, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
import agent as A          # noqa: E402
import bench as B          # noqa: E402
import llama_server as L   # noqa: E402

FAKE = [sys.executable, str(ROOT / "tests/fakes/fake_runner.py")]
FAKE_SERVER = ROOT / "tests/fakes/fake_llama_server.py"


def mkstash():
    tmp = Path(tempfile.mkdtemp())
    return tmp, tmp / "A1/stash"


def mk(stash, rel, files):
    d = stash / rel
    d.mkdir(parents=True, exist_ok=True)
    for f, n in files.items():
        (d / f).write_bytes(b"\0" * n)
    return d


def write_map(stash, items, name="gguf-bench-twins-2026-11-07.json"):
    (stash / "manifests").mkdir(parents=True, exist_ok=True)
    p = stash / "manifests" / name
    p.write_text(json.dumps({"written": "test", "items": items}))
    return p


def entry(gguf, suites, status="ok", files=None, runtime="llama.cpp", **kw):
    e = {"gguf": gguf, "suites": suites, "status": status, "runtime": runtime, "format": "gguf", **kw}
    if files is not None:
        e["files"] = files
    return e


SYS1 = "llama.cpp-systemone (/v1/systemone)"


class GgufMap(unittest.TestCase):
    def test_only_verified_entries_are_used(self):
        _, stash = mkstash()
        p = write_map(stash, [entry("models/gguf/A", ["rag-notes"], "ok"), entry("models/gguf/B", ["rag-notes"], "queued"),
                              entry("models/gguf/C", ["rag-notes"], "skipped"), entry("models/gguf/D", ["gtm-gate"], "on drive", runtime=SYS1),
                              entry("models/gguf/E", ["rag-notes"], "failed"), {"gguf": "models/gguf/F", "status": "ok"},
                              "junk", entry(None, ["rag-notes"])])
        got = B.load_gguf_map(p)
        self.assertEqual([e["gguf"] for e in got], ["models/gguf/A", "models/gguf/C", "models/gguf/D"])
        self.assertIsNone(got[2]["files"])             # the Kev entries name no files: the folder is searched

    def test_missing_or_half_written_map_reads_empty(self):
        _, stash = mkstash()
        self.assertEqual(B.load_gguf_map(stash / "nope.json"), [])
        (stash / "manifests").mkdir(parents=True)
        half = stash / "manifests/gguf-bench-twins-x.json"
        half.write_text('{"items": [{"gguf": ')
        self.assertEqual(B.load_gguf_map(half), [])

    def test_odd_types_never_crash(self):
        _, stash = mkstash()
        (stash / "manifests").mkdir(parents=True)
        for doc in ({"items": None}, {"items": 5}, 7, None, [None, 3],
                    {"items": [{"gguf": "models/gguf/A", "suites": ["rag-notes"], "status": ["ok"]},
                               {"gguf": "models/gguf/B", "suites": ["rag-notes", 4], "status": "ok", "files": "B.gguf"}]}):
            f = stash / "manifests/m.json"
            f.write_text(json.dumps(doc))
            got = B.load_gguf_map(f)
            self.assertLessEqual(len(got), 1, doc)
        self.assertEqual((got[0]["suites"], got[0]["files"]), (["rag-notes"], None))

    def test_map_path_is_the_newest_unless_set(self):
        _, stash = mkstash()
        self.assertIsNone(B.gguf_map_path(stash))
        write_map(stash, [], "gguf-bench-twins-2026-11-01.json")
        new = write_map(stash, [], "gguf-bench-twins-2026-11-07.json")
        self.assertEqual(B.gguf_map_path(stash), new)
        self.assertEqual(B.gguf_map_path(stash, {"BENCH_GGUF_MAP": "manifests/x.json"}), stash / "manifests/x.json")
        self.assertEqual(B.gguf_map_path(stash, {"BENCH_GGUF_MAP": "/tmp/m.json"}), Path("/tmp/m.json"))

    def test_the_real_map_parses(self):
        """The map on the A1, when it is mounted: every usable entry has a folder and suites the bench knows."""
        real = Path("/Volumes/A1/stash/manifests/gguf-bench-twins-2026-11-07.json")
        if not real.exists():
            self.skipTest("A1 not mounted")
        for e in B.load_gguf_map(real):
            self.assertTrue(e["gguf"].startswith("models/"), e)
            self.assertLessEqual(set(e["suites"]), set(B.SUITES), e)


class GgufFiles(unittest.TestCase):
    def test_picks_named_largest_projector_and_first_split(self):
        _, stash = mkstash()
        d = mk(stash, "models/gguf/Q", {"Q-Q4_K_M.gguf": 300, "Q-Q8_0.gguf": 600, "mmproj-Q-f16.gguf": 50, "mmproj-Q-bf16.gguf": 40,
                                        "._Q-Q8_0.gguf": 4096})
        self.assertEqual([p.name if p else None for p in L.gguf_files(d)], ["Q-Q8_0.gguf", "mmproj-Q-f16.gguf"])
        self.assertEqual(L.gguf_files(d, ["Q-Q4_K_M.gguf"])[0].name, "Q-Q4_K_M.gguf")
        self.assertEqual(L.gguf_files(d, ["missing.gguf"]), (None, None))
        s = mk(stash, "models/gguf/S", {"S-00001-of-00002.gguf": 10, "S-00002-of-00002.gguf": 10})
        self.assertEqual(L.gguf_files(s)[0].name, "S-00001-of-00002.gguf")
        self.assertEqual(L.gguf_files(mk(stash, "models/gguf/empty", {})), (None, None))
        self.assertEqual(L.gguf_files(d, ["../Q/Q-Q8_0.gguf", "/etc/x.gguf"]), (None, None))   # names never leave the folder
        self.assertEqual(L.gguf_files(d, ["Q-Q4_K_M.gguf", "mmproj-Q-bf16.gguf"])[1].name, "mmproj-Q-bf16.gguf")

    def test_dangling_links_and_split_sizes(self):
        _, stash = mkstash()
        d = mk(stash, "models/gguf/D", {"ok.gguf": 10})
        (d / "half.gguf").symlink_to(d / "gone.gguf")              # a download mid-rename
        self.assertEqual(L.gguf_files(d)[0].name, "ok.gguf")
        s = mk(stash, "models/gguf/S", {"S-00001-of-00003.gguf": 10, "S-00002-of-00003.gguf": 20, "S-00003-of-00003.gguf": 30,
                                        "mmproj-S-f16.gguf": 5})
        model, mm = L.gguf_files(s)
        self.assertEqual(L.gguf_size(model, mm), 65)
        (s / "S-00003-of-00003.gguf").unlink()
        self.assertEqual(L.gguf_size(model, mm), -1)                # a missing part is never "small"


class Discovery(unittest.TestCase):
    def setUp(self):
        self.tmp, self.stash = mkstash()
        mk(self.stash, "models/gguf/Qwen3-1.7B-GGUF", {"Qwen3-1.7B-Q8_0.gguf": 2000})
        mk(self.stash, "models/gguf/Qwen3-4B-GGUF", {"Qwen3-4B-Q4_K_M.gguf": 3000, "Qwen3-4B-Q8_0.gguf": 5000})
        mk(self.stash, "models/gguf/VL-GGUF", {"VL-Q4.gguf": 1000, "mmproj-VL-f16.gguf": 900})
        mk(self.stash, "models/gguf/Kev-0.8B-GGUF", {"Kev-0.8B-Q8_0.gguf": 800})
        mk(self.stash, "models/gguf/Kev-9B-GGUF", {"Kev-9B-Q4_K_M.gguf": 9000})
        mk(self.stash, "models/ggml/whisper.cpp", {"ggml-large-v3.bin": 100})
        outside = mk(self.tmp, "elsewhere/Evil-GGUF", {"evil.gguf": 10})
        (self.stash / "models/gguf/Evil-GGUF").symlink_to(outside)
        self.entries = B.load_gguf_map(write_map(self.stash, [
            entry("models/gguf/Qwen3-1.7B-GGUF", ["rag-notes", "sql-ga4"], files=["Qwen3-1.7B-Q8_0.gguf"]),
            entry("models/gguf/Qwen3-4B-GGUF", ["sql-ga4", "rag-notes"], files=["Qwen3-4B-Q4_K_M.gguf"]),
            entry("models/gguf/VL-GGUF", ["screen", "rag-notes"], files=["VL-Q4.gguf", "mmproj-VL-f16.gguf"]),
            entry("models/gguf/Kev-0.8B-GGUF", ["gtm-gate", "skill-select"], "on drive", runtime=SYS1),
            entry("models/gguf/Kev-9B-GGUF", ["skill-select"], "on drive", runtime=SYS1),
            entry("models/gguf/Clef-Flash-GGUF", ["skill-select"], "queued", runtime=SYS1),      # not downloaded yet
            entry("models/gguf/Gone-GGUF", ["rag-notes"], "ok"),                               # listed, folder missing
            entry("models/gguf/Evil-GGUF", ["rag-notes"], "ok"),
            entry("models/ggml/whisper.cpp", ["asr"], "ok", runtime="whisper.cpp", format="ggml"),
        ]))
        self.p = mock.patch.object(A, "STASH", self.stash)
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def names(self, suite, ram=64 * 2 ** 30):
        return [d.name for d in B.discover_gguf(A, suite, ram, self.entries)]

    def test_suite_runtime_and_order(self):
        # smallest first, by the GGUF actually loaded (4B's Q4 file, not its bigger Q8 sibling); projector counts
        self.assertEqual(self.names("rag-notes"), ["VL-GGUF", "Qwen3-1.7B-GGUF", "Qwen3-4B-GGUF"])
        self.assertEqual(self.names("skill-select"), ["Kev-0.8B-GGUF", "Kev-9B-GGUF"])      # Clef-Flash still queued
        self.assertEqual(self.names("screen"), ["VL-GGUF"])
        self.assertEqual(self.names("asr"), [])                                            # whisper.cpp is not llama.cpp
        self.assertEqual(self.names("html-json"), [])

    def test_decision_suites_take_only_systemone_entries(self):
        e = B.load_gguf_map(write_map(self.stash, [entry("models/gguf/Qwen3-1.7B-GGUF", ["gtm-gate"])], "gguf-bench-twins-z.json"))
        self.assertEqual(B.discover_gguf(A, "gtm-gate", 64 * 2 ** 30, e), [])
        e = B.load_gguf_map(write_map(self.stash, [entry("models/gguf/Kev-0.8B-GGUF", ["rag-notes"], runtime=SYS1)], "gguf-bench-twins-z.json"))
        self.assertEqual(B.discover_gguf(A, "rag-notes", 64 * 2 ** 30, e), [])

    def test_fit_rule_uses_gguf_sizes(self):
        # 75% of RAM with 1.2x headroom: 2000 bytes needs 3200 bytes of RAM; 1900 + projector needs 3040
        self.assertEqual(self.names("rag-notes", ram=3200), ["VL-GGUF", "Qwen3-1.7B-GGUF"])
        self.assertEqual(self.names("rag-notes", ram=3199), ["VL-GGUF"])
        self.assertEqual(self.names("rag-notes", ram=3039), [])

    def test_split_models_are_sized_whole_and_broken_folders_skipped(self):
        mk(self.stash, "models/gguf/Big-GGUF", {"Big-00001-of-00002.gguf": 2000, "Big-00002-of-00002.gguf": 2000})
        (self.stash / "models/gguf/Qwen3-1.7B-GGUF/half.gguf").symlink_to(self.stash / "nowhere.gguf")
        e = self.entries + B.load_gguf_map(write_map(self.stash, [entry("models/gguf/Big-GGUF", ["rag-notes"])], "x.json"))
        self.assertNotIn("Big-GGUF", [d.name for d in B.discover_gguf(A, "rag-notes", 4000, e)])       # 4000 bytes, not 2000
        self.assertIn("Big-GGUF", [d.name for d in B.discover_gguf(A, "rag-notes", 64 * 2 ** 30, e)])
        self.assertIn("Qwen3-1.7B-GGUF", [d.name for d in B.discover_gguf(A, "rag-notes", 64 * 2 ** 30, e)])

    def test_a_stray_gguf_does_not_move_an_mlx_model(self):
        d = mk(self.stash, "models/mlx/Mixed-4bit", {"model.safetensors": 10, "extra.gguf": 10})
        (d / "config.json").write_text(json.dumps({"model_type": "qwen3"}))
        self.assertFalse(B.is_gguf(d))
        self.assertTrue(B.is_gguf(self.stash / "models/gguf/Kev-0.8B-GGUF"))
        self.assertEqual(B.model_kind(d, "rag-notes"), "llm")
        self.assertEqual(B.runner_extra(d, "rag-notes", self.entries, self.stash, gguf=False), [])
        self.assertIsNone(B.planned_runtime(d, "rag-notes"))       # MLX rows that fail to load keep runtime None, as before

    def test_mlx_discovery_still_skips_gguf(self):
        mk(self.stash, "models/mlx/Qwen3-1.7B-4bit", {"model.safetensors": 1000})
        (self.stash / "models/mlx/Qwen3-1.7B-4bit/config.json").write_text(json.dumps({"model_type": "qwen3"}))
        self.assertEqual([d.name for d in B.discover_models(A, "rag-notes", 64 * 2 ** 30)], ["Qwen3-1.7B-4bit"])

    def test_kinds_and_runner_args(self):
        g = self.stash / "models/gguf"
        self.assertEqual(B.model_kind(g / "Qwen3-1.7B-GGUF", "rag-notes", gguf=True), "llm")
        self.assertEqual(B.model_kind(g / "VL-GGUF", "screen", gguf=True), "vlm")
        self.assertEqual(B.model_kind(g / "Kev-0.8B-GGUF", "skill-select", gguf=True), "systemone")
        self.assertEqual(B.runner_extra(g / "Qwen3-4B-GGUF", "rag-notes", self.entries, self.stash),
                         ["--runtime", "llama_cpp", "--gguf", "Qwen3-4B-Q4_K_M.gguf"])
        self.assertEqual(B.runner_extra(g / "Kev-0.8B-GGUF", "skill-select", self.entries, self.stash), [])
        self.assertEqual(B.runner_extra(self.stash / "models/mlx/x", "asr", self.entries, self.stash, gguf=False), [])
        self.assertEqual(B.planned_runtime(g / "Kev-0.8B-GGUF", "gtm-gate", gguf=True), "llama_cpp_systemone")
        self.assertEqual(B.planned_runtime(g / "Qwen3-4B-GGUF", "sql-ga4", gguf=True), "llama_cpp")


class RuntimeChoice(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(B.default_runtime({}, "darwin"), "mlx")
        self.assertEqual(B.default_runtime({}, "linux"), "llama_cpp")
        self.assertEqual(B.default_runtime({"BENCH_RUNTIME": "llama_cpp"}, "darwin"), "llama_cpp")
        self.assertEqual(B.default_runtime({"BENCH_RUNTIME": "mlx"}, "linux"), "mlx")
        with self.assertRaises(SystemExit):
            B.default_runtime({"BENCH_RUNTIME": "onnx"}, "darwin")

    def test_parse_args(self):
        self.assertEqual(B.parse_args(["rag-notes"]), ("rag-notes", None, False))      # old callers keep their 3-tuple
        self.assertEqual(B.parse_args(["all", "--runtime", "llama_cpp", "--fresh"], with_runtime=True), ("all", None, True, "llama_cpp"))
        self.assertEqual(B.parse_args(["asr", "--runtime=mlx"], with_runtime=True)[3], "mlx")
        with self.assertRaises(SystemExit):
            B.parse_args(["rag-notes", "--runtime", "vllm"])


class StreamParsing(unittest.TestCase):
    def chunks(self, *pieces, timings=None):
        out = [f"data: {json.dumps({'choices': [{'delta': {'content': p}}]})}" for p in pieces]
        if timings:
            out.append(f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}], 'timings': timings})}")
        return out + ["data: [DONE]", f"data: {json.dumps({'choices': [{'delta': {'content': 'after done'}}]})}"]

    def test_sse_lines(self):
        lines = [b": keep-alive", b"", b"data: {\"a\": 1}", "event: x", "data: not json", "data: {\"b\": 2}", "data: [DONE]", "data: {\"c\": 3}"]
        self.assertEqual(list(L.parse_sse(lines)), [{"a": 1}, {"b": 2}])

    def test_ttft_and_decode_rate_from_timings(self):
        clock = iter([1.25, 2.0]).__next__              # first token at +250 ms, stream ends at +1000 ms
        text, ttft, tps, lat = L.collect_stream(L.parse_sse(self.chunks("Final ", "answer: ", "email", timings={"predicted_per_second": 41.5})), 1.0, clock)
        self.assertEqual(text, "Final answer: email")
        self.assertAlmostEqual(ttft, 250.0)
        self.assertEqual(tps, 41.5)
        self.assertAlmostEqual(lat, 1000.0)

    def test_decode_rate_without_timings(self):
        clock = iter([1.1, 2.1]).__next__
        _, _, tps, _ = L.collect_stream(L.parse_sse(self.chunks("a", "b", "c", "d", "e")), 1.0, clock)
        self.assertAlmostEqual(tps, 4.0)               # 4 tokens after the first, in 1 s

    def test_reasoning_counts_for_ttft_but_not_the_answer(self):
        lines = [f"data: {json.dumps({'choices': [{'delta': {'reasoning_content': 'hmm'}}]})}",
                 f"data: {json.dumps({'choices': [{'delta': {'content': 'yes'}}]})}", "data: [DONE]"]
        clock = iter([1.1, 1.5]).__next__
        text, ttft, _, _ = L.collect_stream(L.parse_sse(lines), 1.0, clock)
        self.assertEqual(text, "yes")
        self.assertAlmostEqual(ttft, 100.0)

    def test_empty_stream_and_errors(self):
        text, ttft, tps, _ = L.collect_stream(L.parse_sse(["data: [DONE]"]), 0.0, iter([1.0]).__next__)
        self.assertEqual((text, ttft, tps), ("", None, None))
        with self.assertRaises(RuntimeError):
            L.collect_stream([{"error": {"message": "context full"}}], 0.0, iter([1.0]).__next__)

    def test_server_args(self):
        a = L.server_args("/bin/llama-server", "/m/x.gguf", 8123, env={})
        self.assertEqual(a[:3], ["/bin/llama-server", "-m", "/m/x.gguf"])
        self.assertIn("--offline", a); self.assertIn("--jinja", a)
        self.assertEqual(a[a.index("--host") + 1], "127.0.0.1")
        self.assertNotIn("--mmproj", a)
        v = L.server_args("/bin/llama-server", "/m/x.gguf", 8123, mmproj="/m/mmproj.gguf", env={"BENCH_LLAMA_NGL": "99"})
        self.assertEqual(v[v.index("--mmproj") + 1], "/m/mmproj.gguf")
        self.assertEqual(v[v.index("-ngl") + 1], "99")
        d = L.server_args("/bin/llama-server", "/m/k.gguf", 8123, decision=True, env={})
        self.assertEqual(d[d.index("-np") + 1], "4")
        self.assertIn("-kvu", d)                         # Clef's all-questions prompt gets the whole context


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:                                             # a zombie is dead for our purposes
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return bool(out) and not out.startswith("Z")
    except OSError:
        return True


def wait_dead(pid, seconds=10):
    end = time.time() + seconds
    while time.time() < end and pid_alive(pid):
        time.sleep(0.1)
    return not pid_alive(pid)


class Runners(unittest.TestCase):
    """bench_runner.py --runtime llama_cpp and decision_runner.py --kind systemone against the fake llama-server."""

    def setUp(self):
        self.tmp, self.stash = mkstash()
        self.log = self.tmp / "server.log"
        self.env = dict(os.environ, LLAMA_SERVER=str(FAKE_SERVER), FAKE_LLAMA_LOG=str(self.log), PYTHONDONTWRITEBYTECODE="1")

    def server_log(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def run_runner(self, script, args, tasks, env=None):
        p = subprocess.run([sys.executable, str(ROOT / "agent" / script), *args], input=json.dumps({"tasks": tasks}),
                           capture_output=True, text=True, env=env or self.env, timeout=60)
        ev = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
        self.server_events = [e for e in ev if e["event"] == "server"]     # the pid, for bench.py's cleanup
        return p.returncode, [e for e in ev if e["event"] != "server"], p.stderr

    def test_text_runner_emits_the_mlx_events_and_stops_the_server(self):
        d = mk(self.stash, "models/gguf/VL-GGUF", {"VL-Q4.gguf": 10, "mmproj-VL-f16.gguf": 5})
        tasks = [{"id": "a", "prompt": "Which field?", "max_tokens": 64}, {"id": "b", "prompt": "Again?", "max_tokens": 2}]
        rc, ev, err = self.run_runner("bench_runner.py", ["--runtime", "llama_cpp", "--model", str(d), "--kind", "vlm"], tasks)
        self.assertEqual(rc, 0, err)
        self.assertEqual([e["event"] for e in ev], ["loaded", "result", "result", "done"])
        self.assertEqual(ev[0]["runtime"], "llama_cpp")
        self.assertGreater(ev[0]["load_s"], 0)
        self.assertEqual([e["pid"] for e in self.server_events], [self.server_log()[0]["pid"]])
        a, b = ev[1], ev[2]
        self.assertEqual(a["output"], "Final answer: email")
        self.assertEqual(b["output"], "Final an")                        # max_tokens=2 reached the server (2 chunks)
        for r in (a, b):
            self.assertEqual(set(r) >= {"id", "output", "ttft_ms", "tok_s", "latency_ms"}, True)
            self.assertEqual(r["tok_s"], 77.5)
            self.assertLessEqual(r["ttft_ms"], r["latency_ms"])
        log = self.server_log()
        start = next(e for e in log if e["ev"] == "start")
        self.assertIn("--mmproj", start["argv"])
        self.assertTrue(start["argv"][start["argv"].index("--mmproj") + 1].endswith("mmproj-VL-f16.gguf"))
        req = next(e for e in log if e["ev"] == "request")
        self.assertEqual(req["path"], "/v1/chat/completions")
        self.assertEqual((req["body"]["temperature"], req["body"]["max_tokens"], req["body"]["stream"]), (0.0, 64, True))
        self.assertEqual(req["body"]["messages"], [{"role": "user", "content": "Which field?"}])
        self.assertTrue(wait_dead(start["pid"]), "llama-server still running after the runner exited")

    def test_named_gguf_and_no_projector(self):
        d = mk(self.stash, "models/gguf/Q", {"Q-Q4.gguf": 10, "Q-Q8.gguf": 20})
        rc, ev, err = self.run_runner("bench_runner.py", ["--runtime", "llama_cpp", "--model", str(d), "--kind", "llm", "--gguf", "Q-Q4.gguf"],
                                      [{"id": "a", "prompt": "x", "max_tokens": 8}])
        self.assertEqual(rc, 0, err)
        argv = self.server_log()[0]["argv"]
        self.assertTrue(argv[argv.index("-m") + 1].endswith("Q-Q4.gguf"))
        self.assertNotIn("--mmproj", argv)

    def test_load_failure_is_an_error_event(self):
        d = mk(self.stash, "models/gguf/Bad", {"bad.gguf": 10})
        rc, ev, _ = self.run_runner("bench_runner.py", ["--runtime", "llama_cpp", "--model", str(d), "--kind", "llm"],
                                    [{"id": "a", "prompt": "x"}], env=dict(self.env, FAKE_LLAMA_FAIL="1"))
        self.assertEqual(rc, 3)
        self.assertEqual(ev[0]["event"], "error")
        self.assertIn("invalid magic", ev[0]["error"])
        rc, ev, _ = self.run_runner("bench_runner.py", ["--runtime", "llama_cpp", "--model", str(d), "--kind", "llm"],
                                    [{"id": "a", "prompt": "x"}], env=dict(self.env, LLAMA_SERVER="/nonexistent/llama-server"))
        self.assertEqual((rc, ev[0]["event"]), (3, "error"))
        self.assertIn("build-llama-server.sh", ev[0]["error"])
        rc, ev, _ = self.run_runner("bench_runner.py", ["--runtime", "llama_cpp", "--model", str(d), "--kind", "asr"], [{"id": "a", "prompt": "x"}])
        self.assertIn("whisper.cpp", ev[0]["error"])

    def test_decision_runner_systemone_scores_like_the_mlx_loaders(self):
        d = mk(self.stash, "models/gguf/Kev-0.8B-GGUF", {"Kev-0.8B-Q8_0.gguf": 10})
        bank = B.load_bank("skill-select")
        # the fake says yes (0.9) only to the first question: a pick when the gold skill is listed first
        task = next(t for t in bank if t["select_gold"] and list(t["questions"])[0] == t["select_gold"])
        gate = B.load_bank("gtm-gate")[0]
        rtasks = B.runner_tasks([task, gate], self.tmp)
        rc, ev, err = self.run_runner("decision_runner.py", ["--model", str(d), "--kind", "systemone"], rtasks)
        self.assertEqual(rc, 0, err)
        self.assertEqual([e["event"] for e in ev], ["loaded", "result", "result", "done"])
        self.assertEqual(ev[0]["runtime"], "llama_cpp_systemone")
        req = next(e for e in self.server_log() if e["ev"] == "request")
        self.assertEqual(req["path"], "/v1/systemone")
        self.assertEqual(req["body"], {"state": task["state"], "questions": task["questions"]})   # the clef/kev request shape
        self.assertEqual(B.score(task, ev[1]["output"]), (True, 1.0, None))
        ok, sc, _ = B.score(gate, ev[2]["output"])                          # choice/score/noul answers all parse
        self.assertGreater(sc, 0.0)
        self.assertTrue(wait_dead(self.server_log()[0]["pid"]))

    def test_a_killed_runner_does_not_leave_the_server_running(self):
        d = mk(self.stash, "models/gguf/Q", {"Q.gguf": 10})
        p = subprocess.Popen([sys.executable, str(ROOT / "agent/bench_runner.py"), "--runtime", "llama_cpp", "--model", str(d), "--kind", "llm"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                             env=dict(self.env, FAKE_LLAMA_TEXT="x" * 4000))
        p.stdin.write(json.dumps({"tasks": [{"id": str(i), "prompt": "x", "max_tokens": 1000} for i in range(500)]})); p.stdin.close()
        self.assertEqual([json.loads(p.stdout.readline())["event"] for _ in range(2)], ["server", "loaded"])
        pid = self.server_log()[0]["pid"]
        p.send_signal(signal.SIGKILL)                   # what bench.py's timeout does; no handler in the runner runs
        p.wait(); p.stdout.close()
        self.assertTrue(wait_dead(pid, 15), "the watchdog did not stop llama-server")

    def test_bench_timeout_waits_for_the_server_before_returning(self):
        """bench.run_model SIGKILLs a runner that overruns; the next model must not load beside its llama-server."""
        d = mk(self.stash, "models/gguf/Q", {"Q.gguf": 10})
        tasks = [{"id": str(i), "prompt": "x", "max_tokens": 1000} for i in range(500)]
        with mock.patch.dict(os.environ, {"LLAMA_SERVER": str(FAKE_SERVER), "FAKE_LLAMA_LOG": str(self.log),
                                          "FAKE_LLAMA_TEXT": "x" * 4000}):
            got = B.run_model([sys.executable, str(ROOT / "agent/bench_runner.py")], d, "llm", tasks, timeout=3,
                              extra=["--runtime", "llama_cpp"])
        self.assertIsInstance(got["server_pid"], int)
        self.assertFalse(pid_alive(got["server_pid"]), "llama-server outlived run_model")
        self.assertIn("runner exited", got["error"] or "")

    def test_sigterm_stops_the_server_too(self):
        d = mk(self.stash, "models/gguf/Kev", {"k.gguf": 10})
        p = subprocess.Popen([sys.executable, str(ROOT / "agent/decision_runner.py"), "--model", str(d), "--kind", "systemone"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=self.env)
        t = B.runner_tasks(B.load_bank("skill-select")[:1], self.tmp)[0]
        p.stdin.write(json.dumps({"tasks": [t] * 2000})); p.stdin.close()
        self.assertEqual([json.loads(p.stdout.readline())["event"] for _ in range(2)], ["server", "loaded"])
        pid = self.server_log()[0]["pid"]
        p.terminate(); p.wait(); p.stdout.close()
        self.assertTrue(wait_dead(pid, 15))


class BenchOnLlama(unittest.TestCase):
    """`agent.py bench --runtime llama_cpp` with the fake runner: discovery from the map, runner args, rows, asr skip."""

    def setUp(self):
        self.tmp, self.stash = mkstash()
        mk(self.stash, "models/gguf/Qwen3-1.7B-GGUF", {"Qwen3-1.7B-Q8_0.gguf": 2000})
        mk(self.stash, "models/gguf/Kev-0.8B-GGUF", {"Kev-0.8B-Q8_0.gguf": 800})
        m = mk(self.stash, "models/mlx/Qwen3-1.7B-4bit", {"model.safetensors": 1000})
        (m / "config.json").write_text(json.dumps({"model_type": "qwen3"}))
        write_map(self.stash, [entry("models/gguf/Qwen3-1.7B-GGUF", ["rag-notes"], files=["Qwen3-1.7B-Q8_0.gguf"],
                                     mlx_twin="models/mlx/Qwen3-1.7B-4bit"),
                               entry("models/gguf/Kev-0.8B-GGUF", ["skill-select"], "on drive", runtime=SYS1),
                               entry("models/ggml/whisper.cpp", ["asr"], "ok", runtime="whisper.cpp")])
        self.state = self.tmp / "state"; self.state.mkdir()
        self.flog = self.tmp / "runner.log"
        self.posted, self.logs = [], []

        def api(path, method="GET", body=None, raw=False):
            self.posted.append((path, method, body))
            return {"rows": []} if path.startswith("/api/bench/leaderboard") else {"ok": True}
        self.patches = [mock.patch.object(A, "STASH", self.stash), mock.patch.object(A, "STATE_DIR", self.state),
                        mock.patch.object(A, "api", api), mock.patch.object(A, "notify", lambda *a: None),
                        mock.patch.object(A, "activity", lambda **kw: None), mock.patch.object(A, "log", self.logs.append),
                        mock.patch.dict(A.ENV, {"BENCH_MACHINE": "pi5-16gb"}), mock.patch.dict(os.environ, {"FAKE_LOG": str(self.flog)})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def bench(self, *args, **kw):
        return B.main(list(args), A, runner_cmd=FAKE, ram_bytes=kw.get("ram", 16 * 2 ** 30))

    def argvs(self):
        return [json.loads(x)["argv"] for x in self.flog.read_text().splitlines() if '"start"' in x] if self.flog.exists() else []

    def test_runtime_flag_runs_the_gguf_twin(self):
        rows = self.bench("rag-notes", "--runtime", "llama_cpp")
        self.assertEqual([(r["model"], r["model_path"], r["runtime"]) for r in rows],
                         [("Qwen3-1.7B-GGUF", "models/gguf/Qwen3-1.7B-GGUF", "fake-llama_cpp")])
        argv = self.argvs()[0]
        self.assertEqual(argv[argv.index("--kind") + 1], "llm")
        self.assertEqual(argv[argv.index("--runtime") + 1], "llama_cpp")
        self.assertEqual(argv[argv.index("--gguf") + 1], "Qwen3-1.7B-Q8_0.gguf")
        best = next(b for p, _, b in self.posted if p == "/api/bench/best")
        self.assertEqual(best["model_path"], "models/gguf/Qwen3-1.7B-GGUF")

    def test_env_selects_the_runtime_and_mlx_rows_sit_beside_gguf_rows(self):
        mlx = self.bench("rag-notes")                                # a Mac: MLX by default
        with mock.patch.dict(A.ENV, {"BENCH_RUNTIME": "llama_cpp"}):
            gg = self.bench("rag-notes")
        self.assertEqual([r["model_path"] for r in mlx], ["models/mlx/Qwen3-1.7B-4bit"])
        self.assertEqual([r["model_path"] for r in gg], ["models/gguf/Qwen3-1.7B-GGUF"])
        self.assertEqual({r["runtime"] for r in mlx + gg}, {"fake", "fake-llama_cpp"})
        self.assertNotEqual(mlx[0]["model"], gg[0]["model"])          # the leaderboard keeps one row per model name
        self.assertEqual(mlx[0]["bank"], gg[0]["bank"])
        self.assertNotIn("--runtime", self.argvs()[0])

    def test_linux_defaults_to_llama_cpp(self):
        with mock.patch.object(B.sys, "platform", "linux"):
            rows = self.bench("skill-select")
        self.assertEqual([(r["model"], r["machine"]) for r in rows], [("Kev-0.8B-GGUF", "pi5-16gb")])
        argv = self.argvs()[0]
        self.assertEqual(argv[argv.index("--kind") + 1], "systemone")
        self.assertNotIn("--gguf", argv)                              # the Kev entries name no files

    def test_asr_is_skipped_and_logged(self):
        rows = self.bench("asr", "--runtime", "llama_cpp")
        self.assertEqual(rows, [])
        self.assertEqual(self.argvs(), [])
        self.assertTrue(any("asr" in m and "whisper.cpp isn't stashed yet" in m for m in self.logs), self.logs)

    def test_named_gguf_model_runs_on_llama_cpp_and_a_failed_load_keeps_its_runtime(self):
        with mock.patch.dict(os.environ, {"FAKE_LOAD_FAIL": "1"}):
            rows = self.bench("skill-select", "--model", "models/gguf/Kev-0.8B-GGUF")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["runtime"], rows[0]["model_path"]), ("llama_cpp_systemone", "models/gguf/Kev-0.8B-GGUF"))
        self.assertTrue(rows[0]["error"])

    def test_nothing_fits(self):
        rows = self.bench("rag-notes", "--runtime", "llama_cpp", ram=3000)
        self.assertEqual(rows, [])
        self.assertTrue(any("no suitable GGUF twin" in m for m in self.logs))


if __name__ == "__main__":
    unittest.main()
