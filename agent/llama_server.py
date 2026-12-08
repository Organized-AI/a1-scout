"""llama-server for the A1 Bench runners: start one, wait for /health, talk to it, always stop it. Standard library only,
so the llama.cpp runners need no venv (the Pi 5 has no MLX).

    with LlamaServer(gguf, mmproj=None, decision=False) as srv:
        text, ttft_ms, tok_s, latency_ms = srv.chat(prompt, max_tokens)
        body = srv.systemone({"state": ..., "questions": ...})

The binary is $LLAMA_SERVER, else ~/.nvme-stash/bin/llama-server (built by build-llama-server.sh from the stash's
llama.cpp-systemone copy, which also serves POST /v1/systemone for decision models). It listens on 127.0.0.1 only, on
a free port. A watchdog process stops it if the runner itself is killed (bench.py kills a runner that overruns its
timeout with SIGKILL, which no handler in the runner can catch).
"""
import json, os, re, signal, socket, subprocess, sys, threading, time, urllib.error, urllib.request
from pathlib import Path

DEFAULT_BIN = Path.home() / ".nvme-stash" / "bin" / "llama-server"


def kill_group(pid, wait_s=20):
    """Stop a llama-server process group left behind by a killed runner, and wait until it is gone, so the next model
    never loads beside it. Returns True when nothing is left."""
    def gone():
        try:
            os.killpg(pid, 0)
            return False
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
    if gone():
        return True
    for sig, secs in ((signal.SIGTERM, wait_s / 2), (signal.SIGKILL, wait_s / 2)):
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        end = time.monotonic() + secs
        while time.monotonic() < end:
            if gone():
                return True
            time.sleep(0.1)
    return gone()


def server_bin(env=None):
    env = os.environ if env is None else env
    return env.get("LLAMA_SERVER") or str(DEFAULT_BIN)


def _size(p):
    try:
        return p.stat().st_size
    except OSError:                                 # vanished or a dangling link: a download in progress
        return -1


def gguf_files(folder: Path, names=None):
    """(model gguf, mmproj gguf or None) in a GGUF folder. `names` (the map's "files") picks the files when the folder
    holds several quantizations; otherwise the largest non-mmproj .gguf. Split models (-00001-of-0000N) load from their
    first part. Only plain files directly in the folder count: a name with a path in it is ignored."""
    folder = Path(folder)
    def ok(p):
        try:
            return p.is_file() and not p.name.startswith("._")
        except OSError:
            return False
    every = sorted(p for p in folder.glob("*.gguf") if ok(p))
    mmproj = [p for p in every if "mmproj" in p.name.lower()]
    models = [p for p in every if p not in mmproj]
    if names:
        named = [folder / n for n in names if n and n == Path(n).name]
        models = [p for p in named if "mmproj" not in p.name.lower() and ok(p)]
        mmproj = [p for p in named if "mmproj" in p.name.lower() and ok(p)] or mmproj
    models = [p for p in models if not _later_split(p.name) and _size(p) >= 0]
    if not models:
        return None, None
    model = models[0] if names else max(models, key=_size)
    # prefer the f16 projector, then whatever is there
    mm = sorted(mmproj, key=lambda p: (not re.search(r"(^|[-_.])f16([-_.]|$)", p.name.lower()), p.name))[0] if mmproj else None
    return model, mm


def gguf_size(model, mmproj=None):
    """Bytes the server loads: every part of a split model plus the projector. -1 if a part is missing."""
    parts = [model]
    m = re.search(r"^(.*)-00001-of-(\d{5})\.gguf$", model.name)
    if m:
        parts = [model.with_name(f"{m.group(1)}-{i:05d}-of-{m.group(2)}.gguf") for i in range(1, int(m.group(2)) + 1)]
    sizes = [_size(p) for p in parts + ([mmproj] if mmproj else [])]
    return -1 if min(sizes) < 0 else sum(sizes)


def _later_split(name):
    m = re.search(r"-(\d{5})-of-(\d{5})\.gguf$", name)
    return bool(m) and int(m.group(1)) > 1


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def parse_sse(lines):
    """OpenAI-style server-sent events -> one dict per `data:` line, stopping at [DONE]. Comments, blank lines and
    lines that are not JSON are skipped."""
    for raw in lines:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            yield json.loads(data)
        except ValueError:
            continue


def collect_stream(chunks, t0, clock=time.perf_counter):
    """Fold /v1/chat/completions stream chunks into (text, ttft_ms, tok_s, latency_ms), measured like the MLX path:
    ttft is the wall time to the first generated token, tok_s the decode rate. llama-server reports the decode rate
    in its last chunk's timings (predicted_per_second); without it, tokens after the first over the time they took."""
    text, ttft, t_first, n_tok, timings = "", None, None, 0, None
    for ch in chunks:
        if ch.get("error"):
            raise RuntimeError(f"llama-server: {ch['error'].get('message', ch['error']) if isinstance(ch['error'], dict) else ch['error']}")
        if ch.get("timings"):
            timings = ch["timings"]
        for c in ch.get("choices") or []:
            d = c.get("delta") or {}
            piece = (d.get("content") or "") + (d.get("reasoning_content") or "")
            if piece:
                if ttft is None:
                    t_first = clock()
                    ttft = (t_first - t0) * 1000
                text += d.get("content") or ""
                n_tok += 1
    end = clock()
    tps = (timings or {}).get("predicted_per_second")
    if not tps and n_tok > 1 and t_first is not None and end > t_first:
        tps = (n_tok - 1) / (end - t_first)
    return text, ttft, tps, (end - t0) * 1000


