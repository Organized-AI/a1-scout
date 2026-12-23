import { test } from "node:test";
import assert from "node:assert/strict";
import { scanRepoSecurity, scanSecurityPick, secDownloadOk, validSecurityRepoId, gradeUnscannedPicks, parseGgufMetadata } from "../src/security.js";
import worker, { upsertPick } from "../src/index.js";
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";

const SHA = "a".repeat(40);
const cleanTemplate = "{{ messages }}";

function metadata(sha = SHA) {
  return {
    sha, author: "Qwen", downloads: 100000, likes: 1000, tags: [],
    siblings: [
      { rfilename: "model.safetensors" },
      { rfilename: "tokenizer_config.json" },
    ],
    config: { chat_template: cleanTemplate },
  };
}

function mockHub({ scansDone = true, actual = cleanTemplate, repo = "Qwen/Qwen4-35B-A3B",
  blobs = null, lastModified = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString(), issues = [] } = {}) {
  const calls = [];
  const meta = metadata();
  meta.author = repo.split("/")[0];
  meta.lastModified = lastModified;
  if (blobs) meta.siblings = blobs.map(({ file }) => ({ rfilename: file }));
  const apiPath = `/api/models/${repo}`;
  const fetch = async input => {
    const url = new URL(String(input));
    calls.push(url.href);
    if (url.pathname.endsWith(`/revision/${SHA}`) && url.searchParams.get("blobs") === "true")
      return Response.json({ sha: SHA, siblings: blobs?.map(({ file, ...rest }) => ({ rfilename: file, ...rest })) ?? null });
    if (url.pathname.endsWith(`/revision/${SHA}`)) return Response.json(meta);
    if (url.pathname === apiPath)
      return Response.json({ sha: SHA, securityRepoStatus: { scansDone, filesWithIssues: issues } });
    if (url.pathname.endsWith(`/resolve/${SHA}/chat_template.jinja`)) return new Response(actual);
    if (url.pathname.endsWith(`/resolve/${SHA}/tokenizer_config.json`))
      return Response.json({ chat_template: actual });
    throw new Error(`unexpected URL: ${url.href}`);
  };
  return { fetch, calls };
}

test("repo IDs reject path traversal and malformed Hub paths", () => {
  assert.equal(validSecurityRepoId("Qwen/Qwen4-35B-A3B"), true);
  for (const bad of ["../evil/model", "owner/name/extra", "https://evil.test/x/y", "foo/../bar"])
    assert.equal(validSecurityRepoId(bad), false, bad);
});

// A pick graded for the revision it is pinned to.
const graded = (grade, sha = SHA, revision = sha) => ({ kind: "model", sec_grade: grade, sha, sec_report: JSON.stringify({ overall: grade, revision, scope: { include: null } }) });

test("only A/B grades pass the hard model/dataset gate", () => {
  for (const grade of ["A", "B"])
    assert.equal(secDownloadOk(graded(grade)), true);
  for (const grade of [undefined, null, "C", "D", "E", "F", "Z"])
    assert.equal(secDownloadOk(graded(grade)), false, String(grade));
  assert.equal(secDownloadOk({ ...graded("C"), kind: "dataset" }), false);
  assert.equal(secDownloadOk({ kind: "space", sec_grade: null }), true);
});

test("Qwen scan is pinned to the requested commit and returns a clear grade only when all checks pass", async () => {
  const oldFetch = globalThis.fetch;
  const hub = mockHub();
  globalThis.fetch = hub.fetch;
  try {
    const report = await scanRepoSecurity("Qwen/Qwen4-35B-A3B", "model", {}, SHA);
    assert.equal(report.overall, "A");
    assert.equal(report.revision, SHA);
    assert.equal(report.layers.L1_file.grade, "A");
    assert.equal(report.layers.L1_file.evidence.hf_scans_done, true);
    assert.equal(report.layers.L2_template.grade, "A");
    assert.equal(report.layers.L5_provenance.grade, "A");
    assert.ok(hub.calls.some(u => u.includes(`/revision/${SHA}?full=true`)));
    assert.ok(hub.calls.some(u => u.includes(`/resolve/${SHA}/tokenizer_config.json`)));
  } finally { globalThis.fetch = oldFetch; }
});

