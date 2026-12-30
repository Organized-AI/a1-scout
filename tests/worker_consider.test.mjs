// POST /api/bench/consider: the Worker contract for Considering a Mac. D1 and KV are the same shims worker_bench uses.
//   cd ~/nvme-stash/a1-scout && node --test tests/worker_consider.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import worker from "../src/index.js";

function d1() {
  const db = new DatabaseSync(":memory:");
  const plain = o => (o ? { ...o } : null);
  const prep = sql => { let args = [];
    const s = { bind(...a) { args = a; return s; },
      async first() { return plain(db.prepare(sql).get(...args)); },
      async all() { return { results: db.prepare(sql).all(...args).map(plain) }; },
      async run() { db.prepare(sql).run(...args); return { success: true }; } };
    return s; };
  return { prepare: prep, async batch(stmts) { return Promise.all(stmts.map(s => s.run())); }, _db: db };
}
function kv() {
  const m = new Map();
  return { m,
    async get(k, type) { const e = m.get(k); if (!e || (e.exp && e.exp < Date.now())) return null; return type === "json" ? JSON.parse(e.v) : e.v; },
    async put(k, v, o = {}) { m.set(k, { v, exp: o.expirationTtl ? Date.now() + o.expirationTtl * 1000 : 0, ttl: o.expirationTtl }); },
    async delete(k) { m.delete(k); } };
}
const CONSIDER = "c0nsider-test-token";
const hashOf = t => createHash("sha256").update(t).digest("hex");
const mkEnv = (over = {}) => ({ DB: d1(), BENCH: kv(), SCOUT_TOKEN: "t", A1_CONSIDER_TOKENS: hashOf(CONSIDER), ASSETS: { fetch: () => new Response("") }, ...over });
const req = (env, path, method = "GET", body, token = "t") => worker.fetch(new Request("https://x" + path,
  { method, headers: { authorization: `Bearer ${token}`, "content-type": "application/json" }, body: body ? JSON.stringify(body) : undefined }), env);
const call = (...a) => req(...a).then(r => r.json());
const GiB = 2 ** 30;

const run = (machine, model, over = {}) => ({
  suite: "rag-notes", machine, model, model_path: `models/mlx/${model}`, runtime: "mlx_lm", bank: "abc123def456",
  ttft_ms: 210, tok_s: 50, peak_rss: 5 * GiB, load_s: 3.2, passed: 6, total: 8, score: 0.8, started: "2026-11-10T01:00:00Z", results: [], ...over });

// Owned: M1 Pro 16GB (m1) and M4 16GB (m4), each with an agent-picked model for rag-notes.
async function seeded(extraRuns = []) {
  const env = mkEnv();
  await req(env, "/api/bench/runs", "POST", run("m1", "Qwen-7B", { tok_s: 50 }));
  await req(env, "/api/bench/runs", "POST", run("m4", "Qwen-7B", { tok_s: 90 }));
  await req(env, "/api/bench/runs", "POST", run("m4", "Qwen-32B", { tok_s: 20, peak_rss: 20 * GiB, score: 0.9 }));
  for (const r of extraRuns) await req(env, "/api/bench/runs", "POST", r);
  await req(env, "/api/bench/best", "POST", { suite: "rag-notes", machine: "m1", model: "Qwen-7B", model_path: "models/mlx/Qwen-7B", score: 0.8, tok_s: 50, peak_rss: 5 * GiB });
  await req(env, "/api/bench/best", "POST", { suite: "rag-notes", machine: "m4", model: "Qwen-7B", model_path: "models/mlx/Qwen-7B", score: 0.8, tok_s: 90, peak_rss: 5 * GiB });
  return env;
}
const consider = (env, body, token = CONSIDER) => req(env, "/api/bench/consider", "POST", body, token);

