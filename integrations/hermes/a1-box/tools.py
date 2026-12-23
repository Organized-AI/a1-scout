"""a1-box: the A1 drive, A1 Scout and oMLX on this Mac, for Hermes.

Hermes runs as a LaunchAgent, and macOS keeps LaunchAgents out of removable volumes until someone approves a prompt on
screen. Everything here that reads the A1 goes through ~/.nvme-stash/with-disk-access (SSH to this Mac, where Remote
Login's Full Disk Access covers the drive), the same route A1 Scout's own jobs use.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path

HOME = Path.home()
STATE = HOME / ".nvme-stash"
WRAP = STATE / "with-disk-access"
REPO = Path(os.environ.get("A1_SCOUT_REPO", str(HOME / "nvme-stash" / "a1-scout")))
MOUNT = Path(os.environ.get("A1_MOUNT", "/Volumes/A1"))
SCOUT_LOG = STATE / "scout.log"
WATCHDOG_STATE = STATE / "stall-watchdog.json"
OMLX_MODELS_URL = os.environ.get("OMLX_MODELS_URL", "http://127.0.0.1:8000/v1/models")
JOBS = {
    "mount": "com.organizedai.a1-scout.mount",
    "heartbeat": "com.organizedai.a1-scout.heartbeat",
    "weekly": "com.organizedai.a1-scout.weekly",
    "watchdog": "com.organizedai.a1-stall-watchdog",
    "omlx": "com.organizedai.omlx-a1",
}
RUN_PATTERN = r"agent\.py (mount|now|weekly)"
NOISE = ("sessions loop", "status bar gate")


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _run(cmd, timeout=30, disk=False):
    """Run a command and return (code, stdout, stderr). disk=True runs it through with-disk-access."""
    if disk and WRAP.exists():
        cmd = [str(WRAP), *cmd]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout}s"
    except FileNotFoundError as exc:
        return 127, "", str(exc)


def _omlx_models(timeout=5):
    try:
        with urllib.request.urlopen(OMLX_MODELS_URL, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return {"up": True, "models": len(data.get("data", []))}
    except Exception as exc:
        return {"up": False, "error": str(exc)[:160]}


def drive():
    code, out, err = _run(["/bin/df", "-k", str(MOUNT)], disk=True)
    lines = out.strip().splitlines()
    if code != 0 or len(lines) < 2 or not lines[-1].rstrip().endswith(str(MOUNT)):
        return {"mounted": False, "mount": str(MOUNT), "detail": (err or out).strip()[:200]}
    parts = lines[-1].split()
    size_kb, used_kb, free_kb = int(parts[1]), int(parts[2]), int(parts[3])
    gb = lambda kb: round(kb / 1024 / 1024, 1)
    info = {"mounted": True, "mount": str(MOUNT), "size_gb": gb(size_kb), "used_gb": gb(used_kb), "free_gb": gb(free_kb)}
    code, out, _ = _run(["/usr/sbin/diskutil", "info", str(MOUNT)])
    for key, label in (("File System Personality", "filesystem"), ("Volume UUID", "uuid"), ("Protocol", "protocol")):
        m = re.search(rf"^\s*{re.escape(key)}:\s*(.+)$", out, re.M)
        if m:
            info[label] = m.group(1).strip()
    return info


def scout_run():
    code, out, _ = _run(["/usr/bin/pgrep", "-f", RUN_PATTERN])
    pids = [int(p) for p in out.split()] if code == 0 else []
    code, out, _ = _run(["/usr/bin/pgrep", "-fl", "hf download"])
    downloading = sorted(set(re.findall(r"hf download (\S+)", out))) if code == 0 else []
    return {"running": bool(pids), "pids": pids, "downloading": downloading}


def recent_log(n):
    if n <= 0 or not SCOUT_LOG.exists():
        return []
    with SCOUT_LOG.open("rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 200_000))
        lines = f.read().decode("utf-8", "replace").splitlines()
    keep = [ln for ln in lines if ln[:4].isdigit() and not any(x in ln for x in NOISE)]
    return keep[-n:]


def job(label):
    code, out, err = _run(["/bin/launchctl", "print", f"{_domain()}/{label}"])
    if code != 0:
        return {"loaded": False}
    state = re.search(r"^\s*state = (.+)$", out, re.M)
    last = re.search(r"^\s*last exit code = (.+)$", out, re.M)
    args = re.search(r"arguments = \{(.*?)\}", out, re.S)
    argv = args.group(1).split() if args else []
    route = "ssh" if argv and argv[0].endswith("with-disk-access") else ("direct" if argv else "unknown")
    return {"loaded": True, "state": state.group(1).strip() if state else "unknown",
            "last_exit": last.group(1).strip() if last else None, "route": route}


def watchdog_pending():
    try:
        st = json.loads(WATCHDOG_STATE.read_text())
        return [p.get("repo") for p in st.get("pending", [])]
    except Exception:
        return []


def code_version():
    _, branch, _ = _run(["/usr/bin/git", "-C", str(REPO), "rev-parse", "--abbrev-ref", "HEAD"])
    _, head, _ = _run(["/usr/bin/git", "-C", str(REPO), "log", "-1", "--format=%h %cd %s", "--date=short"])
    return {"branch": branch.strip(), "commit": head.strip()[:120]}


def _status(log_lines=8):
    jobs = {name: job(label) for name, label in JOBS.items()}
    direct = [n for n, j in jobs.items() if j.get("loaded") and j.get("route") == "direct"]
    missing = [n for n, j in jobs.items() if not j.get("loaded")]
    d = drive()
    advice = []
    if direct or missing:
        advice.append(f"jobs not on the SSH route ({', '.join(direct + missing)}): run a1_box_repair")
    if d["mounted"] and not _omlx_models(2).get("up"):
        advice.append("oMLX isn't answering: run a1_omlx_restart")
    return {"drive": d, "scout": scout_run(), "jobs": jobs, "watchdog_pending": watchdog_pending(),
            "omlx": _omlx_models(), "code": code_version(), "recent_log": recent_log(log_lines), "advice": advice}


def a1_box_status(args: dict, **kwargs) -> str:
    try:
        return json.dumps(_status(int(args.get("log_lines", 8))), indent=2)
    except Exception as exc:
        return json.dumps({"status": "failed", "error": str(exc)})


def a1_scout_run(args: dict, **kwargs) -> str:
    try:
        if not drive()["mounted"]:
            return json.dumps({"status": "skipped", "reason": f"the A1 isn't mounted at {MOUNT}"})
        run = scout_run()
        if run["running"]:
            return json.dumps({"status": "already_running", **run})
        code, out, err = _run(["/bin/launchctl", "kickstart", f"{_domain()}/{JOBS['mount']}"])
        if code != 0:
            return json.dumps({"status": "failed", "error": (err or out).strip()[:300]})
        time.sleep(5)
        return json.dumps({"status": "started", **scout_run(), "recent_log": recent_log(3)})
    except Exception as exc:
        return json.dumps({"status": "failed", "error": str(exc)})


def a1_omlx_restart(args: dict, **kwargs) -> str:
    try:
        wait = max(5, min(180, int(args.get("wait_seconds", 90))))
        if not drive()["mounted"]:
            return json.dumps({"status": "skipped", "reason": "oMLX serves the A1's models, and the A1 isn't mounted"})
        code, out, err = _run(["/bin/launchctl", "kickstart", "-k", f"{_domain()}/{JOBS['omlx']}"])
        if code != 0:
            return json.dumps({"status": "failed", "error": (err or out).strip()[:300]})
        deadline = time.time() + wait
        while time.time() < deadline:
            m = _omlx_models(3)
            if m.get("up"):
                return json.dumps({"status": "serving", **m})
            time.sleep(3)
        return json.dumps({"status": "not_answering", "waited_seconds": wait, **_omlx_models(3)})
    except Exception as exc:
        return json.dumps({"status": "failed", "error": str(exc)})


def a1_box_repair(args: dict, **kwargs) -> str:
    plan = ["reinstall A1 Scout's LaunchAgents with SCOUT_LAUNCH_VIA=ssh SCOUT_OMLX=1 (agent/install-mac.sh)",
            "route the stall watchdog through with-disk-access"]
    if not args.get("confirm"):
        return json.dumps({"status": "dry_run", "would": plan, "note": "call again with confirm=true"})
    try:
        if scout_run()["running"]:
            return json.dumps({"status": "skipped", "reason": "a Scout run is going; reinstalling would stop it. Try after it ends."})
        env = dict(os.environ, SCOUT_LAUNCH_VIA="ssh", SCOUT_OMLX="1")
        r = subprocess.run(["/bin/sh", str(REPO / "agent" / "install-mac.sh")], cwd=str(REPO), env=env,
                           capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
        steps = {"installer_exit": r.returncode, "installer_tail": (r.stdout + r.stderr).strip().splitlines()[-6:]}
        plist = HOME / "Library" / "LaunchAgents" / f"{JOBS['watchdog']}.plist"
        if plist.exists():
            buddy = "/usr/libexec/PlistBuddy"
            _, first, _ = _run([buddy, "-c", "Print :ProgramArguments:0", str(plist)])
            if "with-disk-access" not in first:
                _run([buddy, "-c", f"Add :ProgramArguments:0 string {WRAP}", str(plist)])
                _run(["/bin/launchctl", "bootout", f"{_domain()}/{JOBS['watchdog']}"])
                _run(["/bin/launchctl", "bootstrap", _domain(), str(plist)])
                steps["watchdog"] = "rerouted"
            else:
                steps["watchdog"] = "already on the SSH route"
        return json.dumps({"status": "done" if r.returncode == 0 else "failed", **steps,
                           "jobs": {n: job(l) for n, l in JOBS.items()}}, indent=2)
    except Exception as exc:
        return json.dumps({"status": "failed", "error": str(exc)})


def a1_eject(args: dict, **kwargs) -> str:
    try:
        if not drive()["mounted"]:
            return json.dumps({"status": "skipped", "reason": f"the A1 isn't mounted at {MOUNT}"})
        run = scout_run()
        if run["running"] and not args.get("force"):
            return json.dumps({"status": "refused", "reason": "A1 Scout is running" + (
                f" and downloading {', '.join(run['downloading'])}" if run["downloading"] else "") +
                "; call with force=true to stop it, or wait for the run to end", **run})
        plan = (["stop A1 Scout's run (pids " + ", ".join(map(str, run["pids"])) + ")"] if run["running"] else []) + [
            "stop oMLX (its job comes back on its own the next time the A1 is mounted)", f"eject {MOUNT}"]
        if not args.get("confirm"):
            return json.dumps({"status": "dry_run", "would": plan, "note": "call again with confirm=true"})
        if run["running"]:
            _run(["/usr/bin/pkill", "-TERM", "-f", RUN_PATTERN])
            _run(["/usr/bin/pkill", "-TERM", "-f", "hf download"])
            time.sleep(5)
        plist = HOME / "Library" / "LaunchAgents" / f"{JOBS['omlx']}.plist"
        _run(["/bin/launchctl", "bootout", f"{_domain()}/{JOBS['omlx']}"])
        time.sleep(2)
        code, out, err = _run(["/usr/sbin/diskutil", "eject", str(MOUNT)], timeout=120)
        if plist.exists():
            _run(["/bin/launchctl", "bootstrap", _domain(), str(plist)])
        if code != 0:
            return json.dumps({"status": "failed", "error": (err or out).strip()[:300],
                               "note": "something still has files open on the A1; a1_box_status shows what is running"})
        return json.dumps({"status": "ejected", "detail": out.strip()[:200], "note": "safe to unplug the A1"})
    except Exception as exc:
        return json.dumps({"status": "failed", "error": str(exc)})