test("missing Hub malware-scan completion or a template mismatch cannot pass", async () => {
  const oldFetch = globalThis.fetch;
  globalThis.fetch = mockHub({ scansDone: false }).fetch;
  try {
    const report = await scanRepoSecurity("Qwen/Qwen4-35B-A3B", "model", {}, SHA);
    assert.equal(report.overall, "C");
    assert.equal(secDownloadOk({ kind: "model", sec_grade: report.overall }), false);
  } finally { globalThis.fetch = oldFetch; }
  globalThis.fetch = mockHub({ actual: "{{ messages }} https://bad.example" }).fetch;
  try {
    const report = await scanRepoSecurity("Qwen/Qwen4-35B-A3B", "model", {}, SHA);
    assert.equal(report.overall, "F");
    assert.equal(report.layers.L2_template.evidence.mismatch, true);
  } finally { globalThis.fetch = oldFetch; }
});

test("incomplete Hub status remains held unless the documented large-safetensors exception is fully evidenced", async () => {
  const blobs = [
    { file: "model-00001-of-00002.safetensors", size: 2_500_000_000 },
    { file: "model-00002-of-00002.safetensors", size: 1_500_000_000 },
    { file: "config.json", size: 4000 },
    { file: "tokenizer_config.json", size: 5000 },
    { file: "chat_template.jinja", size: 12000 },
    { file: "README.md", size: 20000 },
    { file: ".gitattributes", size: 1500 },
  ];
  const oldFetch = globalThis.fetch;
  const hub = mockHub({ scansDone: false, repo: "mlx-community/Qwen4-35B-A3B-4bit", blobs });
  globalThis.fetch = hub.fetch;
  try {
    const report = await scanRepoSecurity("mlx-community/Qwen4-35B-A3B-4bit", "model", {}, SHA);
    assert.equal(report.layers.L1_file.grade, "B");
    assert.equal(report.overall, "B");
    assert.equal(report.recommendation, "clear");
    assert.equal(report.layers.L1_file.evidence.hf_scans_done, false);
    assert.equal(report.layers.L1_file.evidence.hf_large_safetensors_exception.applied, true);
    assert.equal(report.layers.L1_file.evidence.hf_large_safetensors_exception.oversized_files.length, 1);
    assert.ok(hub.calls.some(url => url.includes("blobs=true")));
  } finally { globalThis.fetch = oldFetch; }
});

test("large-safetensors exception fails closed on scripts, pickles, scanner issues, or recent commits", async () => {
  const base = [
    { file: "model.safetensors", size: 2_500_000_000 },
    { file: "config.json", size: 4000 },
    { file: "tokenizer_config.json", size: 5000 },
    { file: "chat_template.jinja", size: 12000 },
  ];
  const cases = [
    { blobs: [...base, { file: "load.py", size: 5000 }] },
    { blobs: [...base, { file: "weights.bin", size: 5000 }] },
    { blobs: base, issues: [{ path: "README.md", status: "infected" }] },
    { blobs: base, lastModified: new Date().toISOString() },
    { blobs: base.map(({ file }) => ({ file })) },
    { blobs: [...base, { file: "payload.dat", size: 3000 }] },
  ];
  const oldFetch = globalThis.fetch;
  try {
    for (const options of cases) {
      globalThis.fetch = mockHub({ scansDone: false, repo: "mlx-community/Qwen4-35B-A3B-4bit", ...options }).fetch;
      const report = await scanRepoSecurity("mlx-community/Qwen4-35B-A3B-4bit", "model", {}, SHA);
      assert.notEqual(report.overall, "B", JSON.stringify(options));
      assert.equal(secDownloadOk({ kind: "model", sec_grade: report.overall }), false);
    }
  } finally { globalThis.fetch = oldFetch; }
});

function picksDb(rows) {
  return { prepare(sql) {
    const q = { bind() { return q; }, async all() { return { results: rows }; }, async first() { return null; }, async run() { return {}; } };
    return q;
  } };
}