test("the consider token opens only this route; SCOUT_TOKEN does not open it", async () => {
  const env = await seeded();
  const body = { machine: { chip: "M1 Pro", memory_gb: 16 } };
  assert.equal((await consider(env, body, "wrong")).status, 401);
  assert.equal((await consider(env, body, "t")).status, 401);
  assert.equal((await req(env, "/api/bench/leaderboard", "GET", null, CONSIDER)).status, 401);
  assert.equal((await req(env, "/api/bench/runs", "POST", run("m1", "x"), CONSIDER)).status, 401);
  assert.equal((await consider(env, body)).status, 200);
});

test("the token is stored hashed; no plaintext is accepted from the secret", async () => {
  const env = mkEnv({ A1_CONSIDER_TOKENS: hashOf("other") });
  assert.equal((await consider(env, { machine: { chip: "M4", memory_gb: 16 } })).status, 401);
  assert.equal((await consider(mkEnv({ A1_CONSIDER_TOKENS: CONSIDER }), { machine: { chip: "M4", memory_gb: 16 } })).status, 401);
});

test("Mac Studio M4 Max 64GB: fits, has suites and a headline, and is labelled as an estimate", async () => {
  const env = await seeded();
  const out = await consider(env, { machine: { chip: "M4", variant: "Max", memory_gb: 64 } }).then(r => r.json());
  assert.equal(out.machine_id, "m4-max-64gb");
  assert.equal(out.fit, "fits");
  assert.equal(out.measured, false);
  assert.equal(out.bandwidth.gbs, 546);
  assert.ok(out.suites.length >= 1);
  assert.match(out.headline, /^M4 Max 64GB: /);
  assert.match(out.estimate_basis, /Nothing has run on this Mac/);
  const rag = out.suites.find(s => s.suite === "rag-notes");
  assert.equal(rag.owned_model, "Qwen-7B");
  assert.ok(rag.speedup_vs_owned > 4, `speedup ${rag.speedup_vs_owned}`);   // 546 / 120 on the M4 run
  // The M4 Max also runs Qwen-32B, which none of the owned Macs can hold: that is the headline, not the speed.
  assert.equal(rag.verdict, "unlock");
  assert.match(rag.text, /^Runs Qwen-32B \(/);
  assert.equal(out.verdict, "opens up");
});

test("m1 considered against itself is no gain", async () => {
  const env = await seeded();
  const out = await consider(env, { machine: { chip: "M1 Pro", memory_gb: 16 } }).then(r => r.json());
  assert.equal(out.machine_id, "m1");
  assert.equal(out.fit, "no_gain");
  assert.equal(out.verdict, "about the same");
  assert.equal(out.bandwidth.gbs, 200);
});

test("a Mac too small for your models doesn't fit", async () => {
  const env = await seeded([run("m1", "Qwen-7B", { peak_rss: 7 * GiB })]);   // the owned stack now needs 7 GB; an 8 GB Mac has 6 GB usable
  const out = await consider(env, { machine: { chip: "M4", memory_gb: 8 } }).then(r => r.json());
  assert.equal(out.fit, "doesnt_fit");
});

test("a base M1 has no Apple bandwidth figure: fit only, no speed", async () => {
  const env = await seeded();
  const out = await consider(env, { machine: { chip: "M1", memory_gb: 8 } }).then(r => r.json());
  assert.equal(out.bandwidth.gbs, null);
  assert.match(out.estimate_basis, /fit and memory only/);
  assert.ok(out.suites.every(s => s.speedup_vs_owned == null));
});

test("input is validated", async () => {
  const env = await seeded();
  assert.equal((await consider(env, { machine: { chip: "Intel Core", memory_gb: 16 } })).status, 400);
  assert.equal((await consider(env, { machine: { chip: "M4", memory_gb: 4 } })).status, 400);
  assert.equal((await consider(env, { machine: { chip: "M4", memory_gb: 16 }, suites: ["nope"] })).status, 400);
  assert.equal((await consider(env, { machine: { chip: "M4", memory_gb: 16 }, owned: "m1" })).status, 400);
});

test("answers are cached for a day per machine and bank; every request leaves a record", async () => {
  const env = await seeded();
  const body = { machine: { chip: "M4", variant: "Max", memory_gb: 64 } };
  const first = await consider(env, body).then(r => r.json());
  assert.equal(first.cached, false);
  const second = await consider(env, body).then(r => r.json());
  assert.equal(second.cached, true);
  assert.equal(env.DB._db.prepare("SELECT COUNT(*) n FROM bench_considers").get().n, 1);
  assert.equal(env.BENCH.m.has(`consider:m4-max-64gb:${first.bank_hash}`), true);
  await consider(env, { ...body, owned: ["m1"] });                       // not the default: not cached, still recorded
  assert.equal(env.DB._db.prepare("SELECT COUNT(*) n FROM bench_considers").get().n, 2);
});

test("a real run on a considered Mac records the estimate error", async () => {
  const env = await seeded();
  const out = await consider(env, { machine: { chip: "M1 Pro", memory_gb: 16 } }).then(r => r.json());
  const est = out.suites.find(s => s.best_model === "Qwen-7B" && s.tok_s_est).tok_s_est;
  await req(env, "/api/bench/runs", "POST", run("m1", "Qwen-7B", { suite: "rag-notes", tok_s: est * 1.1 }));
  const row = env.DB._db.prepare("SELECT machine_id, model, est_tok_s, measured_tok_s, error_pct FROM bench_consider_checks").get();
  assert.equal(row.machine_id, "m1");
  assert.equal(row.model, "Qwen-7B");
  assert.ok(Math.abs(row.error_pct - (-9.1)) < 0.2, `error ${row.error_pct}`);
});

// Production on 2026-12-08: sessions.tokens_in is a whole session's input (every turn re-sends the conversation), so
// read raw its p95 was ~2M tokens (221 GB of KV cache) and every Mac, even an M4 Pro 48GB, came back "doesn't fit".
async function withSessions(env, rows) {
  env.DB._db.exec("CREATE TABLE IF NOT EXISTS sessions (actor TEXT, first_event TEXT, app TEXT, model TEXT, tokens_in INTEGER, turns INTEGER)");
  const ins = env.DB._db.prepare("INSERT INTO sessions VALUES ('you', ?, 'claude-code', 'cloud', ?, ?)");
  for (const [tokensIn, turns] of rows) ins.run(new Date().toISOString(), tokensIn, turns);
}
const pushCatalog = (env, window) => req(env, "/api/catalog", "POST",
  { categories: [{ id: "models", items: [{ name: "Qwen-7B", path: "models/mlx/Qwen-7B", type: "llm", bytes: 4e9, meta: { context_tokens: window } }] }] });

test("long coding sessions are sized per turn: an M4 Pro 48GB fits instead of needing hundreds of GB", async () => {
  const env = await seeded();
  await withSessions(env, Array.from({ length: 40 }, () => [2_000_000, 100]));   // 20k tokens per turn
  const out = await consider(env, { machine: { chip: "M4", variant: "Pro", memory_gb: 48 } }).then(r => r.json());
  assert.equal(out.context.p95_tokens, 20_000);
  assert.match(out.context.basis, /per prompt/);
  const rag = out.suites.find(s => s.suite === "rag-notes");
  assert.equal(rag.context.fits, true, JSON.stringify(rag.context));
  assert.notEqual(out.fit, "doesnt_fit");
});

test("the per-turn context is capped at the model's window from the drive catalog", async () => {
  const env = await seeded();
  await withSessions(env, Array.from({ length: 40 }, () => [24_000_000, 100]));  // 240k per turn: more than 16 GB can hold
  const small = { machine: { chip: "M4", memory_gb: 32 }, owned: ["m1", "m4"] };
  const before = await consider(env, small).then(r => r.json());
  assert.equal(before.suites.find(s => s.suite === "rag-notes").context.fits, false);
  await pushCatalog(env, 32_768);
  const after = await consider(env, small).then(r => r.json());
  const rag = after.suites.find(s => s.suite === "rag-notes");
  assert.equal(rag.context.tokens, 32_768);
  assert.equal(rag.context.model_window, 32_768);
  assert.equal(rag.context.fits, true, JSON.stringify(rag.context));
});

test("an answer cached before the per-turn fix (no context.basis) is recomputed, not served", async () => {
  const env = await seeded();
  const body = { machine: { chip: "M4", variant: "Max", memory_gb: 64 } };
  const first = await consider(env, body).then(r => r.json());
  const key = `consider:m4-max-64gb:${first.bank_hash}`;
  const stale = { ...first, context: { p95_tokens: 2_000_000 }, fit: "doesnt_fit" };
  await env.BENCH.put(key, JSON.stringify(stale), { expirationTtl: 86400 });
  const again = await consider(env, body).then(r => r.json());
  assert.equal(again.cached, false);
  assert.match(again.context.basis, /per prompt/);
  assert.equal((await consider(env, body).then(r => r.json())).cached, true);
});

test("a router suite is judged on model memory only, whatever the session context", async () => {
  const env = await seeded([run("m4", "clef-flash-8bit", { suite: "gtm-gate", peak_rss: 3 * GiB, tok_s: 60 })]);
  await req(env, "/api/bench/best", "POST", { suite: "gtm-gate", machine: "m4", model: "clef-flash-8bit", model_path: "models/mlx/clef-flash-8bit", score: 0.9, tok_s: 60, peak_rss: 3 * GiB });
  await withSessions(env, Array.from({ length: 40 }, () => [33_000_000, 100]));  // 330k per turn, as in production
  const out = await consider(env, { machine: { chip: "M4", variant: "Pro", memory_gb: 48 } }).then(r => r.json());
  const gate = out.suites.find(s => s.suite === "gtm-gate");
  assert.equal(gate.context.fits, true, JSON.stringify(gate.context));
  assert.equal(gate.context.tokens, 0);
  assert.match(gate.context.skipped, /no session context/);
  const rag = out.suites.find(s => s.suite === "rag-notes");
  assert.ok(rag.context.tokens > 0);                                               // chat/agent suites still checked
});

test("an answer cached under older rules is recomputed; a current one is served", async () => {
  const env = await seeded();
  const body = { machine: { chip: "M4", variant: "Max", memory_gb: 64 } };
  const first = await consider(env, body).then(r => r.json());
  assert.ok(first.rules >= 3);
  const key = `consider:m4-max-64gb:${first.bank_hash}`;
  await env.BENCH.put(key, JSON.stringify({ ...first, rules: 2, headline: "stale" }), { expirationTtl: 86400 });
  const again = await consider(env, body).then(r => r.json());
  assert.equal(again.cached, false);
  assert.notEqual(again.headline, "stale");
  assert.equal((await consider(env, body).then(r => r.json())).cached, true);
});

test("the largest single request a session reports (observations.tokens.max_context) is used when present", async () => {
  const env = await seeded();
  env.DB._db.exec("CREATE TABLE IF NOT EXISTS sessions (actor TEXT, first_event TEXT, app TEXT, model TEXT, tokens_in INTEGER, turns INTEGER, observations TEXT)");
  const ins = env.DB._db.prepare("INSERT INTO sessions VALUES ('you', ?, 'claude-code', 'cloud', ?, ?, ?)");
  for (let i = 0; i < 40; i++) ins.run(new Date().toISOString(), 50_000, 10, JSON.stringify({ tokens: { max_context: 12_000 } }));   // per prompt would say 5k
  const out = await consider(env, { machine: { chip: "M4", variant: "Pro", memory_gb: 48 } }).then(r => r.json());
  assert.equal(out.context.p95_tokens, 12_000);
  assert.ok(out.rules >= 4);
  assert.match(out.context.basis, /largest single request/);
});
