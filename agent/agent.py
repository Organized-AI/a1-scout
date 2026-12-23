#!/usr/bin/env python3
"""a1-scout Mac agent.

Fires when any volume mounts (launchd StartOnMount) and once a week on a timer.
When the A1 drive (matched by volume UUID, not just name) is present it:
  1. sends the Organized-AI repo list and the stash inventory to the scout Worker,
  2. checks every stashed Hub item for a newer revision and downloads real updates beside the old copy
     (the old copy moves to stash/versions/<path>@<old sha>; nothing is overwritten or deleted),
  3. looks for newer releases in the same model families (Qwen3.8 -> Qwen3.9, same size and quant),
  4. runs a Hub scan for new complementary picks (on every mount; at most once an hour),
  5. downloads approved picks into /Volumes/A1/stash (never writes outside it; the only delete is an old version you ask for from the Drive map),
  6. rebuilds the drive catalog behind the map view, and
  7. shows a macOS notification with what changed.
When the A1 is not present on the weekly timer, it only reminds you to plug it in.

Usage: agent.py [mount|weekly|now|catalog|status|heartbeat|sessions [loop|now|all]|updates [--dry-run]|bench <suite|all> [--fresh] [--model PATH]]
`sessions` syncs this Mac's Claude and Codex session summaries to the dashboard (the heartbeat starts it every 15 minutes
once "Connect coding sessions" is on; see sync_sessions).
`bench` runs the A1 Bench task banks (tests/bench) against stash models, one model at a time (see bench.py).
"""
import fcntl, fnmatch, hashlib, json, os, re, shutil, subprocess, sys, threading, time, urllib.parse, urllib.request, zlib
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()
STATE_DIR = Path(os.environ.get("SCOUT_STATE_DIR", str(HOME / ".nvme-stash")))
ENV_FILE = STATE_DIR / "scout.env"
LOG = STATE_DIR / "scout.log"
STATE = STATE_DIR / "scout-state.json"
LOCK = STATE_DIR / "scout.lock"
PATH_EXTRA = f"{STATE_DIR}/venvs/hf/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"   # venvs/hf: the hf CLI on Macs without a global one


def load_env():
    env = {}
    for line in ENV_FILE.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"')
    env["_explicit"] = ",".join(env)
    env.setdefault("A1_MOUNT", "/Volumes/A1")
    env.setdefault("RUN_CAP_GB", "60")
    env.setdefault("FREE_FLOOR_GB", "150")
    env.setdefault("ORG", "Organized-AI")
    env.setdefault("AUTO_UPDATES", "on")        # download newer revisions of stashed items
    env.setdefault("AUTO_SUCCESSORS", "on")     # auto-approve like-for-like newer releases (same family, size, quant)
    env.setdefault("SCAN_MIN_HOURS", "1")       # scan on every mount, but not twice within this many hours
    env.setdefault("SETTLE_HOURS", "24")        # don't start an update until the repo has been quiet this long (mid-upload repos churn)
    return env


ENV = load_env()
# macOS finds the A1 at A1_MOUNT by its volume UUID (diskutil). Linux (a Raspberry Pi, say) has no diskutil and
# names the same exFAT volume by a short serial, so it finds the A1 by label (A1_LABEL, default A1) or by
# A1_UUID_LINUX through lsblk, wherever udisks mounted it (/media/<user>/A1).
LINUX = sys.platform.startswith("linux")


def lsblk_a1():
    """The A1's block device on Linux: {path, uuid, label, mount} or None."""
    try:
        r = subprocess.run(["lsblk", "-J", "-o", "PATH,LABEL,UUID,FSTYPE,MOUNTPOINT"], capture_output=True, text=True, timeout=20)
        devs, out = json.loads(r.stdout or "{}").get("blockdevices", []), []
        def walk(ds):
            for d in ds:
                out.append(d); walk(d.get("children") or [])
        walk(devs)
    except Exception:
        return None
    want_uuid, want_label = ENV.get("A1_UUID_LINUX"), ENV.get("A1_LABEL", "A1")
    for d in out:
        if (want_uuid and d.get("uuid") == want_uuid) or (not want_uuid and d.get("label") == want_label):
            return {"path": d.get("path"), "uuid": d.get("uuid"), "label": d.get("label"), "mount": d.get("mountpoint")}
    return None


if LINUX and ("A1_MOUNT" not in ENV.get("_explicit", "").split(",") or ENV["A1_MOUNT"].startswith("/Volumes/")):   # a Mac path copied over
    _dev = lsblk_a1()
    ENV["A1_MOUNT"] = (_dev or {}).get("mount") or ENV.get("A1_MOUNT_LINUX") or f"/media/{os.environ.get('USER', 'pi')}/A1"
MOUNT = Path(ENV["A1_MOUNT"])
STASH = MOUNT / "stash"


def keep_awake(args):
    """Wrap a long command so the machine doesn't sleep under it."""
    if LINUX:
        return (["systemd-inhibit", "--what=sleep:idle", "--why=A1 Scout download", *args] if shutil.which("systemd-inhibit") else list(args))
    return ["caffeinate", "-i", *args]


def ram_bytes():
    if LINUX:
        try:
            return int(re.search(r"MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text()).group(1)) * 1024
        except Exception:
            return 0
    return int((sh(["sysctl", "-n", "hw.memsize"]).stdout or "0").strip() or 0)


def log(msg):
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line)
    with LOG.open("a") as f:
        f.write(line + "\n")


def sh(args, timeout=None, **kw):
    e = dict(os.environ, PATH=PATH_EXTRA + ":" + os.environ.get("PATH", ""))
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=e, **kw)


_MACHINE = []


def machine():
    """(id, label) of this Mac. The id matches the Lab's (m1, m4, ...) and the bench's machine_id; the label is for people."""
    if not _MACHINE:
        import bench
        mid = bench.machine_id(ENV)
        gib = round(ram_bytes() / 2 ** 30)
        if LINUX:
            try:
                chip = Path("/proc/device-tree/model").read_text().strip("\x00").strip()
            except Exception:
                chip = os.uname().machine
            name = local = os.uname().nodename.split(".")[0]
        else:
            chip = sh(["sysctl", "-n", "machdep.cpu.brand_string"]).stdout.strip().replace("Apple ", "")
            name = (sh(["scutil", "--get", "ComputerName"]).stdout.strip() or os.uname().nodename.split(".")[0])
            local = sh(["scutil", "--get", "LocalHostName"]).stdout.strip() or os.uname().nodename.split(".")[0]
        _MACHINE.extend([mid, f"{name} · {chip} {gib} GB", re.sub(r"[^a-z0-9-]+", "-", local.lower()).strip("-")[:40] or mid])
    return _MACHINE[0], _MACHINE[1]


def tailnet():
    """This Tailnet's devices from `tailscale status --json`: (this device's Tailnet name, [{name, label, os, online,
    last_seen}]). Devices shared in from other tailnets are left out. ("", []) without Tailscale."""
    exe = shutil.which("tailscale") or next((p for p in ("/usr/local/bin/tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale") if os.path.exists(p)), None)
    if not exe:
        return "", []
    try:
        d = json.loads(sh([exe, "status", "--json"], timeout=15).stdout or "{}")
    except Exception:
        return "", []
    me = d.get("Self") or {}
    first = lambda n: (n or "").split(".")[0]
    suffix = (me.get("DNSName") or "").split(".", 1)[-1]
    out = []
    for x in [me, *(d.get("Peer") or {}).values()]:
        dns = x.get("DNSName") or ""
        if not dns or dns.split(".", 1)[-1] != suffix:
            continue
        seen = x.get("LastSeen") or ""
        out.append({"name": first(dns), "label": x.get("HostName") or first(dns), "os": x.get("OS") or "",
                    "online": bool(x.get("Online")) or x is me, "last_seen": None if seen.startswith("0001") else seen})
    return first(me.get("DNSName")), out


def host_id():
    """This Mac, uniquely (two Macs of the same model share a machine id but not a host id)."""
    machine()
    return _MACHINE[2]


def notify(title, text):
    t = text.replace('"', "'")[:240]
    if LINUX:
        if shutil.which("notify-send"):
            sh(["notify-send", title, t])
        return
    sh(["osascript", "-e", f'display notification "{t}" with title "{title}" sound name "Glass"'])


def api(path, method="GET", body=None, raw=False):
    data = None if body is None else (body if raw else json.dumps(body)).encode()
    req = urllib.request.Request(ENV["SCOUT_URL"].rstrip("/") + path, data=data, method=method, headers={
        "authorization": f"Bearer {ENV['SCOUT_TOKEN']}", "content-type": "application/json", "user-agent": "a1-scout-agent",
        # Cloudflare Access service token: lets the Mac through the Access login that guards the site
        **({"CF-Access-Client-Id": ENV["CF_ACCESS_CLIENT_ID"], "CF-Access-Client-Secret": ENV["CF_ACCESS_CLIENT_SECRET"]}
           if ENV.get("CF_ACCESS_CLIENT_ID") and ENV.get("CF_ACCESS_CLIENT_SECRET") else {})})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read() or b"{}")


def hf_headers():
    h = {"user-agent": "a1-scout-agent"}
    tok = os.environ.get("HF_TOKEN")
    if not tok:
        try:
            tok = (HOME / ".cache/huggingface/token").read_text().strip()
        except OSError:
            tok = None
    if tok:
        h["authorization"] = f"Bearer {tok}"  # lets gated repos you've accepted show their files
    return h


def hub_raw(url):
    req = urllib.request.Request(url, headers=hf_headers())
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read()), r.headers.get("Link")


def hub(path):
    return hub_raw("https://huggingface.co/api" + path)[0]


def hub_tree(kind, repo, rev):
    """{path: (content id, size)} for every file at a revision. LFS files use their sha256, so unchanged weights compare equal."""
    url = f"https://huggingface.co/api/{kind}s/{repo}/tree/{rev}?recursive=true"
    files = {}
    while url:
        data, link = hub_raw(url)
        for e in data:
            if e.get("type") == "file":
                files[e["path"]] = ((e.get("lfs") or {}).get("oid") or e.get("oid"), e.get("size") or 0)
        m = re.search(r'<([^>]+)>;\s*rel="next"', link or "")
        url = m.group(1) if m else None
    return files


def load_state():
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {}


def save_state(s):
    STATE.write_text(json.dumps(s, indent=2))


def linux_plug_watch(present):
    """Linux has no StartOnMount: the heartbeat mounts the A1 when it's connected (unless it was ejected from the
    dashboard) and starts a run when it goes from absent to present. Returns whether it is present now."""
    global MOUNT, STASH
    st = load_state()
    dev = lsblk_a1()
    if not dev:
        st.pop("user_ejected", None)                     # unplugged: the next plug-in mounts again
    elif not present and not dev.get("mount") and not st.get("user_ejected") and shutil.which("udisksctl"):
        r = sh(["udisksctl", "mount", "-b", dev["path"]], timeout=60)
        log(f"A1 connected: {'mounted' if r.returncode == 0 else 'mount failed ' + (r.stderr or r.stdout or '')[-160:]}")
        dev = lsblk_a1()
    if dev and dev.get("mount"):
        MOUNT, STASH = Path(dev["mount"]), Path(dev["mount"]) / "stash"
        present = a1_present()
    if present and not st.get("was_present"):
        log(f"A1 present (plug-in); stash at {STASH}")
        st["next_trigger"] = "mount"; st["was_present"] = True; save_state(st)
        start_mount_run()
        return present
    st["was_present"] = bool(present); save_state(st)
    return present


def start_mount_run():
    """Start the same run a plug-in starts. macOS: kick the mount LaunchAgent. Linux: a detached agent.py mount."""
    if LINUX:
        try:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "mount"], start_new_session=True,
                             stdout=open(STATE_DIR / "scout-launchd.log", "a"), stderr=subprocess.STDOUT)
            return True, ""
        except Exception as e:
            return False, str(e)
    r = sh(["launchctl", "kickstart", f"gui/{os.getuid()}/com.organizedai.a1-scout.mount"], timeout=30)
    return r.returncode == 0, (r.stderr or "")


def a1_attached():
    """Connected but not mounted (ejected from the dashboard): diskutil still finds the volume by its UUID."""
    if LINUX:
        d = lsblk_a1()
        return bool(d and not d.get("mount"))
    out = sh(["diskutil", "info", ENV["A1_UUID"]]).stdout
    return bool(re.search(r"Mounted:\s+No\b", out))


def drive_request(dr, present, busy):
    """Eject or mount the A1 for the dashboard. Eject is an unmount: the drive stays connected so it can be mounted again."""
    action = dr.get("action")
    ack = lambda state, note=None: api("/api/drive-request/ack", "POST", {"state": state, "note": note})
    if action == "eject":
        if not present:
            return ack("absent", "A1 wasn't mounted")
        if busy:
            return ack("busy", "a run is going")
        r = sh(["udisksctl", "unmount", "-b", (lsblk_a1() or {}).get("path") or ""] if LINUX else ["diskutil", "unmount", str(MOUNT)], timeout=60)
        if LINUX and r.returncode == 0:
            st = load_state(); st["user_ejected"] = True; save_state(st)       # don't auto-mount it straight back
        ok = r.returncode == 0 and not a1_present()
        log(f"eject requested from the dashboard: {'unmounted' if ok else 'failed ' + (r.stderr or r.stdout or '')[-200:]}")
        return ack("done" if ok else "failed", None if ok else (r.stderr or r.stdout or "")[-200:].strip())
    if action == "mount":
        if present:
            return ack("done", "already mounted")
        if not a1_attached():
            return ack("absent", "A1 not connected")
        if LINUX:
            st = load_state(); st.pop("user_ejected", None); save_state(st)
        r = sh(["udisksctl", "mount", "-b", (lsblk_a1() or {}).get("path") or ""] if LINUX else ["diskutil", "mount", ENV["A1_UUID"]], timeout=60)
        ok = r.returncode == 0 and a1_present()
        log(f"mount requested from the dashboard: {'mounted' if ok else 'failed ' + (r.stderr or r.stdout or '')[-200:]}")
        return ack("done" if ok else "failed", None if ok else (r.stderr or r.stdout or "")[-200:].strip())
    return ack("failed", f"unknown action {action!r}")