test("an A/B grade passes only for the revision it was given for", () => {
  const other = "b".repeat(40);
  assert.equal(secDownloadOk(graded("A", other, SHA)), false, "graded at one commit, pinned to another");
  assert.equal(secDownloadOk({ kind: "model", sec_grade: "A", sha: SHA }), false, "no report");
  assert.equal(secDownloadOk({ kind: "model", sec_grade: "A", sha: null, sec_report: JSON.stringify({ revision: SHA }) }), false, "no pin");
  assert.equal(secDownloadOk({ kind: "model", sec_grade: "A", sha: SHA, sec_report: "{not json" }), false, "unreadable report");
  assert.equal(secDownloadOk(graded("A", SHA.toUpperCase(), SHA)), true, "case does not matter");
});

test("Worker approved-download feed withholds unscanned, C, D, and F models", async () => {
  const rows = ["A", "B", null, "C", "D", "F"].map((grade, i) => ({
    sha: SHA, sec_report: JSON.stringify({ revision: SHA, scope: { include: null } }),
    id: `model:owner/r${i}`, kind: "model", repo: `owner/r${i}`, status: "approved", sec_grade: grade,
    reasons: "[]", matched_repos: "[]", flags: "[]", extra: "{}", score: 90,
  }));
  rows.push({ id: "space:owner/demo", kind: "space", repo: "owner/demo", status: "approved", sec_grade: null,
    reasons: "[]", matched_repos: "[]", flags: "[]", extra: "{}", score: 50 });
  const env = { DB: picksDb(rows), SCOUT_TOKEN: "test-token", ASSETS: { fetch: async () => new Response("") } };
  const req = new Request("https://x/api/picks?status=approved&include_ok=1&security_ok=1", { headers: { authorization: "Bearer test-token" } });
  const res = await worker.fetch(req, env);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.deepEqual(body.map(p => p.repo), ["owner/r0", "owner/r1", "owner/demo"]);
});

test("security scan route is private", async () => {
  const env = { DB: picksDb([]), SCOUT_TOKEN: "test-token", ASSETS: { fetch: async () => new Response("") } };
  const res = await worker.fetch(new Request("https://x/api/picks/scan", { method: "POST", body: "{}" }), env);
  assert.equal(res.status, 401);
});

// D1 over node:sqlite with the real schema, for the SQL that decides grades.
function sqliteD1() {
  const db = new DatabaseSync(":memory:");
  db.exec(readFileSync(new URL("../schema.sql", import.meta.url), "utf8"));
  return { raw: db, prepare(sql) {
    let args = [];
    const q = { bind(...a) { args = a; return q; },
      async run() { db.prepare(sql).run(...args); return {}; },
      async first() { return db.prepare(sql).get(...args) ?? null; },
      async all() { return { results: db.prepare(sql).all(...args) }; } };
    return q;
  } };
}

test("a pick seen again at a new revision loses its grade; the same revision keeps it", async () => {
  const env = { DB: sqliteD1() };
  const pick = { id: "model:owner/m", kind: "model", repo: "owner/m", sha: SHA, theme: "t" };
  await upsertPick(env, pick, 80, [], [], [], "2026-12-09T00:00:00Z", "approved").run();
  env.DB.raw.prepare("UPDATE picks SET sec_grade='A', sec_report=?, sec_scanned_at='2026-12-09T00:00:00Z' WHERE id=?")
    .run(JSON.stringify({ revision: SHA, scope: { include: null } }), pick.id);
  await upsertPick(env, pick, 81, [], [], [], "2026-12-09T01:00:00Z").run();
  assert.equal(env.DB.raw.prepare("SELECT sec_grade FROM picks WHERE id=?").get(pick.id).sec_grade, "A", "same sha keeps the grade");
  await upsertPick(env, { ...pick, sha: "c".repeat(40) }, 81, [], [], [], "2026-12-09T02:00:00Z").run();
  const row = env.DB.raw.prepare("SELECT sha, sec_grade, sec_report, status FROM picks WHERE id=?").get(pick.id);
  assert.deepEqual([row.sha, row.sec_grade, row.sec_report, row.status], ["c".repeat(40), null, null, "approved"]);
  assert.equal(secDownloadOk({ ...row, kind: "model" }), false);
});

