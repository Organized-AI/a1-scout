// Worker contract for the live Hugging Face search and the newest-first picks order:
//   GET /api/hub/search asks the Hub (stubbed here) by name, owner/name or a pasted link, newest first by default, and
//   says which results are already picks; GET /api/hub/files lists a repo's big files; POST /api/picks/add keeps the
//   Hub dates; GET /api/picks?sort=recent orders by Hub release date; POST /api/picks/dates fills dates on older picks.
// D1 is a node:sqlite shim loaded with schema.sql, so the real SQL (json_extract, json_set) runs against the real table.
//   cd ~/nvme-stash/a1-scout && node --test tests/worker_hub.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import worker from "../src/index.js";
import { repoFromQuery } from "../src/hub.js";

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
const req = (env, path, { method = "GET", body, token = "t" } = {}) => worker.fetch(new Request("https://x" + path, { method,
  headers: { "content-type": "application/json", ...(token === null ? {} : { authorization: `Bearer ${token}` }) },
  body: body && JSON.stringify(body) }), env);
const get = (env, path) => req(env, path).then(r => r.json());
const ids = list => list.map(r => r.id);
function seed(env, rows) {
  const ins = env.DB._db.prepare(`INSERT INTO picks (id, kind, extra, repo, score, theme, reasons, matched_repos, flags, status, first_seen, last_seen)
    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)`);
  for (const r of rows) ins.run(`${r.kind}:${r.repo}`, r.kind, r.extra === null ? null : JSON.stringify(r.extra || {}), r.repo, r.score ?? 50, "agents", "[]", "[]", "[]",
    r.status || "new", r.first_seen || "2026-11-01T00:00:00.000Z", r.first_seen || "2026-11-01T00:00:00.000Z");
}

