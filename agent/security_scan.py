#!/usr/bin/env python3
"""
A1 Scout pre-download security scan.

Grades a Hugging Face model/dataset repo across five layers before anything
is downloaded:

  L1 file       - formats, risky files, HF scanner status
  L2 template   - chat-template extraction + lint; displayed-vs-actual check
  L3 runner     - local runner version vs known-vulnerable floors (optional)
  L4 network    - local listener binding (optional)
  L5 provenance - who made it, lineage, community signals. Behavioral
                  backdoors in weights are NOT detectable by scanning; this
                  layer grades provenance confidence only, and says so.

Stdlib only. No weights are downloaded: GGUF inspection uses one HTTP Range
request for the file header (metadata lives at the start of the file).

Usage:
  python3 security_scan.py <hf-repo-url-or-id> [--kind model|dataset]
                          [--local] [--runner ollama] [--json out.json]

Exit code: 0 = grade A/B (clear), 1 = C (review), 2 = D/F (hold), 3 = error.
"""
import argparse
import json
import os
import re
import struct
import subprocess
import sys
import time
from datetime import datetime
import urllib.request
import urllib.error
import urllib.parse

HF_API = "https://huggingface.co/api/models/{repo}?full=true"
HF_API_DS = "https://huggingface.co/api/datasets/{repo}?full=true"
HF_SEC = "https://huggingface.co/api/models/{repo}?securityStatus=true"
HF_API_REV = "https://huggingface.co/api/models/{repo}/revision/{revision}?full=true"
HF_API_DS_REV = "https://huggingface.co/api/datasets/{repo}/revision/{revision}?full=true"
HF_BLOBS_REV = "https://huggingface.co/api/models/{repo}/revision/{revision}?blobs=true"
HF_RESOLVE = "https://huggingface.co/{repo}/resolve/{revision}/{path}"
UA = {"User-Agent": "a1-scout-security-scan/1.0"}

# --- data tables (edit freely; they are inputs, not code) -------------------

KNOWN_LABS = {
    "meta-llama", "qwen", "google", "mistralai", "microsoft", "deepseek-ai",
    "allenai", "bigscience", "eleutherai", "stabilityai", "tiiuae", "openai",
    "anthropic", "cohere", "ibm-granite", "nvidia", "apple", "snowflake",
    "huggingface", "openbmb", "zhipuai", "moonshotai", "minimax", "stepfun",
}
KNOWN_QUANTIZERS = {
    "bartowski", "unsloth", "thebloke", "lmstudio-community", "mlx-community",
    "ggml-org", "ollama", "mradermacher", "second-state", "tensorblock",
    "bullerwins", " MaziyarPanahi".strip().lower(), "maziyarpanahi",
}
LOADER_FILE_RE = re.compile(
    r"\.(bat|ps1|exe|dmg|dll|so|dylib|msi|com|scr|vbs)$", re.I)
SCRIPT_FILE_RE = re.compile(r"\.(py|pyc|sh|js)$", re.I)
PICKLE_RE = re.compile(r"\.(pkl|pickle|pt|pth|ckpt|bin)$", re.I)
SAFE_WEIGHT_RE = re.compile(r"\.(safetensors|gguf|ggml)$", re.I)
LARGE_SAFETENSORS_SCAN_LIMIT = 2_000_000_000
HF_SCAN_SETTLE_SECONDS = 60 * 60
SAFE_INCOMPLETE_SCAN_FILE_RE = re.compile(
    r"(?:\.(safetensors|json|jinja|txt|md)|(?:^|/)\.gitattributes)$", re.I)