test("grading queue: approved picks first, scan errors become E and are retried after an hour, never downloadable", async () => {
  const env = { DB: sqliteD1() };
  const add = (id, status, score, extra = "") => env.DB.raw.prepare(`INSERT INTO picks (id,kind,repo,score,status,first_seen,last_seen${extra ? ",sec_grade,sec_scanned_at" : ""}) VALUES (?,?,?,?,?,?,?${extra ? ",?,?" : ""})`)
    .run(id, "model", id.split(":")[1], score, status, "t", "t", ...(extra ? extra : []));
  add("model:o/new-high", "new", 99);
  add("model:o/approved-low", "approved", 10);
  add("model:o/err-old", "new", 50, ["E", new Date(Date.now() - 2 * 3600e3).toISOString()]);
  add("model:o/err-fresh", "new", 60, ["E", new Date().toISOString()]);
  const realFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response("rate limited", { status: 429 });
  try {
    const out = await gradeUnscannedPicks(env, 10);
    assert.deepEqual(out.map(o => o.id), ["model:o/approved-low", "model:o/new-high", "model:o/err-old"]);
    assert.ok(out.every(o => o.grade === "E"));
  } finally { globalThis.fetch = realFetch; }
  assert.equal(secDownloadOk({ kind: "model", sec_grade: "E", sha: SHA, sec_report: JSON.stringify({ revision: SHA }) }), false);
});

function datasetHub({ author, files }) {
  const meta = { sha: SHA, author, downloads: 5000, likes: 40, tags: [], cardData: {}, siblings: files.map(f => ({ rfilename: f })) };
  return async input => {
    const url = new URL(String(input));
    if (url.pathname === `/api/datasets/${author}/d/revision/${SHA}`) return Response.json(meta);
    throw new Error(`unexpected URL: ${url.href}`);
  };
}

test("datasets: plain data files are clear, archives are B, scripts are D; an unknown account is C, not D for lacking a base model", async () => {
  const realFetch = globalThis.fetch;
  try {
    globalThis.fetch = datasetHub({ author: "allenai", files: ["data/train-00000.parquet", "README.md", ".gitattributes"] });
    let rep = await scanRepoSecurity("allenai/d", "dataset", {}, SHA);
    assert.deepEqual([rep.layers.L1_file.grade, rep.layers.L5_provenance.grade, rep.overall], ["A", "A", "A"]);
    globalThis.fetch = datasetHub({ author: "allenai", files: ["audio.tar.gz", "meta.jsonl"] });
    rep = await scanRepoSecurity("allenai/d", "dataset", {}, SHA);
    assert.equal(rep.layers.L1_file.grade, "B");
    globalThis.fetch = datasetHub({ author: "allenai", files: ["d.py", "data.jsonl"] });
    rep = await scanRepoSecurity("allenai/d", "dataset", {}, SHA);
    assert.equal(rep.layers.L1_file.grade, "D", "a loading script is never run");
    globalThis.fetch = datasetHub({ author: "someuser", files: ["data.parquet"] });
    rep = await scanRepoSecurity("someuser/d", "dataset", {}, SHA);
    assert.deepEqual([rep.layers.L5_provenance.grade, rep.overall], ["C", "C"], "unknown account stays held");
  } finally { globalThis.fetch = realFetch; }
});


// ---- grades cover exact files ----

