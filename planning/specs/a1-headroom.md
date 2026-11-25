# A1 Headroom: Agent Headroom on A1 Scout's Bench

Agent Headroom 0.1.0 (Apache-2.0, github.com/alexziskind1/agent-headroom) answers "how big a model box do I need for these agents?" Two kinds of result, kept apart everywhere:

- **Estimates**: agent-headroom's planner run on a simulated Apple unified probe, for Macs you are considering (RAM Scout's best deals and watched combinations). Always labelled `estimate`.
- **Measurements**: agent-headroom's tests run on Macs you own (M1 MacBook Pro, jordan-mac-mini, claws-mac-mini, and the model box once bought). Labelled `measured`, only when `results.json` came back with `status: ok`.

Plan and rationale: `planning/a1-headroom-plan.md`. Agents: `.claude/agents/impl-agent.md` (implement a phase), `test-agent.md` (write and run tests), `review-agent.md` (review the diff before deploy), `verify-build.md` and `verify-architecture.md` (gate each phase).

## Pinned vendor and credit

- Checkout: `~/.nvme-stash/headroom`, at commit `60456e74b6abd12beb82d33d6429e18a039b0473`. Not a submodule, so the repo does not carry a second project.
- The planner and runner refuse to run unless `HEAD` equals the pin and the working tree is clean. A modified copy must never present its results as Agent Headroom results (its license).
- Credit string, everywhere results are shown: `Agent Headroom 0.1.0 (unmodified, commit 60456e7)`.

## Non-goals
- No downloads, installs, builds, or GPU/RAM loads during a measured run. Model fetches happen before a run, never during it.
- No run on a Mac other than the one the command is executed on, except `--host`, which reuses agent-headroom's own remote mode over Tailscale SSH.
- No retries of exit codes 2 to 6. They are results.
- No killing of processes this code did not start.
- No write to the A1 drive. The stash is read-only for this feature (a model file may be read and hashed).
- No change to `POST /api/bench/consider`'s request or response contract. Estimates are shown beside it.
- No deploy of this branch from here. Deploying needs the user's decision (see P6).

## Shared pieces
- `agent/llama_server.py` (from `feat/bench-llama-cpp`, commit `a285d47`, copied unchanged) is the one llama-server launcher. Headroom's `llama-server` is found through `llama_server.server_bin()`, never a second copy.
- Plans and runs post with `SCOUT_TOKEN` (the same `api()` the Bench uses). A network failure appends the row to `~/.nvme-stash/bench/headroom-pending.jsonl`; the next run flushes it, as A1 Bench's B7 does for `pending.jsonl`.
- Machine ids match the Lab and Bench: `m1`, `m4`, `m6`, `m5p`, plus RAM Scout ids (`a1MachineId`, e.g. `m4-pro-48`).

## Phases

### P0 · Spec and plan (this file)
- H1 · Trigger: `git -C ~/.nvme-stash/headroom rev-parse HEAD` · Expected: `60456e74b6abd12beb82d33d6429e18a039b0473`, and `git status --porcelain` is empty · Verify: `test_headroom.Pin.test_pinned_checkout`.
- H2 · Trigger: the checkout's HEAD differs from the pin, or the tree is dirty · Expected: `headroom` refuses before any work, exit 4, message names the pin · Verify: `test_headroom.Pin.test_refuses_drift`.
- H3 · Trigger: any output that names the planner or runner · Expected: the text contains `Agent Headroom 0.1.0 (unmodified, commit 60456e7)` · Verify: `test_headroom.Credit`.

### P1 · Deals arrive as Macs (`public/ram-scout-macs.js`, `tests/ram_scout_macs.test.mjs`)
A RAM Scout Mac may carry one optional `deal` object (the Best deals top 10 entry for that Mac):
`{rank, price, market_median, vs_market, source, place, flags[], warranty, value_rating, item_url, observed_at}`.
Rules: rebuilt field by field like `clean()`; `rank` an integer 1 to 50; `price` and `market_median` finite, 1 to 10,000,000; `vs_market` finite; `flags` at most 8 strings of 40 characters; `item_url` `https://` only; unknown fields dropped; a deal missing a valid `rank` or `price` becomes `null` (the Mac stays). Bandwidth still needs an apple.com `bandwidth_source`.
- H4 · Trigger: `clean()` on a v1 payload whose Mac has a valid `deal` · Expected: the deal is kept with exactly those fields, rebuilt · Verify: `ram_scout_macs.test.mjs` "keeps a valid deal".
- H5 · Trigger: `deal.item_url` is `http://…`, `javascript:…`, or absent · Expected: `item_url` is `null`, the rest of the deal kept · Verify: "item_url https only".
- H6 · Trigger: `deal` has `html`, `token` or other unknown keys · Expected: those keys are absent after `clean()` · Verify: "drops unknown deal fields".
- H7 · Trigger: `deal.price` is `"abc"`, `Infinity`, or `rank` is 0 or 51 · Expected: `deal` is `null`, the Mac is still listed · Verify: "invalid deal is null, Mac kept".
- H8 · Trigger: bandwidth set but `bandwidth_source` is not apple.com · Expected: `bandwidth_gbs` null (existing rule still holds) · Verify: existing test, unchanged.
- H9 · Trigger: `ram-scout-lab` checked out, its "Test in A1 Scout" link built · Expected: the `#ram-scout-macs=` payload carries `deal` for the top 10 Best deals and nothing more · Verify: a test in ram-scout-lab, on its own branch, reported separately (see P1 note).

