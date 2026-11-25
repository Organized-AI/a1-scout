// Worker contract for A1 Headroom on the Bench: plans in (estimates only), runs in (measured), latest per test out.
// D1 is a node:sqlite shim over the real SQL; KV is an in-memory map. The schema test loads schema.sql itself, the
// other tests start from an empty database so the tables are created on first use, as in production.
//   cd ~/nvme-stash/a1-scout && node --test tests/worker_headroom.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import worker from "../src/index.js";

function d1(db = new DatabaseSync(":memory:")) {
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
const mkEnv = (over = {}) => ({ DB: d1(), BENCH: kv(), SCOUT_TOKEN: "t", ASSETS: { fetch: () => new Response("") }, ...over });
const req = (env, path, method = "GET", body, token = "t") => worker.fetch(new Request("https://x" + path,
  { method, headers: { authorization: `Bearer ${token}`, "content-type": "application/json" }, body: body ? JSON.stringify(body) : undefined }), env);
const call = (...a) => req(...a).then(r => r.json());
// A body sent as exact text, so the test controls the bytes (for caps and for 1e400, which JSON.parse reads as Infinity).
const rawPost = (env, path, text, token = "t") => worker.fetch(new Request("https://x" + path,
  { method: "POST", headers: { authorization: `Bearer ${token}`, "content-type": "application/json" }, body: text }), env);

const SHA = "a".repeat(40);
const plan = (over = {}) => ({ machine: "m1", ram_gb: 48, arrangement: "split", test: "ladder", model_id: "qwen3-30b-a3b",
  quant: "4bit", context_tokens: 8192, total_bytes: 17000000000, status: "estimate", warnings: ["swap likely"], headroom_sha: SHA, ...over });
const run = (over = {}) => ({ machine: "m1", test: "ladder", status: "ok", result_id: "res-1", selection: { model: "qwen3-30b-a3b", ctx: 8192 },
  metrics: { tok_s: 41.2, peak_gb: 37.5 }, memory: { swap_gb: 0 }, warnings: [], server_version: "0.1.0", replay: { ok: true },
  output_policy: "no-output", headroom_sha: SHA, ...over });
// 0 before the first request creates the tables (a 401 never reaches the table setup)
const count = (env, table) => (env.DB._db.prepare("SELECT name FROM sqlite_master WHERE name=?").get(table)
  ? env.DB._db.prepare(`SELECT COUNT(*) n FROM ${table}`).get().n : 0);

test("schema", () => {
  const db = new DatabaseSync(":memory:");
  db.exec(readFileSync(new URL("../schema.sql", import.meta.url), "utf8"));
  const cols = t => db.prepare(`PRAGMA table_info(${t})`).all().map(c => c.name).sort();
  assert.deepEqual(cols("headroom_plans"), ["arrangement", "context_tokens", "created_at", "headroom_sha", "id", "machine",
    "model_id", "quant", "ram_gb", "status", "test", "total_bytes", "warnings"]);
  assert.deepEqual(cols("headroom_runs"), ["created_at", "headroom_sha", "id", "machine", "memory", "metrics", "output_policy",
    "replay", "result_id", "selection", "server_version", "status", "test", "uid", "warnings"]);
  const idx = t => db.prepare(`PRAGMA index_list(${t})`).all().map(i => i.name);
  assert.ok(idx("headroom_plans").includes("headroom_plans_key"));
  assert.ok(idx("headroom_runs").includes("headroom_runs_key"));
});

test("plans need SCOUT_TOKEN", async () => {
  const env = mkEnv();
  assert.equal((await req(env, "/api/headroom/plans", "POST", plan(), "wrong")).status, 401);
  assert.equal((await req(env, "/api/headroom?machine=m1", "GET", null, "")).status, 401);
  assert.equal(count(env, "headroom_plans"), 0);
  const ok = await req(env, "/api/headroom/plans", "POST", plan());
  assert.equal(ok.status, 200);
  const body = await ok.json();
  assert.equal(body.ok, true);
  assert.ok(body.id > 0);
  assert.equal(count(env, "headroom_plans"), 1);
});

test("plans are estimates only", async () => {
  const env = mkEnv();
  const bad = [
    plan({ status: "measured" }),
    plan({ status: undefined }),
    plan({ machine: "../etc" }),
    plan({ machine: "m".repeat(41) }),
    plan({ machine: undefined }),
    plan({ test: "warm_contexts" }),
    plan({ arrangement: "single" }),
    plan({ headroom_sha: "A".repeat(40) }),
    plan({ headroom_sha: "a".repeat(39) }),
    plan({ ram_gb: undefined }),
  ];
  for (const b of bad) assert.equal((await req(env, "/api/headroom/plans", "POST", b)).status, 400, JSON.stringify(b));
  assert.equal(count(env, "headroom_plans"), 0);
  assert.equal((await rawPost(env, "/api/headroom/plans", "[1,2]")).status, 400);
  assert.equal((await rawPost(env, "/api/headroom/plans", "not json")).status, 400);
  assert.equal((await req(env, "/api/headroom/runs", "POST", run({ status: "estimate" }))).status, 400);
});

test("drops non-finite, caps sizes", async () => {
  const env = mkEnv();
  // NaN and Infinity cannot be sent as JSON: NaN serializes to null, and 1e400 parses to Infinity.
  const nan = await req(env, "/api/headroom/plans", "POST", plan({ ram_gb: NaN, context_tokens: Infinity, total_bytes: -5 }));
  assert.equal(nan.status, 200);
  const inf = await rawPost(env, "/api/headroom/plans", JSON.stringify(plan({ machine: "m2" })).replace('"ram_gb":48', '"ram_gb":1e400'));
  assert.equal(inf.status, 200);
  const big = await rawPost(env, "/api/headroom/plans", JSON.stringify(plan({ machine: "m3", warnings: Array.from({ length: 60 }, (_, i) => `${i}${"w".repeat(999)}`) })));
  assert.equal(big.status, 200);
  const tooBig = await rawPost(env, "/api/headroom/plans", "x".repeat(65 * 1024));
  assert.equal(tooBig.status, 413);

  const m1 = await call(env, "/api/headroom?machine=m1");
  assert.equal(m1.plans[0].ram_gb, null);
  assert.equal(m1.plans[0].context_tokens, null);
  assert.equal(m1.plans[0].total_bytes, null);
  assert.equal((await call(env, "/api/headroom?machine=m2")).plans[0].ram_gb, null);

  const m3 = (await call(env, "/api/headroom?machine=m3")).plans[0];
  assert.equal(m3.warnings.length, 50);
  assert.ok(m3.warnings.every(w => w.length === 200));
  assert.equal(m3.warnings[7].slice(0, 2), "7w");
});

test("run validation", async () => {
  const env = mkEnv();
  assert.equal((await req(env, "/api/headroom/runs", "POST", run({ status: "estimate" }))).status, 400);
  assert.equal((await req(env, "/api/headroom/runs", "POST", run({ status: "measured" }))).status, 400);
  assert.equal((await req(env, "/api/headroom/runs", "POST", run({ test: "throughput" }))).status, 400);
  assert.equal((await req(env, "/api/headroom/runs", "POST", run({ headroom_sha: "xyz" }))).status, 400);
  assert.equal((await req(env, "/api/headroom/runs", "POST", run({ uid: "u".repeat(65) }))).status, 400);
  assert.equal((await req(env, "/api/headroom/runs", "POST", run({ machine: "bad id" }))).status, 400);
  assert.equal(count(env, "headroom_runs"), 0);
  const huge = await rawPost(env, "/api/headroom/runs", JSON.stringify(run({ metrics: { pad: "x".repeat(270 * 1024) } })));
  assert.equal(huge.status, 413);
  const ok = await req(env, "/api/headroom/runs", "POST", run({ metrics: { tok_s: 41, pad: "x".repeat(40 * 1024) } }));
  assert.equal(ok.status, 200);
  const { id } = await ok.json();
  // a JSON field over 32 KB is stored as null, never cut mid-document
  assert.equal(env.DB._db.prepare("SELECT metrics FROM headroom_runs WHERE id=?").get(id).metrics, null);
  assert.equal(env.DB._db.prepare("SELECT selection FROM headroom_runs WHERE id=?").get(id).selection, JSON.stringify({ model: "qwen3-30b-a3b", ctx: 8192 }));
});

test("uid idempotent", async () => {
  const env = mkEnv();
  const first = await call(env, "/api/headroom/runs", "POST", run({ uid: "run-abc-1" }));
  assert.equal(first.ok, true);
  assert.equal(first.duplicate, undefined);
  const again = await call(env, "/api/headroom/runs", "POST", run({ uid: "run-abc-1", metrics: { tok_s: 99 } }));
  assert.equal(again.ok, true);
  assert.equal(again.duplicate, true);
  assert.equal(again.id, first.id);
  assert.equal(count(env, "headroom_runs"), 1);
  const other = await call(env, "/api/headroom/runs", "POST", run({ uid: "run-abc-2" }));
  assert.equal(other.duplicate, undefined);
  assert.notEqual(other.id, first.id);
  // no uid: every post is its own row
  await call(env, "/api/headroom/runs", "POST", run());
  await call(env, "/api/headroom/runs", "POST", run());
  assert.equal(count(env, "headroom_runs"), 4);
});

test("latest per test and arrangement", async () => {
  const env = mkEnv();
  assert.equal((await req(env, "/api/headroom?machine=m1", "GET")).status, 200);
  assert.equal((await req(env, "/api/headroom", "GET")).status, 400);
  await call(env, "/api/headroom/plans", "POST", plan({ model_id: "old-model", ram_gb: 32 }));
  await call(env, "/api/headroom/plans", "POST", plan({ model_id: "new-model", ram_gb: 48, warnings: ["a", "b"] }));
  await call(env, "/api/headroom/plans", "POST", plan({ model_id: "inf-model", test: "inference", arrangement: "co-located" }));
  await call(env, "/api/headroom/runs", "POST", run({ test: "ladder", status: "ok" }));
  await call(env, "/api/headroom/runs", "POST", run({ test: "inference", status: "failed", metrics: null }));
  await call(env, "/api/headroom/plans", "POST", plan({ machine: "m9", model_id: "other-machine" }));

  const out = await call(env, "/api/headroom?machine=m1");
  assert.equal(out.machine, "m1");
  assert.deepEqual(out.plans.map(p => [p.test, p.arrangement, p.model_id]),
    [["inference", "co-located", "inf-model"], ["ladder", "split", "new-model"]]);
  assert.deepEqual(out.plans[1].warnings, ["a", "b"]);
  assert.deepEqual(out.runs.map(r => [r.test, r.status, r.measured]), [["inference", "failed", false], ["ladder", "ok", true]]);
  assert.deepEqual(out.runs[1].metrics, { tok_s: 41.2, peak_gb: 37.5 });
  assert.deepEqual(out.runs[1].selection, { model: "qwen3-30b-a3b", ctx: 8192 });
  assert.equal(out.runs[0].metrics, null);

  // a newer failed ladder run replaces the ok one as the latest for that test
  await call(env, "/api/headroom/runs", "POST", run({ test: "ladder", status: "server_failed" }));
  const later = await call(env, "/api/headroom?machine=m1");
  assert.deepEqual(later.runs.map(r => [r.test, r.measured]), [["inference", false], ["ladder", false]]);
});