OLD_VERSION_RE = re.compile(r"^versions/[^@]+@[0-9a-f]{4,40}$")


def delete_old_version(rel):
    """Remove one kept old version, stash/versions/<path>@<sha>, if and only if its current copy is on the drive with
    the agent's .verified stamp. Returns (deleted, why not, bytes freed). The one place the agent deletes on the A1."""
    rel = str(rel)
    if not OLD_VERSION_RE.match(rel) or any(seg in ("", ".", "..") for seg in rel.split("/")):
        return False, "not an old-version path", 0
    old = STASH / rel
    cur = STASH / rel[len("versions/"):].rsplit("@", 1)[0]
    vroot = os.path.realpath(STASH / "versions") + os.sep
    if old.is_symlink() or not os.path.realpath(old).startswith(vroot) or not inside_stash(old):
        return False, "outside stash/versions", 0
    if not old.is_dir():
        return False, "old copy missing", 0
    if cur.is_symlink() or not cur.is_dir() or not (cur / ".verified").is_file():
        return False, "current copy not verified", 0
    size = walk_size(old)[0]
    try:
        shutil.rmtree(old)
    except OSError as e:
        return False, f"could not delete: {e}"[:200], 0
    return True, None, size


def versions_delete(vd, present, busy):
    """"Delete" on the Drive map's old versions. Waits (stays pending) while a run is going or the A1 is away."""
    if not present or busy:
        return
    results, freed = [], 0
    for rel in (vd.get("paths") or [])[:200]:
        ok, why, size = delete_old_version(rel)
        freed += size
        results.append({"path": rel, "outcome": "deleted" if ok else "skipped", "why": why})
        log(f"old version {'deleted' if ok else 'skipped'}: {rel}" + (f" ({why})" if why else f" ({size/1e9:.2f} GB)"))
    api("/api/versions-delete/ack", "POST", {"state": "done", "results": results, "freed_bytes": freed, "free_bytes": free_bytes()})


def a1_present():
    """True only for the real A1: mounted at the expected path with the expected volume UUID."""
    if not MOUNT.is_dir():
        return False
    if LINUX:
        d = lsblk_a1()
        return bool(d and d.get("mount") and os.path.realpath(d["mount"]) == os.path.realpath(MOUNT) and STASH.is_dir())
    out = sh(["diskutil", "info", str(MOUNT)]).stdout
    m = re.search(r"Volume UUID:\s+([0-9A-F-]+)", out)
    return bool(m and m.group(1) == ENV["A1_UUID"] and STASH.is_dir())


def free_bytes():
    return shutil.disk_usage(MOUNT).free


def inside_stash(p: Path):
    rp = os.path.realpath(p)
    return rp.startswith(os.path.realpath(STASH) + os.sep)


# ---------------------------------------------------------------- catalog

DATA_EXTS = ("parquet", "jsonl", "json", "arrow", "csv", "tsv", "txt", "zst", "gz")


def walk_stats(p: Path, tick=None):
    """Bytes, file count and data-file formats under p, in one pass. Every file costs a stat, which on the A1's exFAT is
    slow: ~400k files took 25+ minutes, so build_catalog only calls this for items that changed (see Sizes).
    tick(files) is called every 5,000 files, so a long walk keeps the dashboard's status moving."""
    total = files = 0
    exts = {}
    if p.is_file():
        return p.stat().st_size, 1, {}
    for root, dirs, fs in os.walk(p):
        dirs[:] = [d for d in dirs if d not in (".git",)]
        for f in fs:
            if f.startswith("._"):
                continue
            try:
                total += os.lstat(os.path.join(root, f)).st_size
                files += 1
            except OSError:
                continue
            if tick and files % 5000 == 0:
                tick(files)
            e = f.rsplit(".", 1)[1].lower() if "." in f else ""
            if e in DATA_EXTS:
                exts[e] = exts.get(e, 0) + 1
    return total, files, exts


def walk_size(p: Path):
    return walk_stats(p)[:2]


SIZE_CACHE_DAYS = 7     # every cached item is measured again 7-10 days after it last was (spread by path), for changes deep inside


class Sizes:
    """Item sizes kept on the A1 itself (stash/.a1scout/sizes.json), so the cache travels with the drive between Macs and
    the Pi. An item is measured again when its folder's mtime or its .verified stamp changed (every download and update
    rewrites .verified), when it's new, or when its entry is older than SIZE_CACHE_DAYS (+0-3 days). Items not seen in a
    read drop out on save, so deleted folders don't linger. full=True ignores the cache and measures everything."""

    def __init__(self, path: Path, full=False, now=time.time):
        self.path, self.now = path, now
        self.old = {} if full else self._load()
        self.new, self.measured, self.cached = {}, 0, 0
        self.tick = None    # passed to walk_stats for items that are measured

    def _load(self):
        try:
            d = json.loads(self.path.read_text())
            return d["items"] if d.get("v") == 1 and isinstance(d.get("items"), dict) else {}
        except Exception:
            return {}

    @staticmethod
    def fingerprint(p: Path):
        st = p.stat()
        try:
            v = (p / ".verified").stat()
            stamp = [v.st_mtime_ns, v.st_size]
        except OSError:
            stamp = None
        return [st.st_mtime_ns, stamp]

    def ttl(self, rel):
        return SIZE_CACHE_DAYS * 86400 + zlib.crc32(rel.encode()) % (3 * 86400)

    def get(self, rel, p: Path, cache=True):
        """(bytes, files, formats) for one item. Files are a single stat, so they're never cached."""
        if rel in self.new:
            e = self.new[rel]
            return e["bytes"], e["files"], e.get("formats") or {}
        if not p.is_dir():
            return walk_stats(p)
        fp = self.fingerprint(p)
        e = self.old.get(rel)
        if cache and e and e.get("fp") == fp and self.now() - e.get("at", 0) < self.ttl(rel):
            self.cached += 1
            self.new[rel] = e
            return e["bytes"], e["files"], e.get("formats") or {}
        b, f, ex = walk_stats(p, self.tick)
        self.measured += 1
        self.new[rel] = {"fp": fp, "bytes": b, "files": f, "formats": ex, "at": self.now()}
        return b, f, ex

    def save(self):
        """Best effort: a read-only or full drive still gets a catalog, just without a cache for next time."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps({"v": 1, "items": self.new}))
            os.replace(tmp, self.path)
        except OSError as e:
            log(f"size cache not saved: {e}")


_SIZES = [None]         # the Sizes in use while build_catalog runs


def measure(rel, d: Path, cache=True):
    s = _SIZES[0]
    return s.get(rel, d, cache) if s else walk_stats(d)


def front_matter(readme: Path):
    """Pull the simple key: value pairs (and short lists) out of a Hub README's YAML header."""
    out = {}
    try:
        txt = readme.read_text(errors="ignore")
    except OSError:
        return out, ""
    m = re.match(r"^---\n(.*?)\n---\n?(.*)", txt, re.S)
    body = txt
    if m:
        body = m.group(2)
        key = None
        for line in m.group(1).splitlines():
            kv = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
            if kv:
                key, val = kv.group(1), kv.group(2).strip().strip("'\"")
                out[key] = val if val else []
            elif key and re.match(r"^\s*-\s+", line) and isinstance(out.get(key), list):
                out[key].append(line.split("-", 1)[1].strip().strip("'\""))
    para = ""
    for block in re.split(r"\n\s*\n", body):
        b = re.sub(r"<[^>]+>|!\[.*?\]\(.*?\)|\[([^\]]*)\]\([^)]*\)", r"\1", block).strip()
        if b and not b.startswith(("#", "|", "```", "---")) and len(b) > 40:
            para = re.sub(r"\s+", " ", b)[:320]
            break
    return out, para


def provenance():
    """Map stash-relative target paths to {repo, revision} from the existing fetch reports and pins."""
    prov = {}
    man = STASH / "manifests"
    for f in sorted(man.glob("hf_report*.json")):
        try:
            for repo, v in json.loads(f.read_text()).items():
                if isinstance(v, dict) and v.get("target"):
                    prov[v["target"].strip("/")] = {"repo": repo, "revision": v.get("revision")}
        except Exception:
            pass
    for f in (man / "pins.json", man / "scout-pins.json"):
        try:
            for p in json.loads(f.read_text()):
                tgt = p.get("path")
                key = (tgt or ("models/mlx/" if p.get("type") == "model" else "datasets/raw/") + p["repo"].split("/")[-1]).strip("/")
                rec = {"repo": p["repo"], "revision": p.get("revision"), "title": p.get("title"), "include": p.get("include")}
                if f.name == "scout-pins.json":
                    prov[key] = {**prov.get(key, {}), **{k: v for k, v in rec.items() if v}}  # newest entry wins
                else:
                    prov.setdefault(key, rec)
        except Exception:
            pass
    return prov


def model_type_of(name, cfg, d: Path):
    n = name.lower()
    if any(d.glob("*.gguf")):
        return "gguf"
    if "embedding" in n:
        return "embedding"
    if "rerank" in n:
        return "reranker"
    if "whisper" in n or cfg.get("model_type") == "whisper":
        return "asr"
    if "tts" in n or "kokoro" in n or "voice" in n:
        return "tts"
    if cfg.get("vision_config") or (d / "preprocessor_config.json").exists():
        return "vlm"
    if "coder" in n:
        return "llm-code"
    return "llm"


def describe_model(d: Path, rel):
    cfg = {}
    try:
        cfg = json.loads((d / "config.json").read_text())
    except Exception:
        pass
    fm, para = front_matter(d / "README.md")
    tc = cfg.get("text_config") or {}
    q = cfg.get("quantization") or cfg.get("quantization_config") or {}
    ctx = cfg.get("max_position_embeddings") or tc.get("max_position_embeddings")
    meta = {
        "architecture": (cfg.get("architectures") or [None])[0], "model_type": cfg.get("model_type"),
        "bits": q.get("bits"), "group_size": q.get("group_size"), "context_tokens": ctx,
        "layers": cfg.get("num_hidden_layers") or tc.get("num_hidden_layers"),
        "hidden_size": cfg.get("hidden_size") or tc.get("hidden_size"), "vocab": cfg.get("vocab_size") or tc.get("vocab_size"),
        "license": fm.get("license"), "base_model": fm.get("base_model"), "pipeline": fm.get("pipeline_tag"),
        "library": fm.get("library_name"), "verified": (d / ".verified").exists(),
        "gguf_files": [f.name for f in d.glob("*.gguf")][:6],
    }
    return model_type_of(d.name, cfg, d), {k: v for k, v in meta.items() if v not in (None, [], "")}, para


def describe_dataset(d: Path, exts=None):
    """exts: the formats from the item's measurement, so the dataset isn't walked a second time just to count them."""
    fm, para = front_matter(d / "README.md")
    if exts is None:
        exts = walk_stats(d)[2]
    meta = {"formats": exts, "license": fm.get("license"), "tasks": fm.get("task_categories"),
            "size_category": fm.get("size_categories"), "pretty_name": fm.get("pretty_name")}
    return {k: v for k, v in meta.items() if v not in (None, [], "", {})}, para


def item(name, rel, typ, d, meta=None, summary="", group=None, prov=None, cache=True):
    size, files, _ = measure(rel, d, cache)
    it = {"name": name, "path": rel, "type": typ, "bytes": size, "files": files, "meta": meta or {}, "summary": summary}
    if group:
        it["group"] = group
    p = (prov or {}).get(rel.strip("/"))
    if p:
        it["source"] = p
    return it


def build_catalog(progress=None, full=False):
    """The drive map. Sizes come from the on-drive cache (Sizes) unless an item changed; progress(section, i, n) is told
    where the read is, and progress(section, i, n, files) every 5,000 files of an item being measured. full=True measures
    every item again."""
    t0, sizes = time.time(), Sizes(STASH / ".a1scout" / "sizes.json", full=full)
    prog, at = progress or (lambda *a: None), [None]

    def step(section, i, n):
        at[0] = (section, i, n)
        prog(section, i, n, None)
    sizes.tick = lambda files: at[0] and prog(*at[0], files)
    _SIZES[0] = sizes
    try:
        c = _build_catalog(step)
    finally:
        _SIZES[0] = None
    sizes.save()
    c["read"] = {"measured": sizes.measured, "cached": sizes.cached, "seconds": round(time.time() - t0, 1), "full": bool(full)}
    return c