def server_args(binary, gguf, port, mmproj=None, decision=False, env=None):
    env = os.environ if env is None else env
    ctx = env.get("BENCH_LLAMA_CTX", "8192")
    slots = env.get("BENCH_LLAMA_SLOTS", "4" if decision else "1")   # systemone shares a request's prompt across slots
    args = [binary, "-m", str(gguf), "--host", "127.0.0.1", "--port", str(port), "-c", ctx, "-np", slots,
            "--no-webui", "--offline", "--seed", "0"]
    if env.get("BENCH_LLAMA_NGL"):
        args += ["-ngl", env["BENCH_LLAMA_NGL"]]
    if env.get("BENCH_LLAMA_THREADS"):
        args += ["-t", env["BENCH_LLAMA_THREADS"]]
    if mmproj:
        args += ["--mmproj", str(mmproj)]
    if decision:
        args += ["-kvu"]          # one KV pool for all slots: Clef puts every question of a request in one prompt
    else:
        args += ["--jinja"]
    return args


WATCHDOG = r"""
import os, signal, sys, time
parent, child = int(sys.argv[1]), int(sys.argv[2])
def alive(p):
    try:
        os.kill(p, 0); return True
    except OSError:
        return False
while alive(parent) and alive(child):
    time.sleep(0.5)
if alive(child):
    try:
        os.killpg(child, signal.SIGTERM); time.sleep(5); os.killpg(child, signal.SIGKILL)
    except OSError:
        pass
"""


class LlamaServer:
    def __init__(self, gguf, mmproj=None, decision=False, env=None, health_timeout=None):
        self.env = dict(os.environ if env is None else env)
        self.gguf, self.mmproj, self.decision = Path(gguf), mmproj, decision
        self.health_timeout = float(health_timeout or self.env.get("BENCH_LLAMA_HEALTH_S", "600"))
        self.proc = self.watchdog = None
        self.port = None
        self.log_tail = []

    # ------------------------------------------------------------ lifecycle

    def start(self, on_spawn=None):
        """Spawn, report the pid to on_spawn (the runner tells bench.py, which cleans up after a killed runner), wait
        for /health."""
        binary = server_bin(self.env)
        if not os.access(binary, os.X_OK):
            raise RuntimeError(f"no llama-server at {binary} (agent/build-llama-server.sh builds it)")
        self.port = free_port()
        args = server_args(binary, self.gguf, self.port, self.mmproj, self.decision, self.env)
        env = dict(self.env, HF_HUB_OFFLINE="1", LLAMA_OFFLINE="1")
        # its own process group, so stop() takes down anything it spawned; its output goes to a pipe we drain
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     env=env, start_new_session=True)
        threading.Thread(target=self._drain, daemon=True).start()
        self.watchdog = subprocess.Popen([sys.executable, "-c", WATCHDOG, str(os.getpid()), str(self.proc.pid)],
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         start_new_session=True)
        if on_spawn:
            on_spawn(self.proc.pid)
        self._wait_healthy()
        return self

    def _drain(self):
        for line in self.proc.stdout:
            self.log_tail.append(line.decode("utf-8", "replace").rstrip())
            del self.log_tail[:-40]

    def _wait_healthy(self):
        deadline = time.monotonic() + self.health_timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"llama-server exited {self.proc.returncode}: " + " | ".join(self._why()))
            try:
                with urllib.request.urlopen(self.url("/health"), timeout=5) as r:
                    if r.status == 200 and json.loads(r.read() or b"{}").get("status", "ok") == "ok":
                        return
            except urllib.error.HTTPError as e:
                if e.code != 503:                 # 503 = still loading the model
                    raise RuntimeError(f"llama-server /health: HTTP {e.code}")
            except (urllib.error.URLError, OSError, ValueError):
                pass
            time.sleep(0.25)
        raise RuntimeError(f"llama-server not healthy after {self.health_timeout:.0f}s: " + " | ".join(self._why()))

    def _why(self):
        time.sleep(0.2)
        lines = [l for l in self.log_tail if l.strip()]
        errs = [l for l in lines if any(w in l.lower() for w in ("error", "failed", "invalid", "unknown"))]
        return (errs or lines)[-3:]

    def stop(self):
        """Never raises: a server stuck past SIGKILL is left to the watchdog rather than failing a finished run."""
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                    self.proc.wait(timeout=10)
                except (OSError, subprocess.TimeoutExpired):
                    return
        if self.watchdog and self.watchdog.poll() is None:
            try:
                self.watchdog.kill()
                self.watchdog.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    # ------------------------------------------------------------ requests

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def _post(self, path, body, timeout=900):
        req = urllib.request.Request(self.url(path), data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(f"{path}: HTTP {e.code} {detail}") from None

    def chat(self, prompt, max_tokens):
        """One prompt as one user turn, greedy, thinking off where the template allows it (as on the MLX path)."""
        body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens, "temperature": 0.0,
                "top_k": 1, "seed": 0, "stream": True, "cache_prompt": False,
                "chat_template_kwargs": {"enable_thinking": False}}
        t0 = time.perf_counter()
        with self._post("/v1/chat/completions", body) as r:
            return collect_stream(parse_sse(r), t0)

    def systemone(self, req):
        with self._post("/v1/systemone", req) as r:
            return json.loads(r.read())
