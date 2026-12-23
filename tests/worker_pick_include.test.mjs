// A pick added for one file (Hub search "Choose a file → Add": extra.include) keeps that choice when a later scan sees
// the same repo again; an explicit add still replaces it. Real SQL: node:sqlite loaded with schema.sql.
//   cd ~/nvme-stash/a1-scout && node --test tests/worker_pick_include.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import worker, { upsertPick } from "../src/index.js";

function d1() {
  const db = new DatabaseSync(":memory:");
  db.exec(readFileSync(new URL("../schema.sql", import.meta.url), "utf8"));
  const plain = o => (o ? { ...o } : null);
  const prep = sql => { let args = [];
    const s = { bind(...a) { args = a; return s; },
      async first() { return plain(db.prepare(sql).get(...args)); },
      async all() { return { results: db.prepare(sql).all(...args).map(plain) }; },
      async run() { db.prepare(sql).run(...args); return { success: true }; } };
    return s; };
  return { prepare: prep, async batch(stmts) { return Promise.all(stmts.map(s => s.run())); }, _db: db };
}
const mkEnv = () => ({ DB: d1(), SCOUT_TOKEN: "t", ASSETS: { fetch: () => new Response("") } });
const REPO = "prism-ml/Ternary-Bonsai-2.5-27B-GGUF", ID = `model:${REPO}`, FILE = "Ternary-Bonsai-2.5-27B-Q2_0.gguf";
const INFO = { id: REPO, sha: "28a7093", gated: false, likes: 857, usedStorage: 60e9, createdAt: "2026-11-24T16:32:20.000Z",
  lastModified: "2026-11-24T21:12:50.000Z", library_name: "llama.cpp", tags: ["gguf"], cardData: { license: "apache-2.0" } };

async function withHub(fn) {
  const real = globalThis.fetch;
  globalThis.fetch = async u => {
    const url = new URL(String(u instanceof Request ? u.url : u));
    if (url.origin !== "https://huggingface.co") throw new Error(`unexpected fetch: ${url}`);
    if (url.pathname.includes("/tree/")) return Response.json([{ type: "file", path: FILE, size: 9e9 }, { type: "file", path: "other-Q8_0.gguf", size: 30e9 }]);
    return Response.json(INFO);
  };
  try { return await fn(); } finally { globalThis.fetch = real; }
}
const add = (env, body) => worker.fetch(new Request("https://x/api/picks/add", { method: "POST",
  headers: { "content-type": "application/json", authorization: "Bearer t" }, body: JSON.stringify(body) }), env).then(r => r.json());
const row = env => { const r = env.DB._db.prepare("SELECT extra, size_bytes FROM picks WHERE id=?").get(ID); return { extra: JSON.parse(r.extra), size: r.size_bytes }; };
// what a scan builds for the same repo: no include, the whole repo's size
const scanCandidate = () => ({ id: ID, kind: "model", repo: REPO, sha: "28a7093", extra: { mlx: false }, size_bytes: 60e9,
  created: INFO.createdAt, lastModified: INFO.lastModified, theme: "agents", gated: "false", license: "apache-2.0" });

test("a scan seeing the repo again keeps the one-file include, how it was added and its size", async () => {
  const env = mkEnv();
  await withHub(() => add(env, { repo: REPO, kind: "model", include: [FILE], via: "search" }));
  const before = row(env);
  assert.deepEqual(before.extra.include, [FILE]);
  await upsertPick(env, scanCandidate(), 60, ["scan"], [], [], "2026-12-08T00:00:00.000Z").run();
  const after = row(env);
  assert.deepEqual(after.extra.include, [FILE]);
  assert.equal(after.extra.added, "search");
  assert.equal(after.size, before.size);
  assert.equal(after.extra.modified, INFO.lastModified);       // the scan's own fields still land
});

test("an explicit add without include replaces the earlier one-file choice", async () => {
  const env = mkEnv();
  await withHub(() => add(env, { repo: REPO, kind: "model", include: [FILE], via: "search" }));
  await withHub(() => add(env, { repo: REPO, kind: "model", via: "search" }));
  assert.equal(row(env).extra.include, undefined);
});

test("a scan of a pick that never had an include behaves as before", async () => {
  const env = mkEnv();
  await upsertPick(env, { ...scanCandidate(), size_bytes: 5e9 }, 60, ["scan"], [], [], "2026-12-01T00:00:00.000Z").run();
  await upsertPick(env, { ...scanCandidate(), size_bytes: null }, 61, ["scan"], [], [], "2026-12-08T00:00:00.000Z").run();
  const r = row(env);
  assert.equal(r.extra.include, undefined);
  assert.equal(r.extra.added, undefined);
  assert.equal(r.size, 5e9);                                    // COALESCE keeps a known size when the scan has none
});