def _build_catalog(progress):
    prov = provenance()
    cats = []

    def each(section, seq):
        seq = list(seq)
        for i, x in enumerate(seq, 1):
            progress(section, i, len(seq))
            yield x

    def cat(cid, label, items):
        items = [i for i in items if i]
        cats.append({"id": cid, "label": label, "path": cid, "bytes": sum(i["bytes"] for i in items), "items": sorted(items, key=lambda i: -i["bytes"])})

    # Models: loose model folders plus the mlx/ gguf/ hf/ groups.
    models, mdirs = [], []
    mroot = STASH / "models"
    for d in sorted(p for p in mroot.iterdir() if p.is_dir() and not p.name.startswith(".")) if mroot.is_dir() else []:
        if (d / "config.json").exists() or any(d.glob("*.gguf")) or any(d.glob("*.safetensors")):
            mdirs.append((d, f"models/{d.name}", "models"))
        else:
            mdirs += [(m, f"models/{d.name}/{m.name}", d.name) for m in sorted(p for p in d.iterdir() if p.is_dir() and not p.name.startswith("."))]
    for m, rel, group in each("models", mdirs):
        typ, meta, para = describe_model(m, rel)
        models.append(item(m.name, rel, typ, m, meta, para, group, prov))
    cat("models", "Models", models)

    ds = []
    droot = STASH / "datasets"
    dsets = [(g, d) for g in (sorted(p for p in droot.iterdir() if p.is_dir()) if droot.is_dir() else [])
             for d in sorted(p for p in g.iterdir() if p.is_dir() and not p.name.startswith("."))]
    for g, d in each("datasets", dsets):
        rel = f"datasets/{g.name}/{d.name}"
        meta, para = describe_dataset(d, measure(rel, d)[2])     # one walk gives size, files and formats
        typ = "dataset-analytics" if "ga4" in (g.name + d.name).lower() else "dataset"
        ds.append(item(d.name, rel, typ, d, meta, para, g.name, prov))
    cat("datasets", "Datasets", ds)

    sp = []
    for d in each("spaces", sorted(x for x in (STASH / "spaces").glob("*/") if not x.name.startswith(".")) if (STASH / "spaces").is_dir() else []):
        fm, para = front_matter(d / "README.md")
        sp.append(item(d.name, f"spaces/{d.name}", "space", d, {k: fm.get(k) for k in ("sdk", "title", "license", "app_file") if fm.get(k)}, para, None, prov))
    cat("spaces", "Spaces (apps)", sp)

    code = []
    croot = STASH / "code"
    for d in each("code", sorted(p for p in croot.iterdir() if p.is_dir() and not p.name.startswith(".")) if croot.is_dir() else []):
        commit = (croot / f"{d.name}.commit").read_text().strip() if (croot / f"{d.name}.commit").exists() else None
        lang = next((l for f, l in (("pyproject.toml", "Python"), ("setup.py", "Python"), ("package.json", "JavaScript/TypeScript"),
                                    ("go.mod", "Go"), ("CMakeLists.txt", "C/C++"), ("Cargo.toml", "Rust")) if (d / f).exists()), None)
        _, para = front_matter(d / "README.md")
        code.append(item(d.name, f"code/{d.name}", "code-repo", d, {k: v for k, v in {"commit": commit, "language": lang}.items() if v}, para))
    for f in sorted(x for x in croot.glob("*.md") if not x.name.startswith(".")) if croot.is_dir() else []:
        code.append(item(f.stem, f"code/{f.name}", "doc", f, {}, ""))
    cat("code", "Source code", code)

    papers = []
    for f in sorted(x for x in (STASH / "papers").glob("*.pdf") if not x.name.startswith(".")) if (STASH / "papers").is_dir() else []:
        p = prov.get(f"papers/{f.name}") or {}
        papers.append(item(f.stem, f"papers/{f.name}", "paper", f, {"arxiv": f.stem, "title": p.get("title")} if p.get("title") else {"arxiv": f.stem}, ""))
    cat("papers", "Papers", papers)

    runs = []
    for d in sorted(x for x in (STASH / "runs").glob("*/") if not x.name.startswith(".")) if (STASH / "runs").is_dir() else []:
        adapters = []
        for a in sorted(d.glob("adapters*")):
            try:
                ac = json.loads((a / "adapter_config.json").read_text())
                adapters.append({"name": a.name, "base": ac.get("model"), "rank": (ac.get("lora_parameters") or {}).get("rank"), "layers": ac.get("num_layers"), "iters": ac.get("iters")})
            except Exception:
                adapters.append({"name": a.name})
        runs.append(item(d.name, f"runs/{d.name}", "lora-run", d, {"adapters": adapters}, ""))
    cat("runs", "Fine-tuning runs", runs)

    wheels = []
    for d in sorted(x for x in (STASH / "wheels").glob("*/") if not x.name.startswith(".")) if (STASH / "wheels").is_dir() else []:
        whl = [f.name for f in d.glob("*.whl") if not f.name.startswith(".")]
        pys = sorted({m.group(1) for w in whl for m in [re.search(r"-(cp\d+)-", w)] if m})
        pkgs = sorted({w.split("-")[0].lower() for w in whl})
        wheels.append(item(d.name, f"wheels/{d.name}", "wheels", d, {"wheels": len(whl), "python": pys,
                           "highlights": [p for p in pkgs if p in ("mlx", "mlx_lm", "mlx_vlm", "mlx_audio", "mlx_embeddings", "datasets", "duckdb", "huggingface_hub", "mlx_lm_lora", "google_cloud_bigquery", "fastapi", "llguidance")]}, ""))
    cat("wheels", "Offline Python wheels", wheels)

    corp = []
    for d in sorted(p for p in (STASH / "corpora").glob("*/*") if not p.name.startswith(".") and (p.is_dir() or p.suffix == ".md")):
        corp.append(item(d.name, f"corpora/{d.parent.name}/{d.name}", "private-corpus", d, {}, ""))  # names and sizes only
    cat("corpora", "Your own corpora (private)", corp)

    vers, vdirs = [], []
    vroot = STASH / "versions"
    for root, dirs, _ in os.walk(vroot) if vroot.is_dir() else []:
        vdirs += [Path(root) / x for x in dirs if "@" in x and not x.startswith(".")]
        dirs[:] = [x for x in dirs if "@" not in x]
    for full in each("old versions", vdirs):
        vers.append(item(full.name, str(full.relative_to(STASH)), "folder", full, {"replaced_by": str(full.relative_to(vroot)).rsplit("@", 1)[0]},
                         "Previous version, kept when a newer revision was downloaded.", full.relative_to(vroot).parts[0]))
    cat("versions", "Previous versions", vers)

    misc = []
    if (STASH / "manifests").is_dir():
        misc.append(item("manifests", "manifests", "manifests", STASH / "manifests", {}, "", cache=False))  # appended to in place
    scripts = [f for f in list((STASH / "scripts").glob("*.py")) + list(STASH.glob("*.py")) if not f.name.startswith(".")]
    for f in scripts:
        misc.append(item(f.name, str(f.relative_to(STASH)), "script", f, {}, ""))
    cat("tooling", "Manifests & scripts", misc)

    known = {"models", "datasets", "spaces", "code", "papers", "runs", "wheels", "corpora", "manifests", "scripts", "versions"}
    other = [p for p in STASH.iterdir() if p.is_dir() and p.name not in known and not p.name.startswith(".")]
    if other:
        cat("other", "Other", [item(p.name, p.name, "folder", p, {}, "") for p in other])

    cats = [c for c in cats if c["items"]]
    usage = shutil.disk_usage(MOUNT)
    stash_bytes = sum(c["bytes"] for c in cats)
    venvs = sorted(p.name for p in (STATE_DIR / "venvs").glob("*/")) if (STATE_DIR / "venvs").is_dir() else []
    return {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "machine": os.uname().nodename,
        "drive": {"total": usage.total, "free": usage.free, "stash": stash_bytes, "outside_stash": max(0, usage.used - stash_bytes)},
        "mount": str(MOUNT), "stash_root": str(STASH), "venvs": venvs, "categories": cats,
        "ram_bytes": ram_bytes(),
    }


def inventory_from(catalog):
    inv = set()
    for c in catalog["categories"]:
        for i in c["items"]:
            inv.add(i["name"])
            if i.get("source", {}).get("repo"):
                inv.add(i["source"]["repo"])
    return sorted(inv)


# ---------------------------------------------------------------- downloads

def include_of(p):
    """Globs limiting a pick to part of its repo (hf download --include); empty means the whole repo."""
    inc = (p.get("extra") or {}).get("include") or p.get("include") or []
    return [g for g in inc if isinstance(g, str) and g and ".." not in g]


def dest_for(p):
    name = p["repo"].split("/")[-1]
    if p["kind"] == "model":
        if "gguf" in name.lower():
            return STASH / "models/gguf" / name
        mlx = p["repo"].startswith("mlx-community/") or "runs on MLX" in p.get("reasons", [])
        return STASH / ("models/mlx" if mlx else "models/hf") / name
    if p["kind"] == "dataset":
        return STASH / "datasets/raw" / name
    if p["kind"] == "space":
        return STASH / "spaces" / name
    if p["kind"] == "paper":
        return STASH / "papers" / f"{p['repo']}.pdf"
    if p["kind"] == "code":
        return STASH / "code" / name
    return None