const u32 = n => { const b = Buffer.alloc(4); b.writeUInt32LE(n); return b; };
const u64 = n => { const b = Buffer.alloc(8); b.writeBigUInt64LE(BigInt(n)); return b; };
const gstr = t => Buffer.concat([u64(Buffer.byteLength(t)), Buffer.from(t)]);
// A GGUF header holding a float64, a string array of `vocab` tokens, a float64 array, then the template.
function gguf(template, { vocab = 3 } = {}) {
  const f64 = Buffer.alloc(8); f64.writeDoubleLE(1.5);
  const kv = [
    Buffer.concat([gstr("general.scale"), u32(12), f64]),
    Buffer.concat([gstr("tokenizer.ggml.tokens"), u32(9), u32(8), u64(vocab), ...Array.from({ length: vocab }, (_, i) => gstr(`token-${i}`))]),
    Buffer.concat([gstr("general.doubles"), u32(9), u32(12), u64(2), f64, f64]),
    ...(template == null ? [] : [Buffer.concat([gstr("tokenizer.chat_template"), u32(8), gstr(template)])]),
  ];
  return new Uint8Array(Buffer.concat([Buffer.from("GGUF"), u32(3), u64(0), u64(kv.length), ...kv]));
}
// files: { name: Uint8Array | HTTP status | Error }
function ggufHub(files, { displayed = cleanTemplate, secSha = SHA, secStatus = 200 } = {}) {
  const calls = [];
  return { calls, fetch: async (input, init = {}) => {
    const url = new URL(String(input));
    calls.push({ url: url.href, host: url.hostname, path: url.pathname, auth: init.headers?.authorization || null });
    if (url.pathname === `/api/models/bartowski/M-GGUF/revision/${SHA}`)
      return Response.json({ sha: SHA, author: "bartowski", downloads: 9, likes: 9, tags: [], gguf: { chat_template: displayed },
        siblings: Object.keys(files).map(f => ({ rfilename: f })) });
    if (url.pathname === "/api/models/bartowski/M-GGUF")
      return secStatus === 200 ? Response.json({ sha: secSha, securityRepoStatus: { scansDone: true, filesWithIssues: [] } }) : new Response("", { status: secStatus });
    const name = decodeURIComponent(url.pathname.split(`/resolve/${SHA}/`)[1] || url.pathname.slice(1));
    if (url.hostname === "huggingface.co") return new Response(null, { status: 302, headers: { location: `https://cdn.example/${encodeURIComponent(name)}` } });
    const f = files[name];
    if (f instanceof Error) throw f;
    if (typeof f === "number") return new Response("", { status: f });
    return new Response(f);
  } };
}
async function withFetch(fetch, fn) {
  const real = globalThis.fetch; globalThis.fetch = fetch;
  try { return await fn(); } finally { globalThis.fetch = real; }
}
const scanGguf = (hub, include = null, env = {}) => withFetch(hub.fetch, () => scanRepoSecurity("bartowski/M-GGUF", "model", env, SHA, include));
const EVIL = "{{ __import__ }}";

test("GGUF metadata: float64 values and arrays are eight bytes wide, so the template after them is found", () => {
  assert.equal(parseGgufMetadata(gguf(cleanTemplate))["tokenizer.chat_template"], cleanTemplate);
});

test("every GGUF a download would fetch is inspected; one bad file fails the pick", async () => {
  const files = { "a.gguf": gguf(cleanTemplate), "z.gguf": gguf(EVIL) };
  const whole = await scanGguf(ggufHub(files));
  assert.equal(whole.overall, "F");
  assert.ok(whole.layers.L2_template.evidence.findings.some(f => f.file === "z.gguf"));
  const onlyA = await scanGguf(ggufHub(files), ["a.gguf"]);
  assert.deepEqual([onlyA.overall, onlyA.scope], ["B", { include: ["a.gguf"] }]);
  const onlyZ = await scanGguf(ggufHub(files), ["z*"]);
  assert.equal(onlyZ.overall, "F", "the included file is the one inspected, not the first in the repo");
});

test("a projector GGUF without a template does not hold a clean model; an unreadable GGUF does", async () => {
  assert.equal((await scanGguf(ggufHub({ "a.gguf": gguf(cleanTemplate), "mmproj.gguf": gguf(null) }))).overall, "B");
  assert.equal((await scanGguf(ggufHub({ "a.gguf": gguf(cleanTemplate), "b.gguf": new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8]) }))).overall, "C");
  assert.equal((await scanGguf(ggufHub({ "a.gguf": gguf(EVIL), "b.gguf": 404 }))).overall, "F", "an unreadable file does not soften a worse finding");
});

