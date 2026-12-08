# Phase 1: Speed Lab on the phone

Recorded Nov 28, 2026. Nothing was deployed and no remote database was changed.

## What was built

| Piece | Where |
|---|---|
| Speed Lab tab in the phone app | `public/m/speed.js`, wired in `public/m/dashboard.js`, styles in `public/m/dashboard.css` |
| `phaseEstimate` exported from the shared Consider math (additive) | `public/speed-core.js` |
| `agent.py speed-republish` | `agent/speed_republish.py`, dispatched from `agent/agent.py` |

The tab reads only `GET /api/bench/speed`. Per Mac (one card) and model it shows, by prompt size: reading tok/s, writing tok/s and the wait for the first word, each with Consider's estimate beside it; then cold vs warm cache and local vs Tailnet as fold-out sections. There is no table on the page.

Consider's estimate for a Mac is worked out from the other Macs' runs. Using the Mac's own run would hand the measurement back as its estimate.

## Things the real data showed

- The Nov 27 Tailnet labels contain spaces ("m4 jordans-mac-mini via Tailnet from m1"), which the Worker's machine-id rule refuses. `speed-republish` turns the spaces into underscores and changes nothing else. The tab reads either form.
- Those Tailnet rows recorded their tokenizer as `unknown`, so Consider cannot match another run to them. The card says so once instead of showing a number.
- All 29 rows saved on the M1 are refusals (`fit: false`, not enough free RAM). The card shows the reason in place of numbers.
- Reading probes on the Tailnet rows carry no reading speed of their own. The card uses the writing probe's figure for the same prompt and says so.
- A Mac measured only over Tailnet is compared with the local runs filed under its chip id (`m4`). Two minis share that id, so the card names which runs it used.

## What was checked

| Check | Result |
|---|---|
| Local D1 only: `wrangler d1 execute a1-scout --local --file schema.sql` | `bench_speed_runs`, `chip_specs` (6 chips), `bench_considers`, `bench_consider_checks` present |
| `node --test tests/*.test.mjs` | 158 pass (9 new in `tests/phone_speed.test.mjs`) |
| `pytest tests` | 173 pass, 112 subtests (13 new in `tests/test_speed_republish.py`) |
| `speed-republish` code against local `wrangler dev`, real saved rows | first run: 57 found, 57 posted; second run: 57 already stored, 0 sent |
| Speed Lab tab in Playwright WebKit at 375 and 393 px against local `wrangler dev` | page width equals screen width, no page errors |

`speed-republish` was not run against production. Its tests use fixtures cut from the real Nov 27 rows (`tests/fixtures/speed_republish/`).

## Not done yet

The tab bar still has PR #10's eight tabs; Phase 3 reduces it to Scout, Bench, Speed Lab, RAM Scout, More and adds the full fit tests and screenshots.