def git_clone(p, dest: Path):
    """Shallow-clone a queued GitHub repo into code/<name>, next to code/<name>.commit like the hand-added repos.
    Clones into <name>.part first and renames, so a failed clone never leaves a half repo under the real name."""
    tmp = dest.with_name(dest.name + ".part")
    if tmp.exists() and inside_stash(tmp):
        shutil.rmtree(tmp)  # our own partial clone from an earlier try
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(keep_awake(["git", "clone", "--depth", "1", "--quiet", f"https://github.com/{p['repo']}.git", str(tmp)]),
                       capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        return r
    head = subprocess.run(["git", "-C", str(tmp), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    tmp.rename(dest)
    (dest.parent / f"{dest.name}.commit").write_text(head + "\n")
    p["sha"] = head or p.get("sha")
    return r


def hub_size(p):
    try:
        kind = {"model": "models", "dataset": "datasets", "space": "spaces"}[p["kind"]]
        return hub(f"/{kind}/{p['repo']}?expand[]=usedStorage").get("usedStorage")
    except Exception:
        return None


def sha256_lines(root: Path, rel_root: Path):
    lines = []
    files = [root] if root.is_file() else sorted(Path(r) / f for r, ds, fs in os.walk(root) for f in fs
                                                  if not f.startswith("._") and ".cache" not in Path(r).parts)
    for f in files:
        h = hashlib.sha256()
        with open(f, "rb") as fh:
            for chunk in iter(lambda: fh.read(8 << 20), b""):
                h.update(chunk)
        lines.append(f"{h.hexdigest()}  {f.relative_to(rel_root)}")
    return lines


# ---------------------------------------------------------------- live activity (drives the status bar on the site)

ACT = {}
_last_post = [0.0]


def activity(force=False, **kw):
    """Merge kw into the current run state and send it to the Worker (at most every ~8 s unless forced)."""
    ACT.update(kw)
    ACT["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not force and time.time() - _last_post[0] < 8:
        return
    _last_post[0] = time.time()
    try:
        api("/api/activity", "POST", {"kind": "run", "host": host_id(), "machine": machine()[0], "machine_label": machine()[1], **ACT})
    except Exception:
        pass  # the status bar is nice-to-have; never let it break a run


MANY_FILES = 2000       # from here on a repo is tracked by hf's own file counter, not by measuring the drive
PROGRESS = STATE_DIR / "scout-progress.json"   # the running download's latest numbers, for the heartbeat to read
FETCH_RE = re.compile(r"Fetching (\d+) files:[^\r\n]*?(\d+)/(\d+)")
FETCH_OPEN_RE = re.compile(r"Fetching \.\.\. files:\s*(\d+)it")   # big repos: hf lists the tree as it goes, so no total


def files_size(p: Path, budget_s=None):
    """Bytes of the files under p; None when the walk runs past budget_s.
    Folders and hf's .cache bookkeeping are left out on purpose: exFAT gives every folder a whole 128 KB cluster,
    so `du -A` on a dataset with 70,000 folders reports ~9 GB that was never downloaded."""
    if not p.exists():
        return 0
    if p.is_file():
        return p.stat().st_size
    t0, total, stack = time.time(), 0, [str(p)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        if e.name not in (".cache", ".git"):
                            stack.append(e.path)
                    elif not e.name.startswith("._"):
                        try:
                            total += e.stat(follow_symlinks=False).st_size
                        except OSError:
                            pass
        except OSError:
            pass
        if budget_s is not None and time.time() - t0 > budget_s:
            return None
    return total


def disk_size(p: Path, budget_s=None):
    """Downloaded bytes under p (files only, see files_size)."""
    return files_size(p, budget_s)


def fetch_progress(text):
    """(files done, files in all or None) from the last "Fetching ..." line `hf download` printed, or None.
    Small repos print "Fetching 10 files: ... 3/10"; repos too big for the Hub to count print "Fetching ... files: 812it"."""
    m = o = None
    for m in FETCH_RE.finditer(text):
        pass
    for o in FETCH_OPEN_RE.finditer(text):
        pass
    if m and int(m.group(3)) and (not o or m.start() > o.start()):
        return int(m.group(2)), int(m.group(3))
    return (int(o.group(1)), None) if o else None


def repo_file_count(args):
    """How many files the `hf download` command in args will fetch, counted from the Hub's file list (None if unknown)."""
    try:
        a = args[args.index("download") + 1:]
        opt = lambda k, d=None: a[a.index(k) + 1] if k in a else d
        inc = [a[i + 1] for i, v in enumerate(a[:-1]) if v == "--include"]
        files = hub_tree(opt("--repo-type", "model"), a[0], opt("--revision", "main"))
        return sum(1 for f in files if not inc or any(fnmatch.fnmatch(f, g) for g in inc)) or None
    except Exception:
        return None


def save_progress(cur):
    try:
        PROGRESS.write_text(json.dumps({**cur, "at": time.time()}))
    except OSError:
        pass


def last_progress(repo, max_age_s=120):
    """What the running download last reported for repo, if that was recent; else None."""
    try:
        d = json.loads(PROGRESS.read_text())
        return d if d.get("repo") == repo and time.time() - d.get("at", 0) < max_age_s else None
    except (OSError, ValueError):
        return None


TRANSIENT_RE = re.compile(r"ReadTimeout|ConnectTimeout|ConnectError|RemoteProtocolError|ConnectionError|Connection reset|"
                          r"Temporary failure in name resolution|50[234] (?:Server Error|Bad Gateway|Service Unavailable)|IncompleteRead", re.I)
HF_TRIES = 4            # one dropped connection must not end a 100,000-file download; hf resumes where it stopped
RATE_RE = re.compile(r"429 Client Error|Too Many Requests|rate limit", re.I)
RATE_TRIES = 12         # Hugging Face counts requests in 5-minute windows; without a login a big repo hits the cap repeatedly
RATE_PAUSE_S = 330


def hf_download(args, dest: Path, total: int, count_files=repo_file_count, once=None, pause=30, rate_pause=RATE_PAUSE_S):
    """hf_download_once, tried again when it dies of a network hiccup (up to HF_TRIES) or of Hugging Face's rate
    limit (up to RATE_TRIES, after waiting out the 5-minute window). Each try resumes the last."""
    once = once or hf_download_once
    net = rate = 0
    while True:
        r = once(args, dest, total, count_files)
        said = (r.stderr or "") + (r.stdout or "")
        if r.returncode == 0 or LICENSE_RE.search(said) or (GONE_RE.search(said) and not RATE_RE.search(said)):
            return r
        if RATE_RE.search(said):
            rate += 1
            if rate >= RATE_TRIES:
                return r
            log(f"  Hugging Face rate limit (not logged in: `hf auth login` raises it); waiting {rate_pause // 60} min, then resuming, try {rate + 1} of {RATE_TRIES}")
            activity(force=True, current={**(ACT.get("current") or {}), "rate": 0, "eta_s": None, "note": "waiting out Hugging Face's rate limit"})
            time.sleep(rate_pause)
        elif TRANSIENT_RE.search(said):
            net += 1
            if net >= HF_TRIES:
                return r
            log(f"  hf download hit a network error ({TRANSIENT_RE.search(said).group(0)}); resuming, try {net + 1} of {HF_TRIES}")
            time.sleep(pause)
        else:
            return r


def hf_download_once(args, dest: Path, total: int, count_files=repo_file_count):
    """Run `hf download` and report progress, speed and time left while it runs.

    Progress comes from hf's own "Fetching N files" counter, which costs nothing. The drive is only measured for
    repos of a few large files, where a file count says little, and then no more than a fifth of the time: on a
    dataset of 100,000+ small files, walking the folder every 15 s took longer than 15 s, so the walk ran
    non-stop against the download on the same USB drive and the numbers it produced were stale or wrong."""
    e = dict(os.environ, PATH=PATH_EXTRA + ":" + os.environ.get("PATH", ""))
    e.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "60")   # hf's default is 10 s per read; one slow response ended a two-hour download
    e.setdefault("HF_HUB_ETAG_TIMEOUT", "30")
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=e)
    out, err, files, stop = [], [""], [None], threading.Event()

    counted = []                                # the repo's file count, once looked up for a repo hf could not count

    def read_err():
        for chunk in iter(lambda: os.read(proc.stderr.fileno(), 65536), b""):
            err[0] = (err[0] + chunk.decode("utf-8", "replace"))[-8000:]
            got = fetch_progress(err[0])
            if got and got[1] is None:
                if not counted:
                    counted.append(None)
                    threading.Thread(target=lambda: counted.__setitem__(0, count_files(args)), daemon=True).start()
                got = (got[0], max(counted[0], got[0])) if counted[0] else got
            files[0] = got or files[0]

    def read_out():
        out.append(proc.stdout.read().decode("utf-8", "replace"))

    many = lambda: bool(files[0]) and (files[0][1] or 0) >= MANY_FILES
    disk = []                                   # (time, bytes) measured on the drive

    def sampler():
        wait = 5                                # give hf a moment to say how many files there are
        while not stop.wait(wait) and not many():
            t0 = time.time()
            b = disk_size(dest)
            if b is not None:
                disk.append((time.time(), b)); del disk[:-8]
            wait = max(15, 5 * (time.time() - t0))

    readers = [threading.Thread(target=f, daemon=True) for f in (read_err, read_out)]
    for t in readers + [threading.Thread(target=sampler, daemon=True)]:
        t.start()
    est = []                                    # (time, bytes) worked out from the file counter
    try:
        while True:
            try:
                proc.wait(timeout=15)
                break
            except subprocess.TimeoutExpired:
                extra = {"done_files": files[0][0], **({"total_files": files[0][1]} if files[0][1] else {})} if files[0] else {}
                if many():
                    est.append((time.time(), total * files[0][0] / files[0][1])); del est[:-8]
                    samples = est
                else:
                    samples = disk
                if not samples:
                    activity(force=True, current={**(ACT.get("current") or {}), **extra}); continue   # keep the bar marked live
                cur = samples[-1][1]
                dt = samples[-1][0] - samples[0][0]
                rate = max(0, (samples[-1][1] - samples[0][1]) / dt) if dt > 0 else 0
                eta = (total - cur) / rate if rate > 0 and total > cur else None
                now = {**(ACT.get("current") or {}), **extra, "done_bytes": cur, "rate": rate, "eta_s": eta,
                       "sampled_at": datetime.fromtimestamp(samples[-1][0], timezone.utc).isoformat(timespec="seconds")}
                save_progress(now)
                activity(force=True, current=now)
    finally:
        stop.set()
    for t in readers:
        t.join(timeout=10)
    proc.stdout.close(); proc.stderr.close()
    return subprocess.CompletedProcess(args, proc.returncode, "".join(out), err[0])


HF_SITE = "https://huggingface.co"


def hub_url(repo, kind="model"):
    return f"{HF_SITE}/{'' if kind == 'model' else kind + 's/'}{repo}"


def _hf_http(url, method="GET"):
    req = urllib.request.Request(url, method=method, headers=hf_headers())
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, (r.read() if method == "GET" else b"")
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception:
        return 0, b""


def hub_access(repo, kind="model", http=None):
    """'granted', 'blocked' or 'unknown': can this Mac's Hugging Face account download the repo's files?
    Gated repos show their file list and model card to anyone, so this asks for one real file (HEAD, no download)."""
    http = http or _hf_http
    st, body = http(f"{HF_SITE}/api/{kind}s/{repo}/tree/main", "GET")
    if st in (401, 403):
        return "blocked"
    if st != 200:
        return "unknown"
    try:
        files = [f["path"] for f in json.loads(body) if f.get("type") == "file"]
    except Exception:
        return "unknown"
    probe = [f for f in files if f not in ("README.md", ".gitattributes")] or files
    if not probe:
        return "unknown"
    st, _ = http(f"{hub_url(repo, kind)}/resolve/main/{urllib.parse.quote(probe[0])}", "HEAD")
    return "granted" if st in (200, 302, 307) else "blocked" if st in (401, 403) else "unknown"


GONE_RE = re.compile(r"not found|RepositoryNotFound|404 Client Error|Invalid username or password", re.I)


def hub_gone(repo, kind="model", http=None):
    """True when Hugging Face no longer serves this repo to anyone: its page answers 401 or 404 (removed, renamed
    or made private). A gated repo still shows its page, so it is not "gone"; no answer at all is not proof either."""
    st, _ = (http or _hf_http)(f"{HF_SITE}/api/{kind}s/{repo}", "GET")
    return st in (401, 404)


def hf_token_ok(http=None):
    """Can a 401 from the Hub be believed? With no token configured, yes (the Hub answers 401 for a removed or private
    repo). With a token, only when the Hub still accepts it (whoami 200): a revoked or expired token turns every request
    into 401 "Invalid username or password", which must not read as every approved repo being gone."""
    if "authorization" not in hf_headers():
        return True
    st, _ = (http or _hf_http)(f"{HF_SITE}/api/whoami-v2", "GET")
    return st == 200


def gone_from_hub(said, repo, kind="model", http=None):
    """True only when a failed download's output says not found, it isn't a license gate, the Hub answers 401/404 for
    the repo, and this Mac's token (if any) is still valid. Only then is the pick retired."""
    return bool(said and GONE_RE.search(said) and not LICENSE_RE.search(said)
                and hub_gone(repo, kind, http=http) and hf_token_ok(http=http))


def retire_pick(p):
    """Skip a pick whose repo is gone, so it stops failing on every run and stops counting toward the queue."""
    try:
        api("/api/picks/status", "POST", {"id": p.get("id") or f"{p['kind']}:{p['repo']}", "status": "skipped"})
        return True
    except Exception:
        return False


def licenses():
    return load_state().get("licenses", {})


def record_license(repo, kind, gated, access, **extra):
    """Remember the latest access check (plus gate details and the last decision); returns the previous access value."""
    s = load_state()
    L = s.setdefault("licenses", {})
    old = L.get(repo) or {}
    prev = old.get("access")
    keep = {k: old[k] for k in ("gate", "decision") if k in old}
    L[repo] = {**keep, "kind": kind, "gated": gated, "access": access, "url": hub_url(repo, kind),
               "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **extra}
    save_state(s)
    return prev


def hf_user():
    """The Hugging Face account the Mac downloads with (cached for a day), so the dashboard can say which login to accept with."""
    s = load_state()
    u = s.get("hf_user") or {}
    if time.time() - u.get("at", 0) < 86400 and u.get("name"):
        return u["name"]
    st, body = _hf_http(f"{HF_SITE}/api/whoami-v2")
    try:
        name = json.loads(body).get("name") if st == 200 else None
    except Exception:
        name = None
    s = load_state(); s["hf_user"] = {"name": name, "at": time.time()}; save_state(s)
    return name


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _hf_post(url, data):
    """Form POST with the Mac's Hugging Face token, without following redirects.
    Returns (status, body text, Location header or None)."""
    body = urllib.parse.urlencode(data or {}).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={**hf_headers(), "content-type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=20) as r:
            return r.status, r.read(2000).decode("utf-8", "ignore"), None
    except urllib.error.HTTPError as e:
        return e.code, (e.read(2000) or b"").decode("utf-8", "ignore"), e.headers.get("location")
    except Exception as e:
        return 0, str(e), None


def _is_checkbox(v):
    return v == "checkbox" or (isinstance(v, dict) and v.get("type") == "checkbox")


def gate_form(repo, kind="model", http=None):
    """What the repo's access gate asks for, read from its model card.
    mode 'ack': only an acknowledgement (and maybe checkboxes), so the Mac can submit it for you.
    mode 'form': it asks for personal details (name, date of birth, ...), which the agent never types.
    mode 'open': not gated. mode 'unknown': Hugging Face didn't answer."""
    http = http or _hf_http
    st, body = http(f"{HF_SITE}/api/{kind}s/{repo}", "GET")
    if st != 200:
        return {"mode": "unknown"}
    try:
        d = json.loads(body)
    except Exception:
        return {"mode": "unknown"}
    c = d.get("cardData") or {}
    fields = c.get("extra_gated_fields") or {}
    asks = [k for k, v in fields.items() if not _is_checkbox(v) and v != "ip_location"]
    boxes = [k for k, v in fields.items() if _is_checkbox(v)]
    lic = c.get("license")
    gated = d.get("gated")
    mode = "open" if not gated else "form" if asks else "ack"
    return {"mode": mode, "gated": str(gated), "asks": asks[:10], "boxes": boxes,
            "button": c.get("extra_gated_button_content") or None,
            "license": ",".join(lic) if isinstance(lic, list) else lic}


def decide_license(gate, decision, access):
    """The decision model for a gated repo: your Yes/No plus what the gate asks for -> one action.
    Pure and table-driven so every branch is tested. Actions: none, skip, submit, open_page, recheck."""
    if access == "granted":
        return {"action": "none", "reason": "Already granted."}
    if decision == "no":
        return {"action": "skip", "reason": "You said no. The pick is skipped and nothing is sent to Hugging Face."}
    if decision != "yes":
        return {"action": "none", "reason": "No decision yet."}
    mode = (gate or {}).get("mode")
    if mode == "ack":
        return {"action": "submit", "reason": "The gate only asks you to acknowledge the license, so the Mac submits it with its own Hugging Face login."}
    if mode == "form":
        asks = ", ".join((gate.get("asks") or [])[:6]).lower()
        return {"action": "open_page", "reason": f"The form asks for {asks}. The agent never types personal details; open the page and fill it yourself."}
    if mode == "open":
        return {"action": "recheck", "reason": "Not gated any more; re-checking access."}
    return {"action": "open_page", "reason": "Couldn't read the gate from Hugging Face; open the page to accept it."}


def request_access(repo, kind, gate, post=None):
    """Submit the acknowledgement on the repo's gate as the Mac's account.
    Returns (state, detail, url): state is 'requested', 'external' (the author sends you to their own consent page,
    e.g. Google's Kaggle consent for Gemma, which only you can complete) or 'failed'."""
    post = post or _hf_post
    data = {b: "on" for b in (gate or {}).get("boxes") or []}
    st, text, loc = post(f"{hub_url(repo, kind)}/ask-access", data)
    if 200 <= st < 300:
        return "requested", f"Submitted ({st}).", None
    if st in (301, 302, 303, 307, 308) and loc:
        u = urllib.parse.urlparse(urllib.parse.urljoin(HF_SITE, loc))
        if u.netloc.endswith("huggingface.co"):
            if "login" in u.path:
                return "failed", "Hugging Face didn't accept the Mac's token for this; sign in on the page instead.", hub_url(repo, kind)
            return "requested", f"Submitted ({st}).", None
        return "external", f"{repo.split('/')[0]} asks you to accept on {u.netloc}; only you can do that step.", u.geturl()
    return "failed", f"Hugging Face answered {st or 'nothing'}" + (f": {text[:160]}" if text and st else ""), hub_url(repo, kind)


def apply_decisions(decisions, picks, http=None, post=None, api_call=None):
    """Carry out Yes/No decisions from the dashboard. Returns {repo: result} and the repos to re-check."""
    api_call = api_call or api
    out, recheck = {}, set()
    L = licenses()
    for repo, d in (decisions or {}).items():
        if (d or {}).get("state") != "pending":
            continue
        pk = picks.get(repo) or {}
        kind = d.get("kind") or pk.get("kind") or (L.get(repo) or {}).get("kind", "model")
        gate = gate_form(repo, kind, http=http)
        access = (L.get(repo) or {}).get("access")
        plan = decide_license(gate, d.get("decision"), access)
        res = {"decision": d.get("decision"), "action": plan["action"], "reason": plan["reason"], "gate": gate.get("mode"),
               "url": hub_url(repo, kind)}
        if plan["action"] == "skip":
            if pk.get("id") and pk.get("status") != "stashed":
                try:
                    api_call("/api/picks/status", "POST", {"id": pk["id"], "status": "skipped"})
                except Exception:
                    pass
            record_license(repo, kind, gate.get("gated", "manual"), "declined", gate=gate, decision="no")
            res["outcome"] = "skipped"
        elif plan["action"] == "submit":
            state, detail, url = request_access(repo, kind, gate, post=post)
            res["detail"] = detail
            if state == "external":
                gate = {**gate, "consent_url": url}
                res.update(outcome="needs_you", url=url, reason=f"{detail} Open it signed in, accept, then come back; the Mac re-checks every 15 minutes.")
            else:
                res["outcome"] = state
                if url:
                    res["url"] = url
            record_license(repo, kind, gate.get("gated", "manual"), access or "blocked", gate=gate, decision="yes")
            if state == "requested":
                recheck.add(repo)
        elif plan["action"] == "recheck":
            res["outcome"] = "rechecking"; recheck.add(repo)
        elif plan["action"] == "open_page":
            res["outcome"] = "needs_you"
            record_license(repo, kind, gate.get("gated", "manual"), access or "blocked", gate=gate, decision="yes")
        else:
            res["outcome"] = "nothing_to_do"
        log(f"license decision {repo}: {d.get('decision')} -> {plan['action']} ({res.get('outcome')})")
        out[repo] = res
    return out, recheck


def check_licenses(repos, kinds=None):
    """Re-check access for repos. kinds maps repo -> (kind, gated). Returns {repo: {access, was, kind, url}}."""
    kinds = kinds or {}
    L = licenses()
    out = {}
    for r in sorted(repos):
        kind, gated = kinds.get(r) or ((L.get(r) or {}).get("kind", "model"), (L.get(r) or {}).get("gated", "manual"))
        acc = hub_access(r, kind)
        extra = {}
        if acc != "granted" and not (L.get(r) or {}).get("gate"):
            extra["gate"] = gate_form(r, kind)
        was = record_license(r, kind, gated, acc, **extra)
        out[r] = {"access": acc, "was": was, "kind": kind, "url": hub_url(r, kind)}
    return out


LICENSE_RE = re.compile(r"Access denied|requires approval|gated repo|accept the (?:license|conditions)", re.I)


def needs_license(lines=None):
    """Repos whose latest download attempt in the log was refused because the Hugging Face license isn't accepted.
    A later successful download of the same repo clears it."""
    live = lines is None
    if live:
        try:
            lines = LOG.read_text(errors="ignore").splitlines()[-3000:]
        except OSError:
            lines = []
    blocked, cur = set(), None
    for l in lines:
        m = re.search(r" (?:downloading|updating) \w+ (\S+) ", l)
        if m:
            cur = m.group(1); continue
        if cur and LICENSE_RE.search(l):
            blocked.add(cur); cur = None
        elif cur and ("  stashed " in l or "  updated; previous" in l):
            blocked.discard(cur); cur = None
    if live:
        L = licenses()
        blocked = {r for r in blocked if (L.get(r) or {}).get("access") not in ("granted", "declined")}
        blocked |= {r for r, v in L.items() if v.get("access") == "blocked"}
    return blocked


def security_report(pick):
    """The stored scan report as a dict, or {} when missing or unreadable."""
    rep = pick.get("sec_report")
    if isinstance(rep, str):
        try:
            rep = json.loads(rep)
        except ValueError:
            return {}
    return rep if isinstance(rep, dict) else {}


def report_covers(rep, revision, include):
    """Whether a scan report is for exactly this commit and these files. A report that doesn't name its scope came from
    a Worker that inspected only the first GGUF of a repo, so it covers nothing."""
    rev, scope = rep.get("revision"), rep.get("scope")
    if not (isinstance(rev, str) and re.fullmatch(r"[0-9a-fA-F]{40}", rev) and rev.lower() == str(revision or "").lower()):
        return False
    if not isinstance(scope, dict) or "include" not in scope:
        return False
    graded = scope["include"] or []
    return isinstance(graded, list) and all(isinstance(g, str) for g in graded) and set(graded) == set(include or [])


def report_passes(rep, grade, revision, include):
    """An A or B passes, and so does a C the owner cleared on the dashboard, for this commit and these files only.
    D, F, E and ungraded never pass, whatever the report says."""
    if grade not in ("A", "B", "C") or not report_covers(rep, revision, include):
        return False
    if grade != "C":
        return True
    c = rep.get("cleared")
    return isinstance(c, dict) and c.get("grade") == "C" and report_covers({"revision": c.get("revision"), "scope": c}, revision, include)


def security_clear(pick):
    """Only models and datasets graded A/B (or a cleared C) for the exact revision and files the download pins may pass to a download
    command. Checked here as well as on the Worker, so a stale grade (the repo moved, or other files were chosen, after
    it was graded) never downloads."""
    if pick.get("kind") not in ("model", "dataset"):
        return True
    return report_passes(security_report(pick), pick.get("sec_grade"), pick.get("sha"), include_of(pick))


def security_hold_reason(pick):
    grade = pick.get("sec_grade") or "unscanned"
    if grade in ("A", "B"):
        return f"security grade {grade} is for another revision or other files; waiting for a new grade"
    return f"security grade {grade}; review required" + (": clear it on the dashboard's Scout page" if grade == "C" else "")


def security_preflight(repo, kind, revision, include=None):
    """Ask the Worker to grade files that are not an approved pick (an update, a companion file) right before fetching
    them. Returns None when clear, else why not. Anything but an A/B or a cleared C for this exact revision and file list is a hold."""
    if not re.fullmatch(r"[0-9a-fA-F]{40}", str(revision or "")):
        return "security grade unavailable; no exact revision to grade"
    try:
        rep = api("/api/picks/scan", "POST", {"repo": repo, "kind": kind, "revision": revision, "include": list(include or []) or None})
    except Exception as e:
        return f"security grade unavailable; held for review ({str(e)[:160]})"
    grade = rep.get("overall") if isinstance(rep, dict) else None
    if grade not in ("A", "B", "C"):
        return f"security grade {grade or 'unavailable'}; held for review"
    if grade == "C" and not rep.get("cleared"):
        return "security grade C; held for review: clear it on the dashboard's Scout page"
    if rep.get("repo") != repo or rep.get("kind") != kind or not report_passes(rep, grade, revision, include):
        return f"security grade {grade} is not for this revision and these files; held for review"
    return None


def plan_queue(picks, spent, cap, blocked=None):
    """Mirror fetch_approved's ordering and cap so the site can show what downloads now and what waits.
    Picks that need a license accepted on the Hub are listed as such and don't count toward the run's total."""
    blocked = needs_license() if blocked is None else blocked
    q, s = [], spent
    for p in picks:
        size = p.get("size_bytes") or 0
        if not security_clear(p):
            q.append({"repo": p["repo"], "kind": p["kind"], "bytes": size,
                      "when": security_hold_reason(p)}); continue
        if p["repo"] in blocked:
            q.append({"repo": p["repo"], "kind": p["kind"], "bytes": size, "when": "needs license"}); continue
        now = not (s + size > cap and not (s == 0 and size > cap))
        if now:
            s += size
        q.append({"repo": p["repo"], "kind": p["kind"], "bytes": size, "when": "now" if now else "next plug-in"})
    return q


def run_from_log(busy, procs=None, disk=None):
    """Rebuild the current run's progress from scout.log: done items, the item downloading now (measured on disk), what's left."""
    try:
        lines = LOG.read_text(errors="ignore").splitlines()[-600:]
    except OSError:
        return None
    starts = [i for i, l in enumerate(lines) if " A1 present (" in l]
    if not starts:
        return None
    seg = lines[starts[-1]:]
    when = lambda l: datetime.fromisoformat(l[:19]).astimezone().isoformat(timespec="seconds")
    run = {"started_at": when(seg[0]), "phase": "Reading the drive", "done": [], "current": None, "dl_started_at": None, "finished": False}
    for l in seg:
        if "update check:" in l:
            run["phase"] = "Checking stashed items for updates"
        elif " scan" in l and ("scan:" in l or "scan skipped" in l):
            run["phase"] = "Scanning Hugging Face for new picks"
        m = re.search(r" downloading (\w+) (\S+) @ \S+ -> (\S+) \(~([\d.]+) GB\)", l)
        u = re.search(r" updating (\w+) (\S+) \w+ -> \w+: .*?~([\d.]+) GB to download(?:, ([\d.]+) GB in all)?", l)
        if m:
            run["phase"] = "Downloading approved picks"
            run["current"] = {"repo": m.group(2), "kind": m.group(1), "action": "Downloading", "dest": m.group(3),
                              "total_bytes": float(m.group(4)) * 1e9, "started_at": when(l)}
            run["dl_started_at"] = run["dl_started_at"] or when(l)
        elif u:
            run["phase"] = "Updating stashed items"
            run["current"] = {"repo": u.group(2), "kind": u.group(1), "action": "Updating",
                              "total_bytes": float(u.group(4) or u.group(3)) * 1e9, "started_at": when(l)}
            run["dl_started_at"] = run["dl_started_at"] or when(l)
        s2 = re.search(r"  stashed ([\d.]+) GB", l)
        if (s2 or "  updated; previous" in l) and run["current"]:
            c = run["current"]
            run["done"].append({"repo": c["repo"], "bytes": float(s2.group(1)) * 1e9 if s2 else c["total_bytes"],
                                "what": "added" if s2 else "updated", "started_at": c["started_at"], "finished_at": when(l)})
            run["current"] = None
        if "  waiting:" in l:
            run["finished"] = True
    c = run["current"]
    disk = disk or disk_size
    if c and busy:
        live = last_progress(c["repo"]) if disk is disk_size else None
        if live and live.get("done_bytes") is not None:
            # The run itself reported moments ago: use that instead of walking the folder under the download.
            c.update({k: live[k] for k in ("done_bytes", "done_files", "total_files") if live.get(k) is not None})
        elif c.get("dest"):
            b = disk(STASH / c["dest"], 20) if disk is disk_size else disk(STASH / c["dest"])
            if b is not None:
                c["done_bytes"] = b
        else:
            # Updates download into a hidden staging folder; read it off the running `hf download`.
            try:
                sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gates"))
                from statusbar_probe import hf_downloads
                procs = hf_downloads() if procs is None else procs
            except Exception:
                procs = procs or []
            dl = next((x for x in procs if x["repo"] == c["repo"] and x.get("dest")), None)
            if dl:
                c["done_bytes"] = disk(Path(dl["dest"]))
                c["total_bytes"] = max(c.get("total_bytes") or 0, c["done_bytes"])
    if not busy:
        run["current"] = None
        run["finished"] = True
    return run


def queue_after(run, cap):
    """Approved picks still to come, split into this run (fits the cap) and the next plug-in."""
    try:
        picks = api("/api/picks?status=approved")
    except Exception:
        return []
    taken = {d["repo"] for d in run["done"]} | ({run["current"]["repo"]} if run.get("current") else set())
    spent = sum(d["bytes"] for d in run["done"]) + ((run.get("current") or {}).get("total_bytes") or 0)
    q, blocked = [], needs_license()
    for p in picks:
        if p["repo"] in taken:
            continue
        size = p.get("size_bytes") or 0
        if not security_clear(p):
            q.append({"repo": p["repo"], "kind": p["kind"], "bytes": size,
                      "when": security_hold_reason(p)}); continue
        if p["repo"] in blocked:
            q.append({"repo": p["repo"], "kind": p["kind"], "bytes": size, "when": "needs license"}); continue
        fits = spent + size <= cap
        if fits:
            spent += size
        q.append({"repo": p["repo"], "kind": p["kind"], "bytes": size, "when": "now" if fits else "next plug-in"})
    return q


def fetch_approved(spent=0):
    picks = api("/api/picks?status=approved&include_ok=1&security_ok=1")
    security_held = [p for p in picks if not security_clear(p)]
    for p in security_held:
        log(f"security hold {p.get('kind')} {p.get('repo')}: {security_hold_reason(p)}; not downloading")
    picks = [p for p in picks if security_clear(p)]
    who = sh(["hf", "auth", "whoami"])
    hf_logged_in = who.returncode == 0 and "Not logged in" not in (who.stdout + who.stderr)
    cap = float(ENV["RUN_CAP_GB"]) * 1e9
    floor = float(ENV["FREE_FLOOR_GB"]) * 1e9
    done, waiting = [], []
    # Held picks are reported with the run (dashboard and notification), not only in the log.
    waiting.extend((p["repo"], security_hold_reason(p)) for p in security_held)
    # If nothing has downloaded yet this plug-in, let one over-cap item go first so it isn't starved forever.
    if spent == 0:
        big = [p for p in picks if (p.get("size_bytes") or 0) > cap]
        if big:
            picks = [big[0]] + [p for p in picks if p is not big[0]]
    today = datetime.now().strftime("%Y-%m-%d")
    pins_file = STASH / "manifests/scout-pins.json"
    activity(force=True, phase="Downloading approved picks", queue=plan_queue(picks, spent, cap))
    for p in picks:
        dest = dest_for(p)
        if not dest or not inside_stash(dest):
            waiting.append((p["repo"], "no safe destination")); continue
        if "gated" in p.get("flags", []) and not hf_logged_in:
            waiting.append((p["repo"], "gated: run `hf auth login` once, then it downloads next mount")); continue
        gated = str(p.get("gated") or "false").lower()
        if gated not in ("false", "none", "") and p["kind"] in ("model", "dataset"):
            acc = hub_access(p["repo"], p["kind"])
            record_license(p["repo"], p["kind"], gated, acc)
            if acc == "blocked":
                waiting.append((p["repo"], f"needs license: accept the terms at {hub_url(p['repo'], p['kind'])}, then it downloads automatically"))
                activity(force=True, needs_license=sorted(needs_license() | {p["repo"]}),
                         queue=[{**q, "when": "needs license"} if q["repo"] == p["repo"] else q for q in ACT.get("queue", [])])
                continue
        size = p.get("size_bytes") or hub_size(p) or 0
        # A single item bigger than the cap still downloads when it is the first download of a plug-in.
        if spent + size > cap and not (spent == 0 and size > cap):
            waiting.append((p["repo"], f"over this run's {ENV['RUN_CAP_GB']} GB cap")); continue
        if free_bytes() - size < floor:
            waiting.append((p["repo"], f"would leave under {ENV['FREE_FLOOR_GB']} GB free")); continue

        log(f"downloading {p['kind']} {p['repo']} @ {(p.get('sha') or 'latest')[:10]} -> {dest.relative_to(STASH)} (~{size/1e9:.2f} GB)")
        ACT.setdefault("dl_started_at", datetime.now(timezone.utc).isoformat(timespec="seconds"))
        activity(force=True, current={"repo": p["repo"], "kind": p["kind"], "action": "Downloading", "total_bytes": size,
                                      "done_bytes": 0, "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                 queue=[q for q in ACT.get("queue", []) if q["repo"] != p["repo"]])
        if p["kind"] == "paper":
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".part")
            try:
                req = urllib.request.Request(f"https://arxiv.org/pdf/{p['repo']}", headers={"user-agent": "a1-scout-agent"})
                with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as fh:
                    shutil.copyfileobj(r, fh)
                tmp.rename(dest)
                ok = True
            except Exception as e:
                log(f"  paper failed: {e}"); ok = False
                if tmp.exists() and inside_stash(tmp):
                    tmp.unlink()  # our own partial file only
        elif p["kind"] == "code":
            if dest.exists():
                waiting.append((p["repo"], f"code/{dest.name} already exists on the A1")); continue
            r = git_clone(p, dest)
            ok = r.returncode == 0
            if not ok:
                log(f"  git clone failed: {(r.stderr or r.stdout)[-400:]}")
        else:
            args = keep_awake(["hf", "download", p["repo"], "--repo-type", p["kind"], "--local-dir", str(dest)])
            if p.get("sha"):
                args += ["--revision", p["sha"]]
            for g in include_of(p):
                args += ["--include", g]
            r = hf_download(args, dest, size)
            ok = r.returncode == 0
            if not ok:
                log(f"  hf download failed: {(r.stderr or r.stdout)[-400:]}")
        if not ok:
            said = (r.stderr or "") + (r.stdout or "") if p["kind"] not in ("paper", "code") else ""
            if gone_from_hub(said, p["repo"], p["kind"]):
                skipped = retire_pick(p)
                log(f"  {p['repo']} is no longer on Hugging Face (removed, renamed or made private)" + ("; pick skipped" if skipped else ""))
                waiting.append((p["repo"], "no longer on Hugging Face (removed, renamed or made private); skipped, nothing to download"
                                if skipped else "no longer on Hugging Face (removed, renamed or made private)"))
                continue
            refused = p["kind"] not in ("paper", "code") and LICENSE_RE.search((r.stderr or "") + (r.stdout or ""))
            waiting.append((p["repo"], f"needs license: accept the terms at https://huggingface.co/{p['repo']}, then it downloads next mount"
                            if refused else "download failed; retries next mount"))
            if refused:
                activity(force=True, needs_license=sorted(needs_license() | {p["repo"]}),
                         queue=[{**q, "when": "needs license"} if q["repo"] == p["repo"] else q for q in ACT.get("queue", [])])
            continue

        got, _ = walk_size(dest)
        spent += got
        (dest.parent / f"{dest.name}.verified" if dest.is_file() else dest / ".verified").write_text(json.dumps(
            {"repo": p["repo"], "kind": p["kind"], "revision": p.get("sha"), "bytes": got, "at": datetime.now().isoformat(timespec="seconds"), "by": "a1-scout"}))
        with (STASH / f"manifests/scout-{today}.sha256").open("a") as fh:
            fh.write("\n".join(sha256_lines(dest, STASH)) + "\n")
        try:
            pins = json.loads(pins_file.read_text()) if pins_file.exists() else []
        except Exception:
            pins = []
        pins.append({"repo": p["repo"], "type": p["kind"], "revision": p.get("sha"), "path": str(dest.relative_to(STASH)),
                     "bytes": got, "title": p.get("title"), "added": today, "score": p.get("score"),
                     **({"include": include_of(p)} if include_of(p) else {})})
        pins_file.write_text(json.dumps(pins, indent=2))
        api("/api/stashed", "POST", {"id": p["id"], "sha": p.get("sha"), "path": str(dest.relative_to(STASH)), "size_bytes": got})
        done.append((p["repo"], got))
        log(f"  stashed {got/1e9:.2f} GB")
        if p["kind"] == "model" and dest.is_dir():
            try:
                base = complete_whisper_processor(dest, p["repo"])
                if base:
                    log(f"  added Whisper processor files from {base} so it loads offline")
            except Exception as e:
                log(f"  processor check skipped: {e}")
        activity(force=True, current=None, done=(ACT.get("done") or []) + [{"repo": p["repo"], "bytes": got, "what": "added"}])
    return done, waiting


WHISPER_PROCESSOR_FILES = ["preprocessor_config.json", "tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt",
                           "normalizer.json", "added_tokens.json", "special_tokens_map.json", "generation_config.json"]


def _hf_json(url):
    st, body = _hf_http(url)
    return json.loads(body) if st == 200 else None


def _hf_get_file(url, out: Path):
    req = urllib.request.Request(url, headers=hf_headers())
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            tmp = out.with_name(out.name + ".part")
            tmp.write_bytes(r.read())
            tmp.rename(out)
            return True
    except Exception:
        return False


def retry_held_processors():
    """Processor files held by their base's grade are asked for again each run, so clearing the grade is enough."""
    for path, repo in list(load_state().get("processor_held", {}).items()):
        s = load_state(); s["processor_held"].pop(path, None); save_state(s)    # held again: put back below
        dest = STASH / path
        if not dest.is_dir() or not inside_stash(dest):
            continue
        try:
            base = complete_whisper_processor(dest, repo)
            if base:
                log(f"added Whisper processor files from {base} to {path}")
        except Exception as e:
            log(f"processor check skipped: {e}")
            s = load_state(); s.setdefault("processor_held", {})[path] = repo; save_state(s)


def complete_whisper_processor(dest: Path, repo, get_json=None, get_file=None, preflight=None):
    """Whisper repos converted with mlx-audio (model.safetensors + tiktoken) ship without the processor files mlx-audio
    loads (preprocessor_config.json, tokenizer, normalizer), so they fail offline. Fetch those small files from the
    repo's base model at a pinned revision, once that base passes the same security grade as any download. Only adds files; never overwrites or deletes. Returns the base repo or None."""
    get_json, get_file = get_json or _hf_json, get_file or _hf_get_file
    if not dest.is_dir() or (dest / "preprocessor_config.json").exists():
        return None
    if (dest / "weights.safetensors").exists() or (dest / "weights.npz").exists():
        return None                       # mlx_whisper layout: carries its own mel filters and tokenizer
    try:
        cfg = json.loads((dest / "config.json").read_text())
    except Exception:
        return None
    if "whisper" not in repo.lower() and cfg.get("model_type") != "whisper":
        return None
    info = get_json(f"{HF_SITE}/api/models/{repo}") or {}
    base = ((info.get("cardData") or {}).get("base_model"))
    base = base[0] if isinstance(base, list) and base else base
    if not isinstance(base, str) or "/" not in base:
        return None
    rev = (get_json(f"{HF_SITE}/api/models/{base}") or {}).get("sha")
    held = (preflight or security_preflight)(base, "model", rev, WHISPER_PROCESSOR_FILES)
    if held:
        log(f"  processor files from {base} not fetched: {held}")
        s = load_state(); s.setdefault("processor_held", {})[str(dest.relative_to(STASH)) if dest.is_relative_to(STASH) else str(dest)] = repo; save_state(s)
        return None
    got = [f for f in WHISPER_PROCESSOR_FILES
           if not (dest / f).exists() and get_file(f"{HF_SITE}/{base}/resolve/{rev}/{f}", dest / f)]
    if "preprocessor_config.json" not in got:
        return None
    (dest / ".processor-source.json").write_text(json.dumps({"source": base, "revision": rev, "files": got,
        "why": "processor files mlx-audio needs; the converted repo ships only weights and tiktoken"}))
    return base


def add_pin(entry):
    pins_file = STASH / "manifests/scout-pins.json"
    try:
        pins = json.loads(pins_file.read_text()) if pins_file.exists() else []
    except Exception:
        pins = []
    pins.append(entry)
    pins_file.write_text(json.dumps(pins, indent=2))


# ---------------------------------------------------------------- updates of what's already stashed

DOCS_ONLY = re.compile(r"(\.(md|txt|png|jpe?g|gif|svg|webp)$|^\.gitattributes$|(^|/)LICEN[CS]E)", re.I)
KIND_OF = {"models": "model", "datasets": "dataset", "spaces": "space"}


COMMIT_SAMPLE = 25      # .metadata files read to learn a folder's revision


def cached_commit(d: Path):
    """The commit `hf download --local-dir` recorded for this folder (first line of a .metadata file).
    Reads a sample and stops: every file of one download records the same commit, and a dataset of 100,000+
    files has as many .metadata files, which took the update check over ten minutes to read on the exFAT A1."""
    seen, read = {}, 0
    root = d / ".cache/huggingface/download"
    for r, _, fs in os.walk(root) if root.is_dir() else []:
        for f in fs:
            if not f.endswith(".metadata"):
                continue
            try:
                c = (Path(r) / f).read_text().splitlines()[0].strip()
                if re.fullmatch(r"[0-9a-f]{40}", c):
                    seen[c] = seen.get(c, 0) + 1
            except Exception:
                pass
            read += 1
            if read >= COMMIT_SAMPLE:
                return max(seen, key=seen.get) if seen else None
    return max(seen, key=seen.get) if seen else None


def guess_repo(d: Path, kind, sha):
    """For folders stashed by hand: find the Hub repo whose history contains the cached commit."""
    cands = []
    try:
        txt = (d / "README.md").read_text(errors="ignore")
        cands += re.findall(r"\b((?:mlx-community|lmstudio-community|unsloth|bartowski)/[\w.\-]+)", txt)
    except OSError:
        pass
    cands += [f"mlx-community/{d.name}"]
    for c in dict.fromkeys(cands):
        if c.split("/")[-1].lower() != d.name.lower():
            continue
        try:
            hub(f"/{kind}s/{c}/revision/{sha}")
            return c
        except Exception:
            continue
    return None


def tracked_items(catalog):
    prov = provenance()
    items, untracked, adopted = [], [], []
    for c in catalog["categories"]:
        for i in c["items"]:
            kind = KIND_OF.get(i["path"].split("/")[0])
            if not kind:
                continue
            d = STASH / i["path"]
            if not d.is_dir():
                continue
            p = prov.get(i["path"].strip("/")) or {}
            repo, rev = p.get("repo"), p.get("revision")
            if repo and "/" in repo and not rev:
                rev = cached_commit(d)
            if not repo:
                sha = cached_commit(d)
                repo = guess_repo(d, kind, sha) if sha else None
                if repo:
                    rev = sha
                    adopted.append({"repo": repo, "type": kind, "revision": sha, "path": i["path"], "added": datetime.now().strftime("%Y-%m-%d"), "adopted": True})
            if repo and rev:
                items.append({"repo": repo, "kind": kind, "revision": rev, "path": i["path"].strip("/"), "bytes": i["bytes"],
                              "include": include_of(p)})
            else:
                untracked.append(i["path"])
    return items, untracked, adopted


def check_updates(catalog):
    """Compare each stashed Hub item with the Hub's current revision. Returns (report, plans to download)."""
    items, untracked, adopted = tracked_items(catalog)
    for a in adopted:
        add_pin(a)  # remember hand-stashed folders we traced to a Hub repo, so they're tracked from now on
        log(f"update check: traced {a['path']} to {a['repo']} @ {a['revision'][:7]}")
    st = load_state()
    docs_seen = st.get("docs_only_seen", {})
    report = {"checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "tracked": len(items), "current": 0,
              "untracked": len(untracked), "updated": [], "waiting": [], "docs_only": [], "successors": [], "errors": []}
    plans = []
    report["settling"] = []
    settle = float(ENV["SETTLE_HOURS"]) * 3600
    for i, it in enumerate(items):
        activity(check={"done": i, "total": len(items), "repo": it["repo"]})
        try:
            info = hub(f"/{it['kind']}s/{it['repo']}")
            new = info.get("sha")
        except Exception as e:
            report["errors"].append({"repo": it["repo"], "error": str(e)[:120]}); continue
        if not new or new == it["revision"] or docs_seen.get(it["path"]) == new:
            report["current"] += 1; continue
        # A repo that changed recently may be mid-release (dozens of upload commits in an hour). Wait for it to go quiet,
        # unless an update for this item is already staged, in which case finish it.
        try:
            age = time.time() - datetime.fromisoformat(str(info.get("lastModified")).replace("Z", "+00:00")).timestamp()
        except Exception:
            age = settle
        if age < settle and not staged_update(STASH / it["path"]):
            report["settling"].append({"repo": it["repo"], "to": new, "quiet_hours": round(age / 3600, 1), "needs_hours": float(ENV["SETTLE_HOURS"])})
            continue
        try:
            new_t = hub_tree(it["kind"], it["repo"], new)
        except Exception as e:
            report["errors"].append({"repo": it["repo"], "error": f"tree: {str(e)[:100]}"}); continue
        try:
            old_t = hub_tree(it["kind"], it["repo"], it["revision"])
        except Exception:
            old_t = {}  # old revision gone from history: treat every file as changed
        if it.get("include"):  # partial pins only care about the files they asked for
            keep = lambda t: {f: v for f, v in t.items() if any(fnmatch.fnmatch(f, g) for g in it["include"])}
            new_t, old_t = keep(new_t), keep(old_t)
        changed = [f for f, v in new_t.items() if old_t.get(f, (None,))[0] != v[0]]
        removed = [f for f in old_t if f not in new_t]
        if not changed and not removed:
            report["current"] += 1; docs_seen[it["path"]] = new; continue
        if all(DOCS_ONLY.search(f) for f in changed + removed):
            report["docs_only"].append({"repo": it["repo"], "from": it["revision"], "to": new, "files": (changed + removed)[:5]})
            docs_seen[it["path"]] = new; continue
        plans.append({**it, "new": new, "new_tree": new_t, "changed": changed,
                      "download_bytes": sum(new_t[f][1] for f in changed), "total_bytes": sum(v[1] for v in new_t.values())})
    st["docs_only_seen"] = docs_seen
    save_state(st)
    return report, plans


def staged_update(src):
    """An earlier, unfinished update download for this item (.<name>.updating-<sha7> beside it), if any."""
    found = sorted(src.parent.glob(f".{src.name}.updating-*"), key=lambda d: d.stat().st_mtime)
    return found[-1] if found and found[-1].is_dir() else None


def apply_update(pl, report, spent, cap, floor):
    """Download the new revision beside the old one, then move the old one to stash/versions/ and the new one into place."""
    src = STASH / pl["path"]
    new7, old7 = pl["new"][:7], pl["revision"][:7]
    wait = lambda why: report["waiting"].append({"repo": pl["repo"], "from": pl["revision"], "to": pl["new"], "why": why})
    if pl["kind"] in ("model", "dataset"):
        held = security_preflight(pl["repo"], pl["kind"], pl["new"], pl.get("include"))
        if held:
            wait(held); return 0
    if spent + pl["download_bytes"] > cap:
        wait(f"{pl['download_bytes']/1e9:.1f} GB to download; over this run's {ENV['RUN_CAP_GB']} GB cap"); return 0
    if free_bytes() - pl["total_bytes"] < floor:
        wait(f"would leave under {ENV['FREE_FLOOR_GB']} GB free"); return 0
    tmp = src.parent / f".{src.name}.updating-{new7}"
    prev = STASH / "versions" / src.parent.relative_to(STASH) / f"{src.name}@{old7}"
    if not (inside_stash(tmp) and inside_stash(prev)) or prev.exists():
        wait("no safe place for the old copy"); return 0
    log(f"updating {pl['kind']} {pl['repo']} {old7} -> {new7}: {len(pl['changed'])} changed files, ~{pl['download_bytes']/1e9:.2f} GB to download, {pl['total_bytes']/1e9:.2f} GB in all")
    staged = staged_update(src)
    if staged and staged != tmp and not tmp.exists() and inside_stash(staged):
        # Resume an interrupted download aimed at an older revision: hf keeps every file whose etag still matches.
        log(f"  resuming staged download {staged.name} ({walk_size(staged)[0]/1e9:.1f} GB already here)")
        os.rename(staged, tmp)
    tmp.mkdir(parents=True, exist_ok=True)
    # Seed unchanged files (and hf's download metadata) from the old copy so only changed files come over the network.
    for f, (oid, size) in pl["new_tree"].items():
        if f in pl["changed"]:
            continue
        a, b = src / f, tmp / f
        # Only large files are worth copying: on exFAT, thousands of small copies are slower than re-downloading them.
        if size >= 50e6 and a.is_file() and not b.exists() and a.stat().st_size == size:
            b.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(a, b)
            ma = src / ".cache/huggingface/download" / f"{f}.metadata"
            if ma.is_file():
                mb = tmp / ".cache/huggingface/download" / f"{f}.metadata"
                mb.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ma, mb)
    ACT.setdefault("dl_started_at", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    activity(force=True, phase="Updating stashed items", current={"repo": pl["repo"], "kind": pl["kind"], "action": "Updating",
             "total_bytes": pl["total_bytes"], "done_bytes": walk_size(tmp)[0], "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    r = hf_download(keep_awake(["hf", "download", pl["repo"], "--repo-type", pl["kind"], "--revision", pl["new"], "--local-dir", str(tmp)])
                    + [a for g in pl.get("include") or [] for a in ("--include", g)], tmp, pl["total_bytes"])
    if r.returncode != 0:
        log(f"  hf download failed: {(r.stderr or r.stdout)[-300:]}")
        wait("download failed; resumes next mount"); return 0
    missing = [f for f, (_, size) in pl["new_tree"].items() if not (tmp / f).is_file() or (tmp / f).stat().st_size != size]
    if missing:
        wait(f"{len(missing)} files incomplete; resumes next mount"); return 0
    prev.parent.mkdir(parents=True, exist_ok=True)
    os.rename(src, prev)     # keep the old version
    os.rename(tmp, src)      # new version takes the usual path, so scripts and the map keep working
    got, _ = walk_size(src)
    (src / ".verified").write_text(json.dumps({"repo": pl["repo"], "kind": pl["kind"], "revision": pl["new"], "bytes": got,
                                               "updated_from": pl["revision"], "at": datetime.now().isoformat(timespec="seconds"), "by": "a1-scout"}))
    today = datetime.now().strftime("%Y-%m-%d")
    with (STASH / f"manifests/scout-{today}.sha256").open("a") as fh:
        fh.write("\n".join(sha256_lines(src, STASH)) + "\n")
    add_pin({"repo": pl["repo"], "type": pl["kind"], "revision": pl["new"], "path": pl["path"], "bytes": got, "added": today,
             "updated_from": pl["revision"], "previous_path": str(prev.relative_to(STASH)),
             **({"include": pl["include"]} if pl.get("include") else {})})  # or the next update would fetch the whole repo
    report["updated"].append({"repo": pl["repo"], "from": pl["revision"], "to": pl["new"], "bytes": got, "previous_path": str(prev.relative_to(STASH))})
    log(f"  updated; previous version kept at {prev.relative_to(STASH)}")
    activity(force=True, current=None, done=(ACT.get("done") or []) + [{"repo": pl["repo"], "bytes": got, "what": "updated"}])
    return pl["download_bytes"]


VER = re.compile(r"^([A-Za-z][A-Za-z_]*-?)(\d+(?:\.\d+)*)(-.+)$")


def vt(v):
    return tuple(int(x) for x in v.split("."))


def norm_rest(r):
    return re.sub(r"-mlx(?=-|$)", "", r.lower())  # "-4B-MLX-4bit" and "-4B-4bit" are the same model, two naming styles


def find_successors(items, report):
    """Newer releases of stashed model families: same author, family, size and quant, higher version number."""
    have = {}
    for it in items:
        if it["kind"] != "model":
            continue
        author, name = it["repo"].split("/", 1)
        m = VER.match(name)
        if m:
            key = (author, m.group(1).lower(), norm_rest(m.group(3)))
            have[key] = max(have.get(key, (0,)), vt(m.group(2)))
    for (author, fam, rest), best in have.items():
        try:
            q = urllib.parse.urlencode({"author": author, "search": rest.lstrip("-"), "sort": "createdAt", "direction": -1, "limit": 100})
            res = hub(f"/models?{q}")
        except Exception:
            continue
        top = None
        for r in res:
            m = VER.match(r["id"].split("/", 1)[1])
            if m and m.group(1).lower() == fam and norm_rest(m.group(3)) == rest and vt(m.group(2)) > best and (not top or vt(m.group(2)) > top[0]):
                top = (vt(m.group(2)), r["id"])
        if not top:
            continue
        of = next(it["repo"] for it in items if it["kind"] == "model" and it["repo"].lower().startswith(author.lower() + "/" + fam)
                  and norm_rest(it["repo"]).endswith(rest))
        approve = ENV["AUTO_SUCCESSORS"] == "on"
        try:
            res = api("/api/picks/add", "POST", {"repo": top[1], "kind": "model", "theme": "code" if "coder" in rest else "agents",
                                                  "source": "newer release", "note": f"successor of {of.split('/')[-1]}",
                                                  "status": "approved" if approve else "new"})
            if res.get("already") != "stashed":
                report["successors"].append({"repo": top[1], "of": of, "approved": approve})
                log(f"newer release: {top[1]} (successor of {of}){' - auto-approved' if approve else ''}")
        except Exception as e:
            report["errors"].append({"repo": top[1], "error": str(e)[:120]})


# ---------------------------------------------------------------- runs

def push_profile(catalog):
    r = sh(["gh", "repo", "list", ENV["ORG"], "--limit", "500", "--json", "name,description,pushedAt"], timeout=120)
    repos = json.loads(r.stdout) if r.returncode == 0 else []
    if not repos:
        log(f"gh repo list failed: {r.stderr.strip()[:200]}")
    res = api("/api/profile", "POST", {"repos": repos, "inventory": inventory_from(catalog), "free_bytes": free_bytes()})
    log(f"profile pushed: {res.get('repos')} repos, {res.get('inventory')} inventory names")


def log_read(catalog):
    r = catalog.get("read") or {}
    log(f"drive read in {r.get('seconds')} s: {r.get('measured')} items measured, {r.get('cached')} from the size cache"
        + (" (full re-measure)" if r.get("full") else ""))


def push_catalog(catalog):
    res = api("/api/catalog", "POST", json.dumps(catalog), raw=True)
    log(f"catalog pushed: {sum(len(c['items']) for c in catalog['categories'])} items, {res.get('bytes')} bytes")


def run_updates(catalog, dry=False):
    report, plans = check_updates(catalog)
    log(f"update check: {report['tracked']} tracked, {report['current']} current, {len(plans)} with new files, "
        f"{len(report['docs_only'])} docs-only, {len(report.get('settling', []))} settling, {report['untracked']} untraceable")
    for st_ in report.get("settling", []):
        log(f"  settling: {st_['repo']} changed {st_['quiet_hours']} h ago; updates after {st_['needs_hours']:.0f} quiet hours")
    spent = 0
    cap, floor = float(ENV["RUN_CAP_GB"]) * 1e9, float(ENV["FREE_FLOOR_GB"]) * 1e9
    for pl in sorted(plans, key=lambda x: x["download_bytes"]):
        if dry or ENV["AUTO_UPDATES"] != "on":
            report["waiting"].append({"repo": pl["repo"], "from": pl["revision"], "to": pl["new"],
                                      "why": f"dry run: {len(pl['changed'])} files, {pl['download_bytes']/1e9:.2f} GB" if dry else "auto-updates off"})
            continue
        spent += apply_update(pl, report, spent, cap, floor)
    items, _, _ = tracked_items(catalog)
    if not dry:
        find_successors(items, report)
    return report, spent


def wait_for_drive(timeout=20, poll=30):
    """Read the stash once in a side thread before the run touches it. The first time a background job's Python reads a
    removable drive, macOS shows an "allow access" prompt on that Mac's screen and the read blocks until someone answers;
    without this the dashboard sits on "Reading the drive" with no hint why. Returns once the read goes through."""
    done = threading.Event()

    def probe():
        try:
            os.listdir(STASH)
        except Exception:
            pass
        done.set()
    threading.Thread(target=probe, daemon=True).start()
    if done.wait(timeout):
        return
    who = machine()[1].split(" · ")[0]
    if LINUX:
        reason, hint = "io", f"Reading the A1 on {who} isn't responding. Check that the drive is mounted and readable."
    else:
        reason, hint = "permission", (f"macOS is asking for permission to read the A1. On {who}'s screen, click Allow "
                                      f"(or turn on Removable Volumes for Python in System Settings > Privacy & Security > Files & Folders).")
    log(f"waiting on the drive: {hint}")
    notify("A1 Scout is waiting", hint)
    activity(force=True, phase="Waiting for permission to read the A1" if reason == "permission" else "Waiting for the drive",
             blocked={"reason": reason, "hint": hint, "since": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    while not done.wait(poll):
        activity(force=True)  # keep the post fresh so the dashboard keeps showing the hint
    log("drive readable; continuing")
    activity(force=True, phase="Reading the drive", blocked=None)


def run_mounted(trigger):
    from workflow_tracing import Trace
    t = Trace("a1-scout.scout", "a1-scout", Path(__file__).resolve().parents[1])
    try:
        with t.span("a1-scout.scout"):
            return _run_mounted_traced(trigger, t)
    finally:
        t.export()


def _run_mounted_traced(trigger, trace):
    log(f"A1 present ({trigger}); stash at {STASH}")
    ACT.clear()
    activity(force=True, state="running", trigger=trigger, started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
             phase="Reading the drive", current=None, queue=[], done=[], waiting=[], summary=None, blocked=None)
    with trace.span("drive.detect"):
        wait_for_drive()
    catalog = build_catalog(progress=lambda section, i, n, files: activity(
        phase=f"Reading the drive · {section} {i} of {n}" + (f" · {files:,} files" if files else "")))
    log_read(catalog)
    push_catalog(catalog)
    push_profile(catalog)
    if STASH.is_dir() and not os.access(STASH, os.W_OK):
        # macOS can mount the A1 read-only. Every write then fails, so stop here instead of retrying on each mount.
        hint = "The A1 is mounted read-only, so nothing can be written to it. Check the drive or its enclosure, then plug it in again."
        log("A1 is read-only; skipping updates, downloads and the scan")
        notify("A1 Scout", hint)
        activity(force=True, state="idle", phase="The A1 is read-only", current=None, queue=[], summary=hint)
        s = load_state(); s["last_mount_run"] = time.time(); save_state(s)
        return
    activity(force=True, phase="Checking stashed items for updates", needs_license=sorted(needs_license()))
    report, spent = run_updates(catalog)
    activity(force=True, phase="Scanning Hugging Face for new picks", current=None, check=None)
    with trace.span("hf.search"):
        scan = api(f"/api/scan?if_stale=1&min_hours={ENV['SCAN_MIN_HOURS']}&trigger={trigger}", "POST")
    if "skipped" in scan:
        log(f"scan skipped: {scan['skipped']}")
    else:
        log(f"scan: {scan.get('candidates')} candidates, {scan.get('new_picks')} new, {scan.get('auto_approved')} auto-approved, errors={len(scan.get('errors', []))}")
    with trace.span("stash.download"):
        done, waiting = fetch_approved(spent)
        retry_held_processors()
    if done or report["updated"]:
        catalog = build_catalog()
        push_catalog(catalog)
    try:
        api("/api/updates", "POST", report)
    except Exception as e:
        log(f"updates report not sent: {e}")
    st = api("/api/state")
    new = (st.get("counts") or {}).get("new", 0)
    parts = []
    if report["updated"]:
        parts.append(f"Updated {len(report['updated'])}: " + ", ".join(u["repo"].split("/")[-1] for u in report["updated"][:3]))
    if report["successors"]:
        parts.append(f"{len(report['successors'])} newer release(s) found")
    if done:
        parts.append(f"Added {len(done)} ({sum(b for _, b in done)/1e9:.1f} GB): " + ", ".join(r.split('/')[-1] for r, _ in done[:3]))
    if waiting:
        parts.append(f"{len(waiting)} approved waiting")
    parts.append(f"{new} new picks to review")
    notify("A1 Scout", " · ".join(parts))
    for r, why in waiting:
        log(f"  waiting: {r} ({why})")
    activity(force=True, state="idle", phase="Finished", current=None, queue=[],
             finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), summary=" · ".join(parts),
             waiting=[{"repo": r, "why": why} for r, why in waiting])
    s = load_state(); s["last_mount_run"] = time.time(); save_state(s)


def license_heartbeat(resp, present, busy):
    """Re-check gated repos when the dashboard asks (Check access) or every 15 minutes while any is blocked.
    When access comes through, approve the pick (accepting the license is the intent) and start a run if the A1 is idle."""
    lc = (resp or {}).get("license_check")
    asked = bool(lc and lc.get("state") == "pending")
    decisions = {r: d for r, d in ((resp or {}).get("license_decisions") or {}).items() if (d or {}).get("state") == "pending"}
    blocked = needs_license()
    st = load_state()
    if not asked and not decisions and not (blocked and time.time() - st.get("license_checked_at", 0) > 900):
        return
    try:
        picks = {p["repo"]: p for p in api("/api/picks")}
    except Exception:
        picks = {}
    decided, recheck = apply_decisions(decisions, picks) if decisions else ({}, set())
    if recheck:
        time.sleep(3)   # gates that grant on acknowledgement take a moment to show up as access
    blocked = needs_license()
    repos = blocked | set((lc or {}).get("repos") or []) | recheck
    kinds = {r: (picks[r]["kind"], str(picks[r].get("gated"))) for r in repos if r in picks}
    res = check_licenses(repos, kinds)
    st = load_state(); st["license_checked_at"] = time.time(); save_state(st)
    newly = [r for r, v in res.items() if v["access"] == "granted" and v["was"] != "granted"]
    started = False
    for r in newly:
        pk = picks.get(r)
        if pk and pk.get("status") in ("new", "skipped"):
            try:
                api("/api/picks/status", "POST", {"id": pk["id"], "status": "approved"})
            except Exception:
                pass
    if newly:
        log(f"license granted: {', '.join(newly)}")
        if present and not busy:
            s2 = load_state(); s2.pop("last_mount_run", None); s2["next_trigger"] = "license"; save_state(s2)
            started = start_mount_run()[0]
        notify("A1 Scout", f"Access granted: {', '.join(x.split('/')[-1] for x in newly)} · "
               + ("downloading now" if started else "downloads on the next plug-in"))
    if asked:
        try:
            api("/api/license-check/ack", "POST", {"results": res, "started": started})
        except Exception:
            pass
    if decided:
        for r, v in decided.items():
            v["access"] = (res.get(r) or {}).get("access") or (licenses().get(r) or {}).get("access")
            if v.get("outcome") == "requested" and v["access"] == "granted":
                v["outcome"] = "granted"
        try:
            api("/api/license-decision/ack", "POST", {"results": decided, "started": started})
        except Exception:
            pass


# ---------- coding sessions ----------
# Every Mac with the agent (A1 plugged in or not) reads its own Claude and Codex history with the Scout connector's
# reader and privacy filter (agent/scout-connect, Node), uploads the summaries, then advances its own cursor.
# Only counts and names leave the Mac: tools, commands, languages, packages, models, tokens. Never prompts, code or paths.
SESSIONS_HOME = STATE_DIR / "scout-sessions"
SESSIONS_JS = Path(__file__).resolve().parent / "scout-connect" / "sessions.mjs"


def find_node():
    import glob
    cands = [ENV.get("NODE_BIN"), str(HOME / ".local/bin/node"), "/opt/homebrew/bin/node", "/usr/local/bin/node", str(HOME / ".volta/bin/node")]
    cands += sorted(glob.glob(str(HOME / ".nvm/versions/node/*/bin/node")), reverse=True) + [shutil.which("node")]
    for c in cands:
        if not c or not os.path.exists(c):
            continue
        try:
            v = subprocess.run([c, "-v"], capture_output=True, text=True, timeout=10).stdout.strip()
            if int(v.lstrip("v").split(".")[0]) >= 18:
                return c
        except Exception:
            continue
    return None


def start_sessions_sync(trigger, transcripts=False):
    """Run the sync in its own process so the heartbeat keeps checking in every minute."""
    with open(LOG, "a") as out:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "sessions", trigger] + (["--transcripts"] if transcripts else []), stdout=out, stderr=out,
                         stdin=subprocess.DEVNULL, start_new_session=True)


def sessions_heartbeat(orders):
    if not (orders or {}).get("on"):
        return
    st = load_state()
    forced = orders.get("force_at") and orders["force_at"] != st.get("sessions_forced")
    due = time.time() - st.get("sessions_at", 0) > float(orders.get("every_min") or 15) * 60
    if not (forced or due):
        return
    if forced:
        st["sessions_forced"] = orders["force_at"]
    st["sessions_at"] = time.time(); save_state(st)
    transcripts = bool(orders.get("transcripts"))
    # The first sync after full transcripts are turned on sends every session's transcript, not just the changed ones.
    backfill = transcripts and st.get("transcripts_backfilled_at") is None
    start_sessions_sync("all" if backfill else "now" if forced else "loop", transcripts)


def put_file(path, file, ctype="application/gzip"):
    with open(file, "rb") as fh:
        data = fh.read()
    req = urllib.request.Request(ENV["SCOUT_URL"].rstrip("/") + path, data=data, method="PUT", headers={
        "authorization": f"Bearer {ENV['SCOUT_TOKEN']}", "content-type": ctype, "user-agent": "a1-scout-agent"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read() or b"{}")


def sync_sessions(trigger="loop", transcripts=False):
    lock = open(STATE_DIR / "sessions.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("a session sync is already running"); return
    host, t0 = host_id(), time.time()
    run_id = time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + "-" + os.urandom(3).hex()
    started = datetime.now(timezone.utc).isoformat()

    def report(state, **kw):
        try:
            api("/api/sessions/run", "POST", {"run_id": run_id, "host": host, "started": started, "trigger": trigger, "state": state,
                                             "duration_ms": int((time.time() - t0) * 1000), **kw})
        except Exception as e:
            log(f"sessions: couldn't report the run: {e}")
        log(f"sessions {trigger}: {state} {json.dumps({k: v for k, v in kw.items() if k != 'skipped'})}")

    node = find_node()
    if not node:
        return report("failed", note="Node 18 or newer isn't installed on this Mac (looked in ~/.local/bin, Homebrew, Volta and nvm; set NODE_BIN in scout.env)")
    SESSIONS_HOME.mkdir(parents=True, exist_ok=True)
    args = [node, str(SESSIONS_JS)] + (["--all"] if trigger == "all" else []) + (["--transcripts"] if transcripts else [])
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=900, env={**os.environ, "SCOUT_HOME": str(SESSIONS_HOME)})
    except subprocess.TimeoutExpired:
        return report("failed", note="reading the session logs took over 15 minutes")
    if p.returncode:
        return report("failed", note=(p.stderr.strip() or "the session reader failed")[-280:])
    out = json.loads(p.stdout)
    stored, parts = 0, out.get("bundles") or []
    try:
        for i, b in enumerate(parts):
            stored += (api("/api/sessions/upload", "POST", {"host": host, "run_id": run_id, "part": i, "bundle": b}) or {}).get("stored", 0)
    except Exception as e:
        return report("failed", note=f"upload stopped: {e}"[:280], sessions=out.get("sessions", 0), stored=stored, files_scanned=out.get("files_scanned", 0))
    # Full transcripts (only when turned on): one gzipped, credential-scrubbed file per session.
    sent, skipped_t, t_bytes, redacted, t_err = 0, 0, 0, 0, None
    for t in out.get("transcripts") or []:
        if not t.get("path"):
            skipped_t += 1; continue
        try:
            if not t_err:
                q = urllib.parse.urlencode({"source": t["source"], "digest": t["digest"], "host": host, "bytes": t.get("bytes", 0), "redacted": t.get("redacted", 0)})
                put_file(f"/api/sessions/transcript?{q}", t["path"])
                sent += 1; t_bytes += t.get("gz_bytes", 0); redacted += t.get("redacted", 0)
        except Exception as e:
            t_err = f"transcript upload stopped after {sent}: {e}"[:280]
        finally:
            try: os.remove(t["path"])
            except OSError: pass
    if t_err:
        return report("failed", note=t_err, sessions=out.get("sessions", 0), stored=stored, files_scanned=out.get("files_scanned", 0), transcripts=sent)
    # The cursor only moves once the Worker has everything, so a failed upload is retried on the next loop.
    cur_p = SESSIONS_HOME / "cursor.json"
    try:
        cur = json.loads(cur_p.read_text())
    except Exception:
        cur = {}
    cur.update(out.get("seen") or {})
    cur_p.write_text(json.dumps(cur)); os.chmod(cur_p, 0o600)
    if transcripts and trigger == "all":
        st = load_state(); st["transcripts_backfilled_at"] = time.time(); save_state(st)
    report("done" if out.get("sessions") else "up_to_date", sessions=out.get("sessions", 0), stored=stored,
           files_scanned=out.get("files_scanned", 0), skipped=out.get("skipped") or {}, parts=len(parts),
           **({"transcripts": sent, "transcript_mb": round(t_bytes / 1e6, 1), "redacted": redacted, "transcripts_skipped": skipped_t} if transcripts else {}))


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "now"
    if mode == "sessions":
        STATE_DIR.mkdir(exist_ok=True)
        rest = [a for a in sys.argv[2:] if not a.startswith("--")]
        return sync_sessions(rest[0] if rest else "now", "--transcripts" in sys.argv)
    STATE_DIR.mkdir(exist_ok=True)
    if mode == "speed-republish":
        # Saved Speed Lab rows only: nothing is measured, so this needs neither the A1 nor a model. Rows the Worker
        # already stores are skipped by uid (agent/speed_republish.py).
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import speed_republish
        return speed_republish.main(sys.argv[2:], sys.modules[__name__])
    if mode == "heartbeat":
        # Every minute (launchd on macOS, cron on Linux): tell the site whether the A1 is plugged in and whether a run is busy.
        present = a1_present()
        if LINUX:
            present = linux_plug_watch(present)
        busy = False
        with open(LOCK, "a") as probe:
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB); fcntl.flock(probe, fcntl.LOCK_UN)
            except BlockingIOError:
                busy = True
        logrun = run_from_log(busy) if present else None
        if logrun and busy:
            logrun["queue"] = queue_after(logrun, float(ENV["RUN_CAP_GB"]) * 1e9)
        bar_check = None
        if present:
            try:
                sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gates"))
                import statusbar_probe
                bar_check = statusbar_probe.probe(A=sys.modules[__name__])
                st = load_state()
                if bar_check["failed"] != st.get("bar_check_failed", []):
                    log(f"status bar gate: {'PASS' if bar_check['ok'] else 'FAIL ' + ', '.join(bar_check['failed'])}")
                    st["bar_check_failed"] = bar_check["failed"]; save_state(st)
            except Exception as e:
                bar_check = {"ok": None, "failed": [], "error": f"{type(e).__name__}: {e}"[:200]}
        attached = present or a1_attached()
        # The Tailnet's device list rides along every 10 minutes (Bench's device menu); this device's Tailnet name every time.
        st_t = load_state()
        ts_name, peers = st_t.get("ts_name", ""), None
        if time.time() - st_t.get("tailnet_at", 0) > 600:
            ts_name, peers = tailnet()
            if ts_name:                                   # an unreadable Tailscale is retried next minute, not in 10
                st_t.update(ts_name=ts_name, tailnet_at=time.time()); save_state(st_t)
        resp = api("/api/activity", "POST", {"kind": "presence", "host": host_id(), "ts_name": ts_name, **({"tailnet": peers} if peers else {}), "machine": machine()[0], "machine_label": machine()[1],
                                             "present": present, "attached": attached, "busy": busy, "logrun": logrun,
                                             "free_bytes": free_bytes() if present else None, "cap_gb": float(ENV["RUN_CAP_GB"]),
                                             "needs_license": sorted(needs_license()), "bar_check": bar_check,
                                             "licenses": licenses(), "hf_user": hf_user()})
        try:
            sessions_heartbeat((resp or {}).get("sessions"))
        except Exception as e:
            log(f"sessions heartbeat: {type(e).__name__}: {e}")
        dr = (resp or {}).get("drive_request")
        if dr and dr.get("state") == "pending":
            drive_request(dr, present, busy)
            present = a1_present()
        rr = (resp or {}).get("run_request")
        if rr and rr.get("state") == "pending":
            # "Run now" from the dashboard: same run a plug-in starts, via the mount LaunchAgent, minus the 10-minute debounce.
            if not present:
                api("/api/run-request/ack", "POST", {"state": "absent", "note": "A1 not plugged in"})
            elif busy:
                api("/api/run-request/ack", "POST", {"state": "busy", "note": "a run was already going"})
            else:
                st = load_state(); st.pop("last_mount_run", None); st["next_trigger"] = "dashboard"; save_state(st)
                ok, err = start_mount_run()
                log(f"run requested from the dashboard: {'started' if ok else 'failed ' + err[-160:]}")
                api("/api/run-request/ack", "POST", {"state": "started" if ok else "failed", "note": None if ok else err[-200:]})
        vd = (resp or {}).get("versions_delete")
        if vd and vd.get("state") == "pending":
            versions_delete(vd, present, busy)
        license_heartbeat(resp, present, busy)
        return
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another a1-scout run is active"); return
    present = a1_present()
    if mode == "bench":
        # Same gate as a download run: the real A1 mounted, and this process holds scout.lock for the whole bench.
        if not present:
            print("A1 not present"); return
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        if len(sys.argv) > 2 and sys.argv[2] == "hybrid":
            import hybrid_runner
            return hybrid_runner.main(sys.argv[3:], sys.modules[__name__])
        if len(sys.argv) > 2 and sys.argv[2] == "speed":
            import speed_runner
            return speed_runner.main(sys.argv[3:], sys.modules[__name__])
        import bench
        bench.main(sys.argv[2:], sys.modules[__name__]); return
    if mode == "status":
        print(json.dumps({"a1_present": present, "state": load_state(), "server": api("/api/state")}, indent=2)); return
    if mode == "updates":
        if not present:
            print("A1 not present"); return
        report, _ = run_updates(build_catalog(), dry="--dry-run" in sys.argv)
        print(json.dumps(report, indent=2)); return
    if mode == "catalog":
        if not present:
            print("A1 not present"); return
        c = build_catalog(full="--full" in sys.argv); log_read(c); push_catalog(c)
        print(json.dumps({**{c_["id"]: len(c_["items"]) for c_ in c["categories"]}, "read": c["read"]})); return
    if mode == "mount":
        # launchd fires this on every volume mount; only act for the A1, and not twice in 10 minutes.
        if not present:
            return
        st = load_state()
        if time.time() - st.get("last_mount_run", 0) < 600:
            return
        trigger = st.pop("next_trigger", None) or "mount"
        # Stamp the start, not only a finished run: a run that fails still debounces the next mount.
        st["last_mount_run"] = time.time()
        save_state(st)
        if trigger == "mount":
            time.sleep(5)  # let Spotlight and the filesystem settle after mount
        return run_mounted(trigger)
    if mode == "weekly":
        if present:
            return run_mounted("weekly")
        st = api("/api/state")
        c = st.get("counts") or {}
        if c.get("approved") or c.get("new"):
            notify("A1 Scout", f"Plug in the A1: {c.get('approved', 0)} approved, {c.get('new', 0)} new picks waiting.")
        return
    if present:
        return run_mounted("manual")
    print("A1 not present")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"ERROR {type(e).__name__}: {e}")
        raise
