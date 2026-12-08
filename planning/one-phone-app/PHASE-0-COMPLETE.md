# Phase 0: baseline before any change

Recorded Nov 28, 2026. Plan: https://claude.ai/artifact/Gst9sELStbqnrad3bYPTS9

## Where the work happens

| Repo | Worktree | Branch | Started from |
|---|---|---|---|
| a1-scout | `~/.t3/worktrees/a1-scout/feat-one-phone-app-298733538c6a3972` | `feat/one-phone-app` | `origin/feat/speed-lab` (cfc980c) |
| ram-scout-lab | `~/.t3/worktrees/ram-scout-lab/feat-one-phone-app` | `feat/one-phone-app` | `origin/feat/negotiate-in-app` (ea5556c) |

The main checkouts (`~/nvme-stash/a1-scout`, `~/ram-scout-lab`) were not touched.

## Which RAM Scout branch is live

`feat/negotiate-in-app` (ea5556c, PR #24). Evidence:

- `wrangler deployments list` shows the live version `05cd00c2`, tag `v0.11.0`, message "0.11.0: negotiate in app; RAM Scout under scout.organizedai.vip/RAM", created Nov 27 04:02 UTC.
- ea5556c was committed Nov 26 21:40 CST (03:40 UTC), 22 minutes earlier, with the message "RAM Scout under /RAM on scout.organizedai.vip (was /markets); /ram redirects to it".
- The live Worker serves `/RAM/assets/base.js` (HTTP 200) and answers `/ram` with a 308 to `/RAM`. `worker/src/base-path.js` exists on `feat/negotiate-in-app` and `feat/saved-d1` only. `feat/a1-consider-gate` and `feat/a1-best-deals-link` do not have it.
- `feat/saved-d1` (f98716e) is an ancestor line that ends 9 hours before the deploy and lacks the `/RAM` commit.

## Instructions and agent templates

- Neither repo has an `AGENTS.md` or `CLAUDE.md`. ram-scout-lab has `CLAUDE_CODE_PROMPT.md` (the Ask-a-Listing kickoff); its rules match this job's: tests green before each commit, Jordan's git identity, explicit paths, no secrets printed.
- a1-scout `.claude/agents/`: impl-agent, review-agent, test-agent, verify-architecture, verify-build.
- ram-scout-lab `.claude/agents/`: verify-architecture, verify-build.

## Test baseline (before any change)

| Suite | Command | Result |
|---|---|---|
| a1-scout Node, `feat/speed-lab` tip | `node --test tests/*.test.mjs` | 143 pass, 0 fail |
| a1-scout Python, `feat/speed-lab` tip | `TMPDIR=<scratch> ~/.venvs/a1-scout/bin/python -m pytest tests` | 160 pass, 112 subtests pass |
| ram-scout-lab, ea5556c | `npm test` (`node --test tests/*.test.mjs`) | 485 pass, 0 fail |

`~/.venvs/a1-scout` did not exist. It was created with `uv venv -p 3.13` plus pytest (Homebrew's Python 3.15 `ensurepip` fails). The Python suite needs `TMPDIR` set to a folder with no symlink in its path, and it rewrites tracked `.pyc` files, which were restored after each run.

## Merge of PR #10 (phone parity)

`git merge --no-ff origin/feat/phone-parity` into `feat/one-phone-app`: one conflict, the import block at the top of `src/index.js`. Both sides kept (Consider and Speed Lab imports, plus `phone-link.js`). Merge commit 752839e.

| Suite after the merge | Result |
|---|---|
| a1-scout Node | 149 pass, 0 fail |
| a1-scout Python | 160 pass, 112 subtests pass |

The branch now contains #10 (phone parity), #17 (Bench Consider API) and #21 (Speed Lab). None of those PRs was merged, closed or retargeted.