P1 note: `ram-scout-lab` is checked out at `/Users/supabowl/ram-scout-lab` on another branch (`feat/a1-consider-gate`) with someone else's untracked file. Its side (H9) is done on a new branch in a separate worktree from its `main`, not in that checkout, and is not pushed.

### P2 · Estimates (`agent/headroom.py`, `agent.py headroom plan`)
`python3 agent/agent.py headroom plan [--macs lab|ram-scout|all|<id>] [--ram-scout-file PATH]`.
- Lab Macs: `m1` (M1 Pro 16 GB), `m4` (M4 16 GB), `m6` (M6 32 GB), `m5p` (M5 Pro 64 GB), from `LAB_SPECS` in `public/consider-core.js`; a parity test keeps `agent/headroom.py` in step with it. RAM Scout Macs: read from `--ram-scout-file` (a `ram-scout-a1-macs/v1` file, e.g. the "Download A1 Macs JSON" file), default `~/.nvme-stash/bench/ram-scout-macs.json`.
- Simulated probe per Mac: `memory.system_total_bytes = RAM`; one metal device with `memory_total_bytes = 0.67 × RAM` at 36 GB or less, `0.75 × RAM` above; `memory_method = macos_default_fraction`; `topology = unified`; `storage.model_cache_path` set; `software.engines` from the planner's names.
- Two arrangements, both through `bench.planner.build_plan` from the pinned checkout:
  - **split** (stock policy),
  - **co-located**: the probe's `system_total_bytes` becomes `RAM − AGENT_TOOLS_GB` (default 15), so the planner's unified host floor sees the tools. Device memory is unchanged (it is a property of the GPU limit, not of load).
