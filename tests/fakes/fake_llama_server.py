#!/usr/bin/env python3
"""Stand-in for llama-server in tests (set LLAMA_SERVER to this file): no model, same HTTP surface the bench uses.

  GET  /health                 503 ("loading") for the first FAKE_LLAMA_LOADING polls (default 2), then 200
  POST /v1/chat/completions    streams FAKE_LLAMA_TEXT (default "Final answer: email") as SSE chunks, a timings chunk, [DONE]
  POST /v1/systemone           noul 0.9 for the first question and 0.1 for the rest; choice/score put 0.8 on option 0
FAKE_LLAMA_LOG gets one JSON line per start ({"pid", "argv"}), per request ({"path", "body"}) and per exit.
FAKE_LLAMA_FAIL=1 exits at once with a load error, the way a bad GGUF does.
"""
import argparse, json, os, signal, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ap = argparse.ArgumentParser()
ap.add_argument("-m"); ap.add_argument("--port", type=int); ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--mmproj")
a, _ = ap.parse_known_args()
LOG = os.environ.get("FAKE_LLAMA_LOG")


def note(**kw):
    if LOG:
        with open(LOG, "a") as f:
            f.write(json.dumps({"pid": os.getpid(), "t": time.time(), **kw}) + "\n")


note(ev="start", argv=sys.argv[1:])
if os.environ.get("FAKE_LLAMA_FAIL"):
    print("llama_model_load: error loading model: invalid magic", flush=True)
    note(ev="exit"); sys.exit(1)
loading = [int(os.environ.get("FAKE_LLAMA_LOADING", "2"))]


class H(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

    def do_GET(self):
        if self.path != "/health":
            return self._json(404, {"error": "not found"})
        if loading[0] > 0:
            loading[0] -= 1
            return self._json(503, {"error": {"code": 503, "message": "Loading model"}})
        self._json(200, {"status": "ok"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        note(ev="request", path=self.path, body=body)
        if self.path == "/v1/systemone":
            ans = {}
            for i, (qid, q) in enumerate(body["questions"].items()):
                if q["type"] == "noul":
                    ans[qid] = {"type": "noul", "noul": 0.9 if i == 0 else 0.1}
                else:
                    opts = [str(j) for j in range(len(q["criteria"]))] if q["type"] == "score" else list(q["criteria"])
                    rest = 0.2 / max(1, len(opts) - 1)
                    ans[qid] = {"type": q["type"], "probabilities": {o: 0.8 if j == 0 else rest for j, o in enumerate(opts)}}
            return self._json(200, {"model": a.m, "answers": ans, "usage": {"input_tokens": 10, "output_tokens": 0}})
        if self.path != "/v1/chat/completions":
            return self._json(404, {"error": "not found"})
        text = os.environ.get("FAKE_LLAMA_TEXT", "Final answer: email")
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        pieces = [text[i:i + 4] for i in range(0, len(text), 4)][: body.get("max_tokens", 64)]
        for p in pieces:
            self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': p}}]})}\n\n".encode()); self.wfile.flush()
            time.sleep(0.002)
        last = {"choices": [{"delta": {}, "finish_reason": "stop"}], "timings": {"predicted_n": len(pieces), "predicted_per_second": 77.5}}
        self.wfile.write(f"data: {json.dumps(last)}\n\ndata: [DONE]\n\n".encode())


srv = ThreadingHTTPServer((a.host, a.port), H)
signal.signal(signal.SIGTERM, lambda *_: (note(ev="exit"), os._exit(0)))
srv.serve_forever()
