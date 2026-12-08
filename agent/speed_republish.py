"""Republish saved Speed Lab rows that the Worker does not have yet.

    python3 agent/agent.py speed-republish            # this Mac's saved rows, and the Nov 27 Tailnet rows if present
    python3 agent/agent.py speed-republish --dry-run  # say what would be sent; send nothing

Sources, both read-only:
  ~/.nvme-stash/bench/speed/*.json                      one measurement per file, written by `bench speed`
  ~/.nvme-stash/speedlab-2026-11-27/tailnet-*.json      a list per file, measured from the M1 over Tailnet

Nothing is measured and no model is loaded. A row whose uid the Worker already stores is skipped before anything is
sent. Rows go out through speed_upload.publish_rows, so a network failure leaves them in the same offline queue
`bench speed` uses, and a second run of this command sends nothing twice.

Machine labels are kept. The Worker accepts letters, numbers, dot, underscore and hyphen in a machine id, so the
spaces in a label such as "m4 jordans-mac-mini via Tailnet from m1" become underscores and nothing else changes:
"m4_jordans-mac-mini_via_Tailnet_from_m1". Speed Lab on the phone reads either form.
"""
import argparse
import fcntl
import glob
import json
import re
import urllib.parse
from pathlib import Path

import speed_upload

# ASCII only: the Worker checks ids with a JavaScript \w, which matches no accented letters.
MACHINE = re.compile(r"^[\w.\-]{1,80}$", re.ASCII)
UID = re.compile(r"^[\w.\-]{1,128}$", re.ASCII)
REQUIRED = ("uid", "machine", "model", "bank", "task_id", "target", "phase", "workload")
PAGE = 200
MAX_PAGES = 50


def machine_label(label):
    """The label as the Worker will accept it: spaces become underscores. None when it still would not be accepted."""
    text = re.sub(r"\s+", "_", str(label or "").strip())
    return text if MACHINE.match(text) else None


def default_sources(state_dir):
    state_dir = Path(state_dir)
    return [str(state_dir / "bench" / "speed" / "*.json"), str(state_dir / "speedlab-2026-11-27" / "tailnet-*.json")]


def load_rows(patterns):
    """Every row in every file the patterns match. Returns (rows, problems); a problem names its file."""
    rows, problems = [], []
    for pattern in patterns:
        for path in sorted(glob.glob(str(pattern))):
            try:
                data = json.loads(Path(path).read_text())
            except (OSError, ValueError) as e:
                problems.append(f"{path}: not readable JSON ({type(e).__name__})")
                continue
            found = data if isinstance(data, list) else [data]
            for n, row in enumerate(found):
                if isinstance(row, dict):
                    rows.append((path, row))
                else:
                    problems.append(f"{path}: item {n} is not a measurement")
    return rows, problems


def prepare(found):
    """Rows ready to post, one per uid, with their machine label made acceptable. Returns (rows, problems)."""
    rows, problems, seen = [], [], set()
    for path, raw in found:
        missing = [k for k in REQUIRED if not raw.get(k)]
        if missing:
            problems.append(f"{path}: {raw.get('uid', 'a row')} is missing {', '.join(missing)}")
            continue
        if not UID.match(str(raw["uid"])):
            problems.append(f"{path}: uid is not one the Worker accepts")
            continue
        label = machine_label(raw["machine"])
        if not label:
            problems.append(f"{path}: {raw['uid']} has a machine label the Worker cannot store: {str(raw['machine'])[:80]!r}")
            continue
        if raw["uid"] in seen:
            continue
        seen.add(raw["uid"])
        row = {k: v for k, v in raw.items() if k != "output"}  # replies are never kept or sent
        row["machine"] = label
        rows.append(row)
    return rows, problems


def stored_uids(api, machines):
    """The uids the Worker already stores for these machine labels (GET /api/bench/speed, newest first, by page)."""
    known = set()
    for machine in sorted(machines):
        before = None
        for _ in range(MAX_PAGES):
            path = f"/api/bench/speed?machine={urllib.parse.quote(machine)}&limit={PAGE}" + (f"&before={before}" if before else "")
            page = api(path)
            known.update(r.get("uid") for r in page.get("rows", []))
            if not page.get("has_more"):
                break
            before = page.get("next_before")
        else:
            raise RuntimeError(f"more than {MAX_PAGES * PAGE} stored rows for {machine}; refusing to guess which are stored")
    return known


def republish(A, patterns=None, dry_run=False):
    """Send every saved row the Worker does not have. Returns a summary; raises if the stored uids cannot be read."""
    found, problems = load_rows(patterns or default_sources(A.STATE_DIR))
    rows, more = prepare(found)
    problems += more
    known = stored_uids(A.api, {r["machine"] for r in rows}) if rows else set()
    new = [r for r in rows if r["uid"] not in known]
    summary = {"found": len(found), "ready": len(rows), "already_stored": len(rows) - len(new), "to_send": len(new),
               "machines": sorted({r["machine"] for r in rows}), "problems": problems, "dry_run": bool(dry_run)}
    if dry_run or not new:
        return {**summary, "posted": 0, "flushed": 0}
    sent = speed_upload.publish_rows(new, A)
    return {**summary, "posted": sent["posted"], "flushed": sent["flushed"], "queued": len(new) - sent["posted"]}


def main(argv, A):
    ap = argparse.ArgumentParser(prog="agent.py speed-republish", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", action="append", metavar="GLOB", help="a file pattern to read instead of the two defaults; repeat for more")
    ap.add_argument("--dry-run", action="store_true", help="report what would be sent; send nothing")
    args = ap.parse_args(argv)
    # The offline queue is shared with `bench speed`. Hold the same lock so the two never rewrite it at once.
    with open(A.LOCK, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("A run is in progress on this Mac (scout.lock is held). Try again when it is idle.")
            return None
        result = republish(A, args.source, args.dry_run)
    print(json.dumps(result, indent=2))
    return result