- Tests per Mac: `ladder` (RUNG) and `inference` with model `qwen3.8-27b` (PACE). Other tests are not estimated.
- Every row: `status: "estimate"`, `headroom_sha`, the credit string, and every planner warning.
- H10 · Trigger: `headroom plan --macs lab` · Expected: one plan per (Mac, arrangement, test), exit 0, nothing downloaded, nothing launched · Verify: `test_headroom.Plan.test_lab_plans_offline` (fake api, no network).
- H11 · Trigger: simulated probe for 32, 48, 64, 128 GB · Expected: device budget and system total as above · Verify: `test_headroom.SimulatedProbe`.
- H12 · Trigger: any Mac, both arrangements · Expected: co-located `context_tokens` ≤ split `context_tokens` (or co-located has no selection) · Verify: `test_headroom.Plan.test_colocated_never_bigger`.
- H13 · Trigger: 32 GB Mac, qwen3.8-27b · Expected: split 24,576 context (matches PLAN.md's first estimate), co-located no fit · Verify: `test_headroom.Plan.test_matches_first_estimate`.
- H14 · Trigger: `POST /api/headroom/plans` fails with a network error · Expected: row appended to `headroom-pending.jsonl`; the next `headroom plan` posts it and removes it from the file on success · Verify: `test_headroom.Queue`.
- H15 · Trigger: `POST` returns 4xx · Expected: row dropped with a log line, not queued · Verify: `test_headroom.Queue.test_rejected_not_queued`.
- H16 · Trigger: the pinned checkout is missing or drifted · Expected: `headroom plan` refuses (exit 4), posts nothing · Verify: H2.

### P3 · Measured runs (`agent/headroom.py`, `agent.py headroom run`)
`python3 agent/agent.py headroom run <ladder|inference|host_pressure|residency|warm_contexts|all> [--smoke-only] [--host <tailnet host>]`.
Order: preconditions, lock, probe, plan, smoke on `aa-mini-v1`, then the full run one test at a time. Background process with a log file the user polls.

Preconditions (all must hold, otherwise a list of what is missing and exit 4): Python 3.10+; `llama-server` (from `brew install llama.cpp`, or `LLAMA_SERVER`); `agentperf-local` on PATH from a venv; `mlx_lm.server` in `~/.venvs/mlx` (needed for the MLX row only, reported as optional).

Lock: `~/.nvme-stash/scout.lock` is held for the whole run. If it is held, refuse with `another a1-scout run is active` and exit 4 (this covers A1 Bench and scout runs).

Model files: use `--model-file` from the A1 stash only when the file's SHA-256 matches the catalog's pin. Otherwise `python3 -m bench fetch` into `~/.cache/bench/models` before the run starts. Never during a run.

Results: `results.json` (README Step 5) is parsed into one row and posted to `POST /api/headroom/runs`. Exit codes from `python3 -m bench`: 0 ok, 2 nothing fits, 3 probe failed, 4 refused, 5 server failed, 6 replay failed. All are recorded with `status` set accordingly; none are retried; no process is killed unless this run started it.

- H17 · Trigger: a required tool is missing (e.g. `PATH` without `agentperf-local`) · Expected: prints every missing item, starts nothing, exit 4 · Verify: `test_headroom.Preconditions`.
- H18 · Trigger: `scout.lock` held by another process · Expected: prints `another a1-scout run is active`, exit 4, nothing started · Verify: `test_headroom.Lock.test_refuses_when_held`.
- H19 · Trigger: a `headroom run` is already running · Expected: a second call refuses (H18) · Verify: `test_headroom.Lock`.
- H20 · Trigger: smoke run exits 5 (server failed to start) · Expected: full run not started; the smoke result posted with `status: server_failed` · Verify: `test_headroom.Run.test_smoke_gates_full`.
- H21 · Trigger: `--smoke-only` · Expected: only `aa-mini-v1` runs, one test, then stops · Verify: `test_headroom.Run.test_smoke_only`.
- H22 · Trigger: stash model file present, SHA-256 matches; or mismatches · Expected: match → `--model-file` passed; mismatch → fetch before the run, the run then uses the cache · Verify: `test_headroom.Models`.
- H23 · Trigger: `python3 -m bench` exits 4 (refused) or 6 (replay failed) · Expected: row posted with that status; no retry; a second attempt only when the user starts it again · Verify: `test_headroom.Run.test_exit_codes_are_results`.
- H24 · Trigger: a run ends, `results.json` parsed · Expected: row carries `result_id`, `status`, `test`, `selection`, `server.version`, `memory.peak_host_used_bytes`, `memory.peak_gpu_used_bytes`, `memory.peak_swap_used_bytes`, `duration_s`, every probe and plan warning, `replay` name, `output_policy` (from `replay.extra_args`) · Verify: `test_headroom.Parse` on a fixture built from README Step 5.
- H25 · Trigger: `--host <h>` · Expected: the command is `python3 -m bench remote <h> …` over Tailscale SSH; the argv is asserted, nothing is run in the test · Verify: `test_headroom.Remote`.
- H26 · Trigger: a run row cannot be posted · Expected: queued to `headroom-pending.jsonl`, flushed on the next run · Verify: `test_headroom.Queue`.
- H27 · Trigger: measured row for Mac X · Expected: `source: "measured"` only when `status == "ok"`; any other status is never shown as a measurement · Verify: `test_headroom.Parse.test_only_ok_is_measured`.

### P4 · Worker and D1 (`schema.sql`, `src/index.js`, `tests/worker_headroom.test.mjs`)
Tables (also created on first use, as `bench_runs` is): `headroom_plans` (`machine, ram_gb, arrangement, test, model_id, quant, context_tokens, total_bytes, status, warnings, headroom_sha, created_at`) and `headroom_runs` (`machine, test, status, result_id, selection, metrics, memory, warnings, server_version, replay, output_policy, headroom_sha, created_at`), plus `uid` on runs for idempotency.
Routes (beside `benchApi`, behind the same `SCOUT_TOKEN` or session guard):
- `POST /api/headroom/plans`: validates `machine` (`^[\w.\-]+$`, 40 chars), `ram_gb` 1 to 1024, `arrangement` ∈ {split, co-located}, `test` ∈ {ladder, inference}, `status` must be `estimate`, `headroom_sha` 40 hex, `warnings` ≤ 50 strings of 200 characters; body ≤ 64 KB (413 above); non-finite numbers dropped.
- `POST /api/headroom/runs`: `test` ∈ {ladder, inference, host_pressure, residency, warm_contexts}; `status` ∈ {ok, failed, refused, server_failed, replay_failed}; a `status` of `estimate` is refused (400); body ≤ 256 KB; metrics and memory non-finite dropped; `uid` makes a re-post a no-op.
- `GET /api/headroom?machine=`: latest plan per (machine, test, arrangement) and latest run per (machine, test), with `measured` only for `status == ok`.

- H28 · Trigger: `schema.sql` loaded into an empty D1 shim · Expected: both tables exist with the listed columns · Verify: `worker_headroom.test.mjs` "schema".
- H29 · Trigger: `POST /api/headroom/plans` without a token · Expected: 401 · Verify: "plans need SCOUT_TOKEN".
- H30 · Trigger: plan with `status: "measured"` or a bad `machine` · Expected: 400 · Verify: "plans are estimates only".
- H31 · Trigger: plan with `ram_gb: NaN` in some field, or 60 KB of warnings · Expected: non-finite dropped, warnings capped, 201/200 · Verify: "drops non-finite, caps sizes".
- H32 · Trigger: run with `status: "estimate"`, unknown `test`, or body over 256 KB · Expected: 400, 400, 413 · Verify: "run validation".
- H33 · Trigger: same `uid` posted twice · Expected: one row, second response `duplicate: true` · Verify: "uid idempotent".
- H34 · Trigger: `GET /api/headroom?machine=m1` after two plans and a run · Expected: latest per (test, arrangement) and per (test); `measured` only for `ok` · Verify: "latest per test and arrangement".

### P5 · Dashboard (`public/headroom.js`, `public/bench.js`, `public/lab.js`)
`window.HeadroomView` with `html()` and `wire()`, like `BenchView`, opened by a **Headroom** toggle on the Bench tab (the default Bench view does not change).
Per Mac: five test cards, RUNG, PACE, CROWD, TENANTS, RECALL, each with a badge `Measured` or `Estimate`. RUNG shows split and co-located side by side. Estimated cards carry the note "planner estimate, simulated probe, not run". RAM Scout deals: price, percent under the market median, $ per GB, estimated tok/s (`0.6 × bandwidth / weights GB`, the Lab's formula), the listing link (https only), sortable by usable GPU GB per dollar or by tok/s. GSAP for card entry and bars; reduced motion honored (no tween, final state shown).
In `lab.js`, measured PACE tok/s and peak memory are preferred when a headroom run exists for that Mac; otherwise the estimate stands, labelled as such.
- H35 · Trigger: `HeadroomView.html()` with two Macs · Expected: five cards per Mac, each with exactly one badge · Verify: `tests/headroom_view.test.mjs` "five cards and badges".
- H36 · Trigger: RUNG card · Expected: "Split" and "Co-located" columns present · Verify: "rung side by side".
- H37 · Trigger: deal card · Expected: price, percent under market median, $/GB, est tok/s, and an https listing link; sort by GB per dollar or tok/s changes order · Verify: "deal sort and figures".
- H38 · Trigger: `prefers-reduced-motion: reduce` · Expected: no GSAP tween runs; final state rendered · Verify: "reduced motion".
- H39 · Trigger: Lab for a Mac with a measured headroom run · Expected: PACE tok/s and peak memory from the run, labelled `measured`; without one, the estimate labelled `estimate` · Verify: `tests/lab.test.mjs` "headroom measured beats estimate".
- H40 · Trigger: Bench tab opened · Expected: the Headroom toggle is present and the default Bench view is unchanged · Verify: "toggle present, default unchanged".

### P6 · Verify and ship
- H41 · Trigger: `python3 -m unittest discover -s tests -v` (with a symlink-free `TMPDIR`) · Expected: all pass, count reported · Verify: the run itself.
- H42 · Trigger: `node --test tests/*.test.mjs` · Expected: all pass, count reported · Verify: the run itself.
- H43 · Trigger: fixture built from README Step 5 (`results.json` for inference, host_pressure, residency, warm_contexts, ladder) · Expected: each parses; the required fields are present · Verify: `test_headroom.Fixtures`.
- H44 · Trigger: before any `wrangler deploy` · Expected: `wrangler deployments list` checked; this branch is not deployed without the user's say-so, since the live Worker runs another branch's build · Verify: report in the PR.
- H45 · Trigger: the PR is opened · Expected: draft PR into `Organized-AI/a1-scout`, base `feat/bench-consider-api`; commits authored by Jordan Hill; no `Co-Authored-By`, `Claude-Session` or "Generated with Claude Code" lines · Verify: `git log --format=%B` and the PR body.
- H46 · Trigger: M1 (this machine) · Expected: the preconditions check runs; at most one `aa-mini-v1` smoke run; no full run · Verify: the run log and `headroom` run records.

## Commit rule
Stage explicit paths only. No `git add -A`, no `git add .`.