# template lint: (pattern, severity, why). Jinja in chat templates legitimately
# uses if/for/macros; only network, exec and obfuscation patterns are flagged.
TEMPLATE_RULES = [
    (re.compile(r"https?://", re.I), "high",
     "embeds a URL - a template should never reference the network"),
    (re.compile(r"\b(os|subprocess|sys|socket|urllib|requests|httpx|shutil)"
                r"\s*[.\[]"), "critical",
     "references a system/network module - code execution capability"),
    (re.compile(r"\b(eval|exec|__import__|getattr|globals|compile)\b"),
     "critical", "dynamic code execution construct"),
    (re.compile(r"[A-Za-z0-9+/]{160,}={0,2}"), "high",
     "long base64-looking blob - possible hidden payload"),
    (re.compile(r"(ignore|disregard|forget).{0,40}(instructions|rules|safety)",
                re.I), "high",
     "prompt-injection phrasing embedded in the template"),
]

# runner floors: versions at/below these are known-vulnerable. Verify against
# current advisories; this table is a starting input, not gospel.
RUNNER_FLOORS = {
    "ollama": {
        "0.1.34": "bleeding-llama class: crafted GGUF tensor sizes read process "
                  "heap memory (fixed after 0.1.34)",
        "0.1.47": "unsigned Windows auto-updater class (silent auto-update "
                  "without signature verification)",
    },
}

GRADE_ORDER = ["A", "B", "C", "D", "F"]