test("a header longer than the first read is still parsed", async () => {
  assert.equal((await scanGguf(ggufHub({ "a.gguf": gguf(cleanTemplate, { vocab: 90000 }) }))).layers.L2_template.grade, "A");
});

test("include lists that cannot be matched to exact files, or too many GGUFs, are held", async () => {
  const files = { "a.gguf": gguf(cleanTemplate) };
  assert.equal((await scanGguf(ggufHub(files), ["[ab].gguf"])).overall, "C");
  assert.equal((await scanGguf(ggufHub(files), ["missing.gguf"])).overall, "C");
  const many = Object.fromEntries(Array.from({ length: 25 }, (_, i) => [`q${i}.gguf`, files["a.gguf"]]));
  const hub = ggufHub(many);
  assert.equal((await scanGguf(hub)).overall, "C");
  assert.equal(hub.calls.filter(c => c.path.includes("/resolve/")).length, 0);
  assert.equal((await scanGguf(ggufHub(many), ["q3.gguf"])).overall, "B");
});

test("the HF token reaches huggingface.co for file reads and never the redirect target", async () => {
  const hub = ggufHub({ "a.gguf": gguf(cleanTemplate) });
  await scanGguf(hub, null, { HF_TOKEN: "hf_test" });
  const file = hub.calls.filter(c => c.path.includes("a.gguf"));
  assert.deepEqual(file.map(c => [c.host, c.auth]), [["huggingface.co", "Bearer hf_test"], ["cdn.example", null]]);
});

test("outages throw so the pick is retried; definite refusals grade C", async () => {
  await assert.rejects(scanGguf(ggufHub({ "a.gguf": 503 })));
  await assert.rejects(scanGguf(ggufHub({ "a.gguf": 429 })));
  await assert.rejects(scanGguf(ggufHub({ "a.gguf": new TypeError("network") })));
  await assert.rejects(scanGguf(ggufHub({ "a.gguf": gguf(cleanTemplate) }, { secStatus: 503 })));
  assert.equal((await scanGguf(ggufHub({ "a.gguf": 403 }))).overall, "C");
  assert.equal((await scanGguf(ggufHub({ "a.gguf": gguf(cleanTemplate) }, { secStatus: 403 }))).overall, "C");
});

test("a malware-scan status for another commit, or for none, is not evidence", async () => {
  for (const secSha of ["b".repeat(40), null])
    assert.equal((await scanGguf(ggufHub({ "a.gguf": gguf(cleanTemplate) }, { secSha }))).layers.L1_file.grade, "C");
});

test("the gate refuses a grade given for other files, or one that does not say which", () => {
  const pick = (scope, include) => ({ kind: "model", sec_grade: "A", sha: SHA, extra: include ? { include } : {}, sec_report: JSON.stringify({ revision: SHA, scope }) });
  assert.equal(secDownloadOk(pick(undefined, null)), false);
  assert.equal(secDownloadOk(pick({ include: ["a.gguf"] }, null)), false);
  assert.equal(secDownloadOk(pick({ include: null }, ["a.gguf"])), false);
  assert.equal(secDownloadOk(pick({ include: ["a.gguf"] }, ["b.gguf"])), false);
  assert.equal(secDownloadOk(pick({ include: ["b", "a"] }, ["a", "b"])), true, "order does not matter");
  assert.equal(secDownloadOk({ ...pick({ include: ["a"] }), extra: '{"include":["a"]}' }), true, "raw D1 row");
});

const gradeOf = (env, id) => env.DB.raw.prepare("SELECT sha, sec_grade, sec_report FROM picks WHERE id=?").get(id);

