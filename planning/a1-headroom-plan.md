# A1 Scout: Agent Headroom benchmarking for the model box

Goal: choose the model box from RAM Scout's best deals with numbers, not guesses. A1 Scout gets Agent Headroom (github.com/alexziskind1/agent-headroom, Apache-2.0, pinned unmodified at `60456e74b6abd12beb82d33d6429e18a039b0473`) next to A1 Bench:

- **Estimates** for Macs you're considering (RAM Scout best deals and watched combos), from agent-headroom's planner run on a simulated machine profile, split and co-located.
- **Measured runs** on Macs you own (M1 MacBook Pro, jordan-mac-mini, claws-mac-mini, and the model box once bought): RUNG, PACE, CROWD, TENANTS, RECALL.

Live explainer with the deals loaded: Model Box Split artifact (https://claude.ai/artifact/7nS6hX91TrWsFfFVtNutR7).

## First planner results (estimates, Nov 25, 2026)

agent-headroom planner, simulated Apple unified probe, macOS default GPU limit (67% of RAM at 32GB or less, 75% above). Co-located takes 15 GB for agent tools first.

| RAM | Deals at this size | RUNG, split | RUNG, co-located | Qwen3.8-27B, split / co-located |
|---|---|---|---|---|
| 32 GB | Mac Studio M1 Max $1,000; MBP 14 M1 Pro $800; MBP 16 M1 Pro $859.99; iMac M4 $1,999.99 | Nemotron 3.5 Lightning 30B-A3B q4_0, 86k | Qwen3.5-9B q4_k_m, 131k | 24k / does not fit |
| 48 GB | MBP M4 Pro $1,850 | Qwen3.6-35B-A3B q4_k_m, 131k | same | 131k / 131k |
| 64 GB | Mac mini M4 Pro $2,000; MBP 14 M1 Max $1,499; MBP 16 M1 Max $1,559.99 | Qwen3.6-35B-A3B q4_k_m, 131k | same | 131k / 131k |
| 128 GB | MBP 14 M3 Max $3,879.99; Mac Studio M4 Max $4,600 | Ling-3.0-flash q4_k_m, 131k | same | 131k / 131k |

The catalog has no model between 25 and 72 GB, so 48 and 64 GB land on the same rung; TENANTS and RECALL are where they separate, and those need measured runs. Deals are RAM Scout's last ranked top 10 (Nov 20); asking prices vs the ItsWorthMore median, not sold values.

## Phases

```
RAM Scout Worker                A1 Scout Worker (a1-scout)
+-------------------+  Test in  +----------------------------+
| Best deals top 10 |-A1 Scout->| ram-scout-macs.js: Macs    |
| watched combos    |  link v1  | Lab: fit + speed estimate  |
+-------------------+           | Bench tab                  |
                                |  +- A1 Bench (stash runs)  |
                                |  +- Headroom view          |
                                | D1: headroom_plans         |
                                |     headroom_runs          |
                                +-----^---------------^------+
             POST /api/headroom/plans |               | POST /api/headroom/runs
                                      |               |
 Any Mac: agent.py headroom plan -----+               |
   planner @60456e7, simulated profile per Mac        |
   split, and co-located (minus 15 GB of tools)       |
                                                      |
 Owned Macs on the Tailnet: agent.py headroom run ----+
   M1 MBP, jordan-mac-mini, claws-mac-mini, model box
   probe -> plan -> smoke -> RUNG PACE CROWD TENANTS RECALL
   llama-server + agentperf-local (+ mlx_lm row)
```

0. **Spec**: `planning/specs/a1-headroom.md` in the a1-bench.md style, acceptance tests H1..Hn.
1. **Deals arrive as Macs**: RAM Scout's Test in A1 Scout link carries the Best deals with a validated `deal` object in ram-scout-a1-macs/v1.
2. **Estimates for Macs you don't own**: `agent.py headroom plan` runs the pinned planner per Mac, split and co-located, posts to `/api/headroom/plans`, folded into the existing consider flow.
3. **Measured runs on Macs you own**: `agent.py headroom run`: probe, plan, smoke on aa-mini-v1, then each test one at a time under the scout lock; results to `/api/headroom/runs`.
4. **Worker and D1**: `headroom_plans`, `headroom_runs`, routes beside benchApi.
5. **Headroom view on the Bench tab**: five test cards per Mac, measured or estimate badges; the Lab prefers measured numbers.
6. **Verify and ship**: tests, review agent, check what's live before `wrangler deploy`, draft PR.

The agent prompt is in CLAUDE_CODE_PROMPT.md beside this file.

## Environment variables for Claude Code Web

Claude Code Web can do phases 0 to 2 and 4 to 6. Phase 3's measured runs need a Mac.

```
CLOUDFLARE_API_TOKEN=<token with Workers, D1 and KV edit on the jordan-691 account>
CLOUDFLARE_ACCOUNT_ID=<jordan-691 account id>
SCOUT_TOKEN=<A1 Scout API token, same value as the Worker secret>
A1_SCOUT_URL=https://a1-scout.jordan-691.workers.dev
GITHUB_TOKEN=<repo access to Organized-AI/a1-scout, plus ram-scout-lab for the Phase 1 link>
HF_TOKEN=<existing Hugging Face token the Worker uses>
RAM_SCOUT_OWNER_KEY=<RAM Scout owner key, to include Saved of interest items in best deals>
HEADROOM_SHA=60456e74b6abd12beb82d33d6429e18a039b0473
AGENT_TOOLS_GB=15
GIT_AUTHOR_NAME=Jordan Hill
GIT_AUTHOR_EMAIL=jordan@bluehighlightedtext.com
GIT_COMMITTER_NAME=Jordan Hill
GIT_COMMITTER_EMAIL=jordan@bluehighlightedtext.com
```