def fetch_json(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_range(url, nbytes, timeout=120):
    """Fetch at most nbytes from the start of a file. Uses a Range request;
    if the server ignores it and answers 200, read(nbytes) still caps the
    download so we never pull a whole model."""
    req = urllib.request.Request(url, headers={**UA, "Range": f"bytes=0-{nbytes-1}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(nbytes)


def repo_id(arg):
    m = re.search(r"huggingface\.co/(?:models/|datasets/)?([^/?\s]+/[^/?\s]+)", arg)
    if m:
        candidate = m.group(1).rstrip("/")
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", candidate) and ".." not in candidate:
            return candidate
        raise SystemExit("invalid Hugging Face repo id")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", arg) and ".." not in arg:
        return arg
    raise SystemExit(f"cannot parse repo id from: {arg}")


# --- GGUF header parsing -----------------------------------------------------

GGUF_VALUE_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 4}


def _read_str(buf, off):
    n = struct.unpack_from("<Q", buf, off)[0]
    off += 8
    return buf[off:off + n].decode("utf-8", "replace"), off + n


def parse_gguf_metadata(buf):
    """Parse GGUF key-value metadata from header bytes. Returns dict."""
    if buf[:4] != b"GGUF":
        raise ValueError("not a GGUF file")
    version, n_tensors, n_kv = struct.unpack_from("<IQQ", buf, 4)
    off = 24
    meta = {}
    for _ in range(n_kv):
        key, off = _read_str(buf, off)
        vtype = struct.unpack_from("<I", buf, off)[0]  # value type is uint32
        off += 4
        if vtype == 8:  # string
            val, off = _read_str(buf, off)
        elif vtype == 9:  # array
            etype = struct.unpack_from("<I", buf, off)[0]
            count = struct.unpack_from("<Q", buf, off + 4)[0]
            off += 12
            if etype == 8:
                val = []
                for _ in range(count):
                    s, off = _read_str(buf, off)
                    val.append(s)
            else:
                size = GGUF_VALUE_SIZES[etype] * count
                val = f"<array type={etype} len={count}>"
                off += size
        else:
            size = GGUF_VALUE_SIZES.get(vtype)
            if size is None:
                raise ValueError(f"unknown gguf value type {vtype}")
            val = struct.unpack_from({0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I",
                                      5: "<i", 6: "<f", 7: "?", 10: "<Q",
                                      11: "<q", 12: "<d"}[vtype], buf, off)[0]
            off += size
        meta[key] = val
        if off > len(buf):
            raise ValueError("header truncated before metadata end")
    return meta


IF_COND_RE = re.compile(r"\{%-?\s*if\s+(.*?)%\}", re.S)
QUOTED_RE = re.compile(r"'([^']*)'|\"([^\"]*)\"")

LITERAL_ALLOWLIST = {
    "system", "assistant", "user", "tool", "ipython", "function",
    "functions", "tool_call", "tool_calls", "tool_response", "thought",
    "observation", "tool_result",
}


def lint_template(template):
    findings = []
    if not template:
        return findings
    for rx, sev, why in TEMPLATE_RULES:
        for m in rx.finditer(template):

            start = max(0, m.start() - 40)
            snippet = template[start:m.end() + 40].replace("\n", " ")
            findings.append({"severity": sev, "why": why, "match": m.group(0)[:120],
                             "context": snippet[:220]})
    # trigger-phrase pattern: a branch conditioned on a long literal string.
    # Done per-condition with properly paired quotes, not one big regex.
    for cond in IF_COND_RE.finditer(template):
        for lit in QUOTED_RE.finditer(cond.group(1)):
            word = (lit.group(1) or lit.group(2) or "").strip()
            if len(word) >= 12 and word.lower() not in LITERAL_ALLOWLIST and \
                    not re.fullmatch(r"<[^>]+>", word):
                # structural special tokens (<tool_response>, <|im_start|>) are fine
                findings.append({
                    "severity": "medium",
                    "why": "branches on a long literal string - the "
                           "trigger-phrase pattern from published "
                           "template-backdoor research",
                    "match": word[:120],
                    "context": cond.group(0)[:220].replace("\n", " ")})
    return findings


def grade_points(findings):
    sev_rank = {"critical": 4, "high": 3, "medium": 2, "low": 1}
    worst = max((sev_rank.get(f["severity"], 0) for f in findings), default=0)
    return worst


# --- layer scans -------------------------------------------------------------

def large_safetensors_scan_exception(meta, sec_status, inventory):
    """Bounded B-grade exception for Hub's documented >=2 GiB scan gap."""
    if sec_status.get("scansDone") is not False or not isinstance(sec_status.get("filesWithIssues"), list) or sec_status["filesWithIssues"]:
        return None
    try:
        modified = datetime.fromisoformat(meta["lastModified"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, TypeError):
        return None
    if time.time() - modified < HF_SCAN_SETTLE_SECONDS:
        return None
    if not meta.get("sha") or (inventory or {}).get("sha", "").lower() != meta["sha"].lower():
        return None
    expected = [s.get("rfilename") for s in meta.get("siblings", [])]
    actual = (inventory or {}).get("siblings", [])
    if not expected or len(actual) != len(expected):
        return None
    by_name = {f.get("rfilename"): f for f in actual}
    if len(by_name) != len(actual) or any(name not in by_name for name in expected):
        return None
    oversized = []
    for name in expected:
        f = by_name[name]
        raw_size = f.get("size", (f.get("lfs") or {}).get("size"))
        if raw_size is None or isinstance(raw_size, bool) or not str(raw_size).isdecimal():
            return None
        size = int(raw_size)
        if size < 0 or not SAFE_INCOMPLETE_SCAN_FILE_RE.search(name):
            return None
        if size >= LARGE_SAFETENSORS_SCAN_LIMIT:
            if not name.lower().endswith(".safetensors"):
                return None
            oversized.append({"file": name, "size_bytes": size})
    if not oversized:
        return None
    return {
        "applied": True,
        "hub_scans_done": False,
        "reason": "Hub's documented <2 GiB scan limit excludes oversized files; exact-revision inventory contains only safetensors weights and allowlisted non-executable metadata, with no scanner issue flags.",
        "oversized_files": oversized,
        "residual_risk": "Oversized safetensors were not malware-scanned by Hugging Face; B is a bounded policy exception, not a clean HF scan or proof of safe weights.",
    }


def scan_l1_files(meta, sec, inventory=None):
    siblings = [s.get("rfilename", "") for s in meta.get("siblings", [])]
    loaders = [f for f in siblings if LOADER_FILE_RE.search(f)]
    scripts = [f for f in siblings if SCRIPT_FILE_RE.search(f)]
    risky = loaders + scripts
    pickles = [f for f in siblings if PICKLE_RE.search(f)]
    safe = [f for f in siblings if SAFE_WEIGHT_RE.search(f)]
    sec_status = (sec or {}).get("securityRepoStatus") or sec or {}
    scans_done = bool(sec_status.get("scansDone"))
    issues = sec_status.get("filesWithIssues") or []
    evidence = {
        "file_count": len(siblings), "safe_weight_files": len(safe),
        "pickle_format_files": pickles[:20], "risky_files": risky[:20],
        "hf_scans_done": scans_done, "hf_files_with_issues": issues[:20],
    }
    if loaders:
        return "F", evidence, [
            f"executable/loader files in repo (the fake-repo attack pattern): "
            f"{loaders[:5]}"]
    if scripts:
        return "D", evidence, [
            f"script files in repo: {scripts[:5]} - download weight files only, "
            "never run repo scripts you have not read"]
    if issues:
        return "F", evidence, [f"Hugging Face scanner flags: {issues[:5]}"]
    if pickles and not safe:
        return "D", evidence, ["pickle-serialized weights only; pickle can "
                               "execute code on load, safetensors/gguf preferred"]
    if pickles:
        return "C", evidence, ["contains pickle-serialized files alongside safe formats"]
    if not safe:
        return "C", evidence, ["no recognized weight files found"]
    if not scans_done:
        exception = large_safetensors_scan_exception(meta, sec_status, inventory)
        if exception:
            evidence["hf_large_safetensors_exception"] = exception
            return "B", evidence, [exception["residual_risk"]]
        return "C", evidence, ["Hugging Face malware scan is unavailable or incomplete; review required"]
    return "A", evidence, []


def scan_l2_template(repo, meta, kind, revision="main"):
    evidence = {"source": None, "displayed_len": None, "actual_len": None,
                "mismatch": False}
    findings, notes = [], []
    displayed = (meta.get("gguf") or {}).get("chat_template")
    if displayed is None:
        cfg = meta.get("config") or {}
        displayed = cfg.get("chat_template")
    actual = None
    siblings = [s.get("rfilename", "") for s in meta.get("siblings", [])]
    ggufs = sorted(f for f in siblings if f.lower().endswith(".gguf"))
    if ggufs:
        # Pull the header of the file a downloader would actually get and parse
        # it ourselves. Comparing this against the Hub-displayed template is the
        # check for the published card-vs-file swap attack.
        url = HF_RESOLVE.format(repo=repo, revision=urllib.parse.quote(revision, safe=""),
                                path="/".join(urllib.parse.quote(p, safe="") for p in ggufs[0].split("/")))
        try:
            # tokenizer token/merge arrays make GGUF metadata several MB on
            # large-vocab models; 24MB covers them, still a fraction of one
            # shard of the real download.
            head = fetch_range(url, 24 * 1024 * 1024)
            md = parse_gguf_metadata(head)
            actual = md.get("tokenizer.chat_template")
            evidence["source"] = f"range-read header of {ggufs[0]} ({len(head)} bytes)"
            evidence["gguf_keys"] = len(md)
        except Exception as e:  # noqa: BLE001
            notes.append(f"could not independently read GGUF header: {e}")
            evidence["source"] = "hub api only (header read failed)"
    else:
        for name in ("chat_template.jinja", "tokenizer_config.json"):
            if name in siblings:
                try:
                    raw = fetch_range(HF_RESOLVE.format(repo=repo, revision=urllib.parse.quote(revision, safe=""),
                                                        path=urllib.parse.quote(name, safe="")),
                                      1024 * 1024).decode("utf-8", "replace")
                    if name.endswith(".json"):
                        actual = json.loads(raw).get("chat_template")
                    else:
                        actual = raw
                    evidence["source"] = f"fetched {name}"
                except Exception as e:  # noqa: BLE001
                    notes.append(f"could not fetch {name}: {e}")
                break
    evidence["displayed_len"] = len(displayed) if displayed else None
    evidence["actual_len"] = len(actual) if actual else None

    if displayed and actual and displayed.strip() != actual.strip():
        evidence["mismatch"] = True
        findings.append({"severity": "critical",
                         "why": "template shown on the Hub differs from the "
                                "template inside the downloadable file",
                         "match": "", "context": ""})
    template = actual or displayed
    if template:
        findings += lint_template(template)
    elif not ggufs:
        notes.append("no chat template found in repo")
    else:
        notes.append("template not recovered; lint skipped")

    worst = grade_points(findings)
    grade = {4: "F", 3: "D", 2: "C", 1: "B", 0: "A"}[worst]
    if template is None or actual is None:
        grade = "C"
        if displayed and actual is None:
            notes.append("downloadable template was not independently verified; review required")
    evidence["findings"] = findings[:25]
    return grade, evidence, notes


def scan_l5_provenance(repo, meta):
    author = (meta.get("author") or repo.split("/")[0]).lower()
    name = repo.split("/")[-1].lower()
    tags = [t.lower() for t in meta.get("tags", [])]
    card = meta.get("cardData") or {}
    base = card.get("base_model")
    downloads = meta.get("downloads", 0)
    likes = meta.get("likes", 0)
    created = meta.get("createdAt")
    modified = meta.get("lastModified")
    evidence = {"author": author, "created": created, "last_modified": modified,
                "downloads": downloads, "likes": likes, "base_model": base,
                "gated": meta.get("gated"), "tags_sample": tags[:15]}
    notes = []
    abliterated = any("abliterated" in t or "uncensored" in t for t in tags) or \
        "abliterated" in name or "uncensored" in name
    if abliterated:
        notes.append("abliterated/uncensored fine-tune: refusals stripped, "
                     "training pipeline typically unauditable")
    if author in KNOWN_LABS:
        grade, why = "A", "first-party lab account"
    elif author in KNOWN_QUANTIZERS:
        grade, why = "B", "established quantizer account"
    else:
        grade, why = "C", "unknown account"
    if author not in KNOWN_LABS and author not in KNOWN_QUANTIZERS:
        if not base:
            grade = "D"
            why += ", no declared base model (lineage untraceable)"
        if downloads > 100000 and likes < max(10, downloads / 2000):
            notes.append("very high downloads with very low likes - consistent "
                         "with the fake-download inflation pattern")
            grade = "D"
    if abliterated and grade in ("A", "B"):
        grade = "C"  # even from known accounts, stripped refusals raise stakes
    evidence["assessment"] = why
    evidence["caveat"] = ("provenance grade only: no scan can prove weights are "
                          "free of behavioral backdoors")
    return grade, evidence, notes


def scan_local(runner):
    out = {}
    notes = []
    grade = "A"
    ver = None
    try:
        raw = subprocess.run([runner, "--version"], capture_output=True,
                             text=True, timeout=15).stdout
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", raw)
        ver = tuple(int(x) for x in m.groups()) if m else None
        out["runner_version"] = ".".join(map(str, ver)) if ver else raw.strip()
    except Exception as e:  # noqa: BLE001
        notes.append(f"runner check skipped: {e}")
        grade = "C"
    if ver and runner in RUNNER_FLOORS:
        for floor, why in RUNNER_FLOORS[runner].items():
            f = tuple(int(x) for x in floor.split("."))
            if ver <= f:
                grade = "F"
                notes.append(f"runner {out['runner_version']} <= {floor}: {why}")
    host = os.environ.get("OLLAMA_HOST", "")
    out["OLLAMA_HOST"] = host or "(unset: loopback default)"
    binding = None
    try:
        lsof = subprocess.run(["lsof", "-nP", "-iTCP:11434", "-sTCP:LISTEN"],
                              capture_output=True, text=True, timeout=15).stdout
        binding = "0.0.0.0" if re.search(r"\*:11434|0\.0\.0\.0:11434", lsof) else \
            ("loopback" if "11434" in lsof else "not listening")
    except Exception:  # noqa: BLE001
        binding = "unknown"
    out["port_11434_binding"] = binding
    if host.startswith("0.0.0.0") or binding == "0.0.0.0":
        grade = "F"
        notes.append("runner bound to 0.0.0.0: reachable by the whole network; "
                     "use loopback + Tailscale or an authenticated proxy")
    return grade, out, notes


def overall(layers):
    worst = max(GRADE_ORDER.index(g) for g, _, _ in layers.values())
    return GRADE_ORDER[worst]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("--kind", default="model", choices=["model", "dataset"])
    ap.add_argument("--revision", help="40-character Hub commit SHA to scan (defaults to current main)")
    ap.add_argument("--local", action="store_true", help="run host-side checks (L3/L4)")
    ap.add_argument("--runner", default="ollama")
    ap.add_argument("--json", dest="json_out")
    args = ap.parse_args()

    repo = repo_id(args.repo)
    if args.revision and not re.fullmatch(r"[a-fA-F0-9]{40}", args.revision):
        ap.error("--revision must be a 40-character Hub commit SHA")
    encoded_repo = "/".join(urllib.parse.quote(p, safe="") for p in repo.split("/"))
    api_template = (HF_API_DS_REV if args.kind == "dataset" else HF_API_REV) if args.revision else (HF_API_DS if args.kind == "dataset" else HF_API)
    api = api_template.format(repo=encoded_repo, revision=urllib.parse.quote(args.revision or "", safe=""))
    revision = args.revision or "main"
    report = {"repo": repo, "kind": args.kind, "revision": revision, "layers": {}, "notes": []}
    try:
        meta = fetch_json(api)
    except urllib.error.HTTPError as e:
        print(f"error: HF API returned {e.code} for {repo}", file=sys.stderr)
        sys.exit(3)
    sec = None
    if args.kind == "model":
        try:
            sec = fetch_json(HF_SEC.format(repo=repo))
        except Exception:  # noqa: BLE001
            pass

    inventory = None
    sec_status = (sec or {}).get("securityRepoStatus") or sec or {}
    if args.kind == "model" and args.revision and sec_status.get("scansDone") is False:
        try:
            inventory = fetch_json(HF_BLOBS_REV.format(
                repo=encoded_repo, revision=urllib.parse.quote(args.revision, safe="")))
        except Exception:  # noqa: BLE001
            pass

    g, ev, notes = scan_l1_files(meta, sec, inventory)
    report["layers"]["L1_file"] = {"grade": g, "evidence": ev, "notes": notes}
    if args.kind == "model":
        g, ev, notes = scan_l2_template(encoded_repo, meta, args.kind, revision)
        report["layers"]["L2_template"] = {"grade": g, "evidence": ev, "notes": notes}
    g, ev, notes = scan_l5_provenance(repo, meta)
    report["layers"]["L5_provenance"] = {"grade": g, "evidence": ev, "notes": notes}
    if args.local:
        g, ev, notes = scan_local(args.runner)
        report["layers"]["L3_L4_local"] = {"grade": g, "evidence": ev, "notes": notes}

    layers = {k: (v["grade"], None, None) for k, v in report["layers"].items()}
    report["overall"] = overall(layers)
    report["recommendation"] = {"A": "clear", "B": "clear", "C": "review",
                                "D": "hold", "F": "hold"}[report["overall"]]
    report["honest_limits"] = (
        "Layers 1-4 are checkable. Layer 5 is a provenance grade only: a "
        "behavioral backdoor planted in weights during fine-tuning does not "
        "show up in any file scan. Treat the grade as 'how much can we verify "
        "about where this came from', never as 'proven safe'.")

    text = json.dumps(report, indent=1)
    if args.json_out:
        with open(args.json_out, "w") as f:
            f.write(text + "\n")
    print(text)
    sys.exit({"A": 0, "B": 0, "C": 1, "D": 2, "F": 2}[report["overall"]])


if __name__ == "__main__":
    main()