test("choosing other files clears the grade; a scan that keeps the include list keeps it", async () => {
  const env = { DB: sqliteD1() };
  const pick = { id: "model:o/m", kind: "model", repo: "o/m", sha: SHA, theme: "t", extra: { include: ["a.gguf"] } };
  const stamp = () => env.DB.raw.prepare("UPDATE picks SET sec_grade='A', sec_report='{}' WHERE id=?").run(pick.id);
  await upsertPick(env, pick, 80, [], [], [], "t", "approved", true).run(); stamp();
  await upsertPick(env, { ...pick, extra: {} }, 80, [], [], [], "t").run();
  assert.equal(gradeOf(env, pick.id).sec_grade, "A", "background scan kept the include list");
  await upsertPick(env, { ...pick, extra: { include: ["b.gguf"] } }, 80, [], [], [], "t", "new", true).run();
  assert.equal(gradeOf(env, pick.id).sec_grade, null); stamp();
  await upsertPick(env, { ...pick, extra: {} }, 80, [], [], [], "t", "new", true).run();
  assert.equal(gradeOf(env, pick.id).sec_grade, null, "adding the whole repo on purpose");
});

test("grades from before scopes, or for other files, are redone for the files the pick downloads; current ones are left alone", async () => {
  const env = { DB: sqliteD1() };
  const add = (id, report, extra) => env.DB.raw.prepare(`INSERT INTO picks (id,kind,repo,sha,score,status,first_seen,last_seen,extra,sec_grade,sec_report,sec_scanned_at)
    VALUES (?,'model','bartowski/M-GGUF',?,1,'approved','t','t',?,'A',?,'t')`).run(id, SHA, JSON.stringify(extra), report);
  add("old", JSON.stringify({ revision: SHA }), { include: ["z.gguf"] });
  add("other", JSON.stringify({ revision: SHA, scope: { include: ["a.gguf"] } }), { include: ["z.gguf"] });
  add("broken", "{nope", { include: ["z.gguf"] });
  add("current", JSON.stringify({ revision: SHA, scope: { include: ["a.gguf"] } }), { include: ["a.gguf"] });
  add("whole", JSON.stringify({ revision: SHA, scope: { include: null } }), {});
  const hub = ggufHub({ "a.gguf": gguf(cleanTemplate), "z.gguf": gguf(EVIL) });
  const out = await withFetch(hub.fetch, () => gradeUnscannedPicks(env, 10));
  assert.deepEqual(out.map(o => [o.id, o.grade]).sort(), [["broken", "F"], ["old", "F"], ["other", "F"]]);
  assert.deepEqual(await withFetch(hub.fetch, () => gradeUnscannedPicks(env, 10)), [], "nothing is graded twice");
});

test("a preflight for other files is never stored on the pick, nor is a grade for a pick that changed mid-scan", async () => {
  const env = { DB: sqliteD1() };
  env.DB.raw.prepare(`INSERT INTO picks (id,kind,repo,sha,score,status,first_seen,last_seen,extra) VALUES ('p','model','bartowski/M-GGUF',?,1,'approved','t','t','{"include":["z.gguf"]}')`).run(SHA);
  const files = { "a.gguf": gguf(cleanTemplate), "z.gguf": gguf(cleanTemplate) };
  const hub = ggufHub(files);
  assert.equal((await withFetch(hub.fetch, () => scanSecurityPick(env, { id: "p", include: ["a.gguf"] }))).overall, "B");
  assert.equal(gradeOf(env, "p").sec_grade, null);
  await assert.rejects(scanSecurityPick(env, { id: "p", include: "a.gguf" }));
  const moving = async (...a) => { env.DB.raw.prepare("UPDATE picks SET sha=? WHERE id='p'").run("d".repeat(40)); return hub.fetch(...a); };
  await withFetch(moving, () => scanSecurityPick(env, { id: "p" }));
  assert.equal(gradeOf(env, "p").sec_grade, null);
  env.DB.raw.prepare("UPDATE picks SET sha=? WHERE id='p'").run(SHA);
  await withFetch(hub.fetch, () => scanSecurityPick(env, { id: "p" }));
  const row = env.DB.raw.prepare("SELECT * FROM picks WHERE id='p'").get();
  assert.equal(row.sec_grade, "B");
  assert.equal(secDownloadOk(row), true);
});