// The Hub, stubbed: `answer(path, query)` returns a body, or a number for that HTTP status. Every request is recorded.
async function withHub(answer, fn) {
  const real = globalThis.fetch, seen = [];
  globalThis.fetch = async u => {
    const url = new URL(String(u instanceof Request ? u.url : u));
    if (url.origin !== "https://huggingface.co") throw new Error(`unexpected fetch: ${url}`);
    const path = url.pathname.replace(/^\/api\//, ""); seen.push({ path, q: url.searchParams });
    const body = answer(path, url.searchParams);
    return typeof body === "number" ? new Response("{}", { status: body }) : new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
  };
  try { return await fn(seen); } finally { globalThis.fetch = real; }
}

const BONSAI = { id: "prism-ml/Ternary-Bonsai-2.5-27B-GGUF", sha: "28a7093", gated: false, likes: 857, downloads: 554366, trendingScore: 696,
  createdAt: "2026-11-24T16:32:20.000Z", lastModified: "2026-11-24T21:12:50.000Z", library_name: "llama.cpp", pipeline_tag: "text-generation",
  tags: ["llama.cpp", "gguf", "ternary"], cardData: { license: "apache-2.0" } };
const MLX = { id: "prism-ml/Ternary-Bonsai-2.5-27B-mlx-2bit", sha: "9f1", gated: false, likes: 71, downloads: 9000, trendingScore: 40,
  createdAt: "2026-11-24T18:38:32.000Z", lastModified: "2026-11-25T00:00:00.000Z", library_name: "mlx", tags: ["mlx"],
  safetensors: { parameters: { U8: 6_000_000_000 } }, cardData: { license: "apache-2.0" } };

test("a pasted link, an owner/name and plain words are told apart", () => {
  assert.deepEqual(repoFromQuery("https://huggingface.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF"), { repo: "prism-ml/Ternary-Bonsai-2.5-27B-GGUF", kind: null });
  assert.deepEqual(repoFromQuery("huggingface.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF/tree/main?x=1"), { repo: "prism-ml/Ternary-Bonsai-2.5-27B-GGUF", kind: null });
  assert.deepEqual(repoFromQuery("https://huggingface.co/datasets/glaiveai/glaive-function-calling-v2"), { repo: "glaiveai/glaive-function-calling-v2", kind: "dataset" });
  assert.deepEqual(repoFromQuery("https://hf.co/spaces/gradio/text-to-sql"), { repo: "gradio/text-to-sql", kind: "space" });
  assert.deepEqual(repoFromQuery(" mlx-community/Qwen3-4B-4bit "), { repo: "mlx-community/Qwen3-4B-4bit", kind: null });
  assert.equal(repoFromQuery("ternary bonsai"), null);
  assert.equal(repoFromQuery("bonsai"), null);
  assert.equal(repoFromQuery("https://example.com/a/b"), null);
});

test("search asks the Hub newest first and marks results that are already picks", async () => {
  const env = mkEnv();
  seed(env, [{ kind: "model", repo: MLX.id, status: "approved" }]);
  await withHub(() => [MLX, BONSAI], async seen => {
    const r = await get(env, "/api/hub/search?q=bonsai");
    assert.equal(seen.length, 1);
    assert.equal(seen[0].path, "models");
    assert.equal(seen[0].q.get("search"), "bonsai");
    assert.equal(seen[0].q.get("sort"), "createdAt");                 // newest first is the default
    assert.equal(seen[0].q.get("direction"), "-1");
    assert.ok(seen[0].q.getAll("expand[]").includes("createdAt"));
    assert.deepEqual(ids(r.results), [`model:${MLX.id}`, `model:${BONSAI.id}`]);   // the Hub's order is kept
    assert.equal(r.sort, "recent");
    const [mlx, gguf] = r.results;
    assert.equal(mlx.pick, "approved"); assert.equal(gguf.pick, null);
    assert.deepEqual(mlx.formats, ["mlx"]); assert.deepEqual(gguf.formats, ["gguf"]);
    assert.equal(mlx.size_bytes, null); assert.equal(gguf.size_bytes, null);   // no size from the list: parameter counts mislead for packed weights
    assert.equal(gguf.created, BONSAI.createdAt); assert.equal(gguf.license, "apache-2.0"); assert.equal(gguf.downloads, 554366);
  });
});

test("a pasted link puts that repo first, whatever the search index returns", async () => {
  const env = mkEnv();
  await withHub(path => path === `models/${BONSAI.id}` ? BONSAI : [MLX, BONSAI], async seen => {
    const r = await get(env, `/api/hub/search?q=${encodeURIComponent("https://huggingface.co/" + BONSAI.id)}&sort=likes`);
    assert.deepEqual(seen.map(s => s.path).sort(), ["models", `models/${BONSAI.id}`]);
    assert.equal(seen.find(s => s.path === "models").q.get("search"), BONSAI.id);
    assert.equal(seen.find(s => s.path === "models").q.get("sort"), "likes");
    assert.deepEqual(ids(r.results), [`model:${BONSAI.id}`, `model:${MLX.id}`]);   // exact hit first, and not listed twice
    assert.equal(r.results[0].exact, true);
  });
  // The repo is gone (the Hub answers 401 for one it won't show): the search results still come back.
  await withHub(path => path === "models" ? [MLX] : 401, async () => {
    const r = await get(env, `/api/hub/search?q=${encodeURIComponent("gone/model")}`);
    assert.deepEqual(ids(r.results), [`model:${MLX.id}`]);
  });
});

test("a /datasets/ link searches datasets; format and sort are checked before the Hub is asked", async () => {
  const env = mkEnv();
  const DS = { id: "glaiveai/glaive-function-calling-v2", sha: "d1", likes: 300, downloads: 5, createdAt: "2026-02-01T00:00:00.000Z", mainSize: 2.3e8,
    description: "  Function   calling\n data ", cardData: { license: ["apache-2.0", "mit"] } };
  await withHub(path => path.startsWith("datasets/") ? DS : [DS], async seen => {
    const r = await get(env, `/api/hub/search?q=${encodeURIComponent("https://huggingface.co/datasets/" + DS.id)}&kind=model`);
    assert.ok(seen.every(s => s.path.startsWith("datasets")));
    assert.equal(r.kind, "dataset");
    assert.equal(r.results[0].size_bytes, 2.3e8); assert.equal(r.results[0].license, "apache-2.0,mit"); assert.equal(r.results[0].summary, "Function calling data");
  });
  await withHub(() => [], async seen => {
    await get(env, "/api/hub/search?q=qwen&format=gguf&sort=trending&limit=500");
    assert.equal(seen[0].q.get("filter"), "gguf"); assert.equal(seen[0].q.get("sort"), "trendingScore"); assert.equal(seen[0].q.get("limit"), "100");
    await get(env, "/api/hub/search");                                // an empty box lists the newest
    assert.equal(seen[1].q.get("search"), null); assert.equal(seen[1].q.get("sort"), "createdAt");
    for (const bad of ["?kind=paper", "?sort=score", "?kind=space&sort=downloads", "?kind=dataset&format=gguf", "?format=onnx"]) {
      const res = await req(env, "/api/hub/search" + bad);
      assert.equal(res.status, 400, bad);
    }
    assert.equal(seen.length, 2);                                     // none of the bad ones reached the Hub
  });
});

test("search needs sign-in, and a Hub failure is a 502 with a plain message", async () => {
  const env = mkEnv();
  assert.equal((await req(env, "/api/hub/search?q=x", { token: null })).status, 401);
  assert.equal((await req(env, "/api/hub/files?repo=a/b", { token: null })).status, 401);
  assert.equal((await req(env, "/api/picks/dates", { method: "POST", token: null })).status, 401);
  await withHub(() => 429, async () => {
    const res = await req(env, "/api/hub/search?q=x");
    assert.equal(res.status, 502);
    assert.match((await res.json()).error, /Hugging Face didn't answer: HF 429/);
  });
});

test("files lists a repo's big files and its whole size", async () => {
  const env = mkEnv();
  const tree = [{ type: "directory", path: "presets", size: 0 }, { type: "file", path: "README.md", size: 35887 },
    { type: "file", path: "Ternary-Bonsai-2.5-27B-PQ2_0.gguf", size: 7253354848 }, { type: "file", path: "Ternary-Bonsai-2.5-27B-PQ2_0-mtp.gguf", size: 7492338944 }];
  await withHub(() => tree, async seen => {
    const r = await get(env, `/api/hub/files?repo=${BONSAI.id}`);
    assert.equal(seen[0].path, `models/${BONSAI.id}/tree/main`);
    assert.equal(r.total_bytes, 35887 + 7253354848 + 7492338944); assert.equal(r.count, 3);
    assert.deepEqual(r.files.map(f => f.path), ["Ternary-Bonsai-2.5-27B-PQ2_0-mtp.gguf", "Ternary-Bonsai-2.5-27B-PQ2_0.gguf"]);
    assert.equal((await req(env, "/api/hub/files?repo=../etc")).status, 400);
    assert.equal(seen.length, 1);
  });
});

test("a pick added from the search keeps its Hub dates and its one chosen file", async () => {
  const env = mkEnv();
  const file = "Ternary-Bonsai-2.5-27B-PQ2_0.gguf";
  await withHub(path => path.includes("/tree/") ? [{ type: "file", path: file, size: 7253354848 }, { type: "file", path: "other.gguf", size: 6e9 }]
    : { ...BONSAI, usedStorage: 4e10 }, async () => {
    const a = await req(env, "/api/picks/add", { method: "POST", body: { repo: BONSAI.id, kind: "model", via: "search", source: "added from Hugging Face search", include: [file] } }).then(r => r.json());
    assert.equal(a.ok, true); assert.equal(a.size_bytes, 7253354848);   // sized as the one file, not the 40 GB repo
    const [p] = await get(env, "/api/picks?status=new&kind=model&sort=recent&include_ok=1");
    assert.equal(p.id, `model:${BONSAI.id}`);
    assert.equal(p.extra.created, BONSAI.createdAt); assert.equal(p.extra.modified, BONSAI.lastModified);
    assert.equal(p.extra.added, "search"); assert.deepEqual(p.extra.include, [file]);
    assert.equal(p.reasons[0], "added from Hugging Face search");
  });
});

test("sort=recent is newest on the Hub first across statuses; picks without a Hub date use the day Scout found them", async () => {
  const env = mkEnv();
  seed(env, [
    { kind: "model", repo: "a/old-high-score", score: 95, status: "approved", extra: { created: "2025-03-01T00:00:00.000Z" } },
    { kind: "model", repo: "b/newest", score: 40, status: "skipped", extra: { created: "2026-11-24T16:32:20.000Z" } },
    { kind: "model", repo: "c/no-date-found-nov", score: 60, extra: {}, first_seen: "2026-11-10T00:00:00.000Z" },
    { kind: "model", repo: "d/null-extra", score: 60, extra: null, first_seen: "2026-10-01T00:00:00.000Z" },
    { kind: "model", repo: "e/tie-b", score: 10, extra: { created: "2026-06-01T00:00:00.000Z" } },
    { kind: "model", repo: "e/tie-a", score: 10, extra: { created: "2026-06-01T00:00:00.000Z" } },
    { kind: "dataset", repo: "f/dataset", score: 99, extra: { created: "2026-11-28T00:00:00.000Z" } },
  ]);
  const order = ["b/newest", "c/no-date-found-nov", "d/null-extra", "e/tie-a", "e/tie-b", "a/old-high-score"].map(r => `model:${r}`);
  assert.deepEqual(ids(await get(env, "/api/picks?kind=model&sort=recent")), order);
  assert.deepEqual(ids(await get(env, "/api/picks?sort=recent")), ["dataset:f/dataset", ...order]);
  // pages don't overlap or skip (id breaks the tie)
  const pages = [];
  for (let off = 0; off < 6; off += 2) pages.push(...await get(env, `/api/picks?kind=model&sort=recent&limit=2&offset=${off}`));
  assert.deepEqual(ids(pages), order);
  // the Mac agent's calls carry no sort: still best score first
  assert.deepEqual(ids(await get(env, "/api/picks?status=approved")), ["model:a/old-high-score"]);
  assert.equal((await get(env, "/api/picks?status=new"))[0].id, "dataset:f/dataset");
});

test("dates fills older picks from the Hub, marks repos that are gone, and retries the ones the Hub refused", async () => {
  const env = mkEnv();
  seed(env, [
    { kind: "model", repo: "a/has-date", extra: { created: "2026-01-01T00:00:00.000Z" } },
    { kind: "model", repo: "b/needs", extra: { pipeline: "text-generation" } },
    { kind: "dataset", repo: "c/needs", extra: null },
    { kind: "space", repo: "d/gone", extra: {} },
    { kind: "model", repo: "e/limited", extra: {} },
    { kind: "paper", repo: "2510.01234", extra: {} },                 // papers and collections aren't asked about
  ]);
  const answer = path => path === "spaces/d/gone" ? 401 : path === "models/e/limited" ? 429
    : { id: path.split("/").slice(1).join("/"), createdAt: "2026-05-05T00:00:00.000Z", lastModified: "2026-06-06T00:00:00.000Z" };
  await withHub(answer, async seen => {
    const r = await req(env, "/api/picks/dates", { method: "POST" }).then(r => r.json());
    assert.deepEqual(r, { filled: 2, gone: 1, failed: 1, left: 1 });
    assert.deepEqual(seen.map(s => s.path).sort(), ["datasets/c/needs", "models/b/needs", "models/e/limited", "spaces/d/gone"]);
    const by = Object.fromEntries((await get(env, "/api/picks?sort=recent")).map(p => [p.repo, p.extra]));
    assert.deepEqual(by["b/needs"], { pipeline: "text-generation", created: "2026-05-05T00:00:00.000Z", modified: "2026-06-06T00:00:00.000Z" });   // what was there stays
    assert.equal(by["c/needs"].created, "2026-05-05T00:00:00.000Z");
    assert.deepEqual(by["d/gone"], { no_date: 1 });
    assert.deepEqual(by["e/limited"], {});
    const again = await req(env, "/api/picks/dates", { method: "POST" }).then(r => r.json());
    assert.deepEqual(again, { filled: 0, gone: 0, failed: 1, left: 1 });     // only the rate-limited one is asked again
    assert.equal(seen.length, 5);
  });
});
