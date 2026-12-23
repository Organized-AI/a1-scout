# A1 Scout security grades: pre-download scan

Every model or dataset pick gets a security grade before the agent may download
it. The scan checks the layers a scanner can actually check and is explicit
about the one it cannot.

Reference threat model: Kai, "Your Local AI Is Not as Private as You Think"
(Oct 21, 2026) — five layers: the file, the chat template, the runner, the
port, and weights-plus-tools. <https://www.youtube.com/watch?v=3mx84MRj8lY>

## Layers

| Layer | What it is | What the scan does | Where |
|---|---|---|---|
| L1 file | The weights and everything else in the repo | File inventory: safetensors/GGUF vs pickle; executable/loader files (the fake-OpenAI-repo pattern); HF scanner status. Datasets: plain data files (parquet, arrow, jsonl, json, csv, tsv, txt) are A; archives and media are B (they cannot be inspected before download); a loading script is D | Worker + local |
| L2 template | The Jinja chat template inside every GGUF, code that runs on every prompt | Independently reads the GGUF header of the file you would download (Range request, no weights), lints the template for network references, exec constructs, base64 blobs, injection phrasing and trigger-phrase branches, and compares it against the template the Hub page displays (the card-vs-file swap attack) | Worker + local |
| L3 runner | Ollama / LM Studio / llama.cpp parsing strangers' files | Local runner version vs known-vulnerable floors (editable table) | Local only (`--local`) |
| L4 network | Who can reach the runner | OLLAMA_HOST and listener binding; 0.0.0.0 fails | Local only (`--local`) |
| L5 provenance | Who trained it and whether the pipeline is auditable | Account reputation (first-party lab / established quantizer / unknown), declared base model lineage (models only: a dataset has no base model to declare), abliterated/uncensored flags, download-vs-like inflation pattern | Worker + local |

## Grades

Per layer and overall; overall is the worst layer.

- **A** — first-party lab or everything checked clean
- **B** — established quantizer, or minor notes
- **C** — review: unknown account with traceable lineage, inconclusive checks, or notable flags
- **D** — hold: script files in repo, untraceable lineage, pickle-only, download-inflation pattern
- **E** — scan error (Hub 429, timeout, network): never downloadable, graded again after an hour
- **F** — hold: executable/loader files, HF scanner flags, template mismatch or critical template finding, vulnerable runner, 0.0.0.0 binding

Recommendation mapping: A/B clear, C review, D/F hold.

## Hugging Face scan-size limitation

The Hub malware scanner only scans repository files smaller than 2 GiB. `scansDone: false` is **not** by itself proof that the repo is clean; an empty `filesWithIssues` list is not enough either. The gate normally holds an incomplete scan at C. For model repos only, it can assign L1=B under a deliberately narrow exception when all of these are true:

- The scan is pinned to an exact 40-character commit SHA, the Hub's complete blob-size inventory matches the metadata file list and SHA, and `lastModified` is at least one hour old (avoids treating a newly queued scan as a size-limit case).
- The Hub explicitly reports `scansDone: false`, and `filesWithIssues` is present and empty.
- At least one file is at least 2 GB; every file at or above that size is `.safetensors`.
- Every repository file is one of `.safetensors`, `.json`, `.jinja`, `.txt`, `.md`, or `.gitattributes`; unknown formats and other weight formats fail closed.
- Existing loader, script, pickle, template, and provenance checks still apply. The exception does not override an issue flag or any other layer.

The report preserves `hf_scans_done: false`, lists the oversized files and sizes, and states the residual risk. B means a **bounded policy exception**, not “HF scan passed” or “weights proven safe.” Missing/invalid inventory, a changed or recent revision, an unsupported file, or any other incomplete scan remains C. Datasets do not receive this exception.

## The honest limit

A behavioral backdoor planted during fine-tuning (the ProjectDiscovery attack:
1% poisoned rows, trigger phrase, weights scan clean because the payload is a
URL fetch) is **not detectable by any file scan**. Layer 5 therefore grades
provenance confidence, never weight safety. The report says this on every run.
Treat "A" as "everything verifiable checks out", not "proven safe".

## Enforcement

- Worker grades up to 10 ungraded picks after each scout run, approved picks first; the owner can trigger a scan through `POST /api/picks/scan` (`{id}` for one pick, or `{limit}` 1–10).
- A grade is for one revision. When a pick's pinned commit (`sha`) changes, its grade is cleared and the new revision is graded before it can download. Both gates also check that `sec_report.revision` equals the pinned `sha`.
- A grade also covers one set of files. `sec_report.scope.include` records the pick's include list (null for the whole repo), and both gates compare it with the pick. Changing the list clears the grade. Reports from before this field inspected only a repo's first GGUF, so they no longer clear anything and are graded again.
- L2 reads the header of **every** GGUF the download would fetch, and the worst file decides. More than 24 GGUF files, an include list that matches nothing, or a `[..]` pattern is C: narrow the pick with an include list. L1 always looks at the whole repo.
- A network failure, 429 or 5xx on any request is E (retried), never a lasting C.
- `POST /api/picks/scan` with `{repo, kind, revision, include}` grades files that are not a pick; the agent uses it before each update and before fetching companion files. A C is kept for review, nothing is stored on a pick.
- Auto-approve only promotes picks graded A or B.
- The agent requests only the approved security-clear feed and independently requires A/B, or a cleared C, for the pinned revision and include list, before download. Held picks are listed with the run's waiting items. C (until cleared), D and F model/dataset picks are held; an incomplete Hub scan remains held unless it satisfies the documented B-grade large-safetensors exception above. There is no environment-variable bypass.
- Local: `python3 agent/security_scan.py <repo> [--local]` exits 0 clear / 1 review / 2 hold. The `--local` runner/network checks are optional diagnostics and are not currently part of the automated Worker-to-download gate.

## Clearing a C

A C means "look at it", so a person can clear it on the dashboard: open **Why C, and clear it** on the pick, read the
reasons, and clear. Updates and companion files (Whisper's processor files) that graded C are listed under Scout, since
they have no pick of their own. D, F, E and ungraded can never be cleared.

- A clearance covers one commit, one include list and the reasons shown. A new commit, other files or new findings need a new review; a rescan that finds the same keeps it.
- It does not approve a pick, and auto-approve still needs A or B. On a pick that is already approved, the download starts on the next run.
- The grade stays C; the report gains `cleared` (`grade`, `revision`, `include`, `at`), which both gates check. **Undo clear** removes it, but does not remove files already downloaded.
- `POST /api/security/clear` needs a signed-in browser. `SCOUT_TOKEN` alone gets 403, so the agent and scripts cannot clear their own holds. `GET /api/security/held` lists the updates and companion files.

## Deploy order

The Worker change ships first. An agent with this gate against a Worker without it holds every model and dataset (no
grades) and every update (`/api/picks/scan` missing), which is safe but stops downloads. The Worker's `security_ok=1`
filter applies only to agents that ask for it: an agent from before this change still receives every approved pick, so
update every Mac's agent once the Worker is live.
