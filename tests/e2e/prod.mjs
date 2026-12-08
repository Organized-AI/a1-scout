// End-to-end checks against a running a1-scout Worker (production, or `wrangler dev` for a local stage).
//
//   node tests/e2e/prod.mjs [--url https://a1-scout.jordan-691.workers.dev] [--write] [--snapshot out.json] [--compare before.json]
//
// Token: SCOUT_TOKEN from the environment, else the SCOUT_TOKEN line of ~/.nvme-stash/scout.env (the agent's own file).
// It is read at run time and never printed, and it is sent only to --url (use http:// only for a local wrangler dev). A bench:consider token is optional (A1_CONSIDER_TOKEN); without one the
// consider check only proves the route refuses unauthenticated requests.
// Read-only by default. --write posts ONE Speed Lab row for machine "e2e-fixture" (uid e2e-fixture-<time>) and reads it
// back; that row is left in place on purpose, labelled as a fixture. Nothing is ever deleted.
// --browser <path to playwright module> also opens the dashboard signed in, in WebKit, with a RAM Scout link.
// Exit code 1 when any check fails, or when --compare finds a route that answered before and regressed now.
import { readFileSync, writeFileSync, existsSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import vm from "node:vm";

const args = process.argv.slice(2);
const opt = (name, dflt = null) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : dflt; };
const BASE = (opt("--url") || process.env.A1_SCOUT_URL || "https://a1-scout.jordan-691.workers.dev").replace(/\/$/, "");
const WRITE = args.includes("--write");
const SNAP = opt("--snapshot"), COMPARE = opt("--compare"), BROWSER = opt("--browser");

function token() {
  if (process.env.SCOUT_TOKEN) return process.env.SCOUT_TOKEN.trim();
  const f = join(homedir(), ".nvme-stash", "scout.env");
  if (!existsSync(f)) return null;
  const line = readFileSync(f, "utf8").split("\n").find(l => l.startsWith("SCOUT_TOKEN="));
  return line ? line.slice("SCOUT_TOKEN=".length).trim().replace(/^["']|["']$/g, "") : null;
}
const TOKEN = token();
const CONSIDER = process.env.A1_CONSIDER_TOKEN || null;

const results = [], snapshot = {};
const shape = v => Array.isArray(v) ? { array: v.length } : v && typeof v === "object" ? { keys: Object.keys(v).sort() } : { value: typeof v };
async function call(path, { method = "GET", auth = false, body, headers = {}, redirect = "manual", bearer } = {}) {
  const h = { ...headers };
  if (auth) h.authorization = `Bearer ${bearer || TOKEN}`;
  if (body !== undefined && typeof body !== "string") { h["content-type"] = "application/json"; body = JSON.stringify(body); }
  const r = await fetch(BASE + path, { method, headers: h, body, redirect });
  const text = await r.text();
  let json = null; try { json = JSON.parse(text); } catch {}
  return { status: r.status, text, json, headers: r.headers };
}
async function check(name, fn) {
  try {
    const out = await fn();
    results.push({ name, ok: true, ...(out?.note ? { note: out.note } : {}) });
    if (out?.snap) snapshot[name] = out.snap;
  } catch (e) {
    results.push({ name, ok: false, error: String(e.message || e).slice(0, 300) });
  }
}
const expect = (cond, msg) => { if (!cond) throw new Error(msg); };
const snapOf = r => ({ status: r.status, ...shape(r.json ?? r.text) });

// ---- public, no token ----
await check("health", async () => { const r = await call("/api/health"); expect(r.status === 200 && r.json?.ok === true, `got ${r.status} ${r.text.slice(0, 80)}`); return { snap: snapOf(r) }; });
await check("robots.txt", async () => { const r = await call("/robots.txt"); expect(r.status === 200 && /Disallow: \//.test(r.text), `got ${r.status}`); return { snap: { status: r.status } }; });
await check("docs page", async () => { const r = await call("/docs"); expect(r.status === 200 && /<html/i.test(r.text), `got ${r.status}`); return { snap: { status: r.status, bytes: r.text.length } }; });
await check("login page", async () => { const r = await call("/login"); expect(r.status === 200 && /name="token"/.test(r.text), `got ${r.status}`); return { snap: { status: r.status } }; });
await check("waitlist config", async () => { const r = await call("/api/waitlist/config"); expect(r.status === 200, `got ${r.status}`); return { snap: snapOf(r) }; });
await check("consider: GET is 405", async () => { const r = await call("/api/bench/consider"); expect(r.status === 405, `got ${r.status}`); return { snap: snapOf(r) }; });
await check("consider: no token is 401", async () => { const r = await call("/api/bench/consider", { method: "POST", body: { machine: { chip: "M4", memory_gb: 32 } } }); expect(r.status === 401, `got ${r.status}`); return { snap: { status: r.status } }; });
await check("private: /api/state without token is 401", async () => { const r = await call("/api/state"); expect(r.status === 401, `got ${r.status}`); return { snap: { status: r.status } }; });
await check("private: page without sign-in goes to /login", async () => {
  const r = await call("/", { headers: { accept: "text/html" } });
  expect(r.status === 302 && /\/login$/.test(r.headers.get("location") || ""), `got ${r.status} ${r.headers.get("location")}`);
  return { snap: { status: r.status } };
});

// ---- signed in (Bearer SCOUT_TOKEN), read-only ----
const READS = ["/api/state", "/api/picks", "/api/picks/counts", "/api/catalog", "/api/activity", "/api/notes", "/api/updates",
  "/api/versions-delete", "/api/bench/leaderboard", "/api/bench/speed?limit=5", "/api/sessions"];
if (!TOKEN) results.push({ name: "token", ok: false, error: "no SCOUT_TOKEN in env or ~/.nvme-stash/scout.env" });
else {
  for (const p of READS) await check(`read ${p}`, async () => { const r = await call(p, { auth: true }); expect(r.status === 200, `got ${r.status} ${r.text.slice(0, 120)}`); return { snap: snapOf(r) }; });

  // what this release changes: picks sort, live Hub search
  await check("picks ?sort=type", async () => {
    const r = await call("/api/picks?sort=type&status=new", { auth: true }); expect(r.status === 200, `got ${r.status}`);
    const rows = Array.isArray(r.json) ? r.json : r.json?.picks || r.json?.rows || [];
    const KIND = ["model", "dataset", "space", "code", "collection", "paper"];
    const rank = k => (KIND.indexOf(k) + 7) % 7;
    expect(rows.every((x, i) => !i || rank(rows[i - 1].kind) <= rank(x.kind)), "picks not grouped by type");
    return { snap: snapOf(r), note: `${rows.length} rows` };
  });
  await check("picks ?sort=bogus is 400", async () => { const r = await call("/api/picks?sort=bogus", { auth: true }); expect(r.status === 400, `got ${r.status}`); return { snap: { status: r.status } }; });
  await check("hub search", async () => {
    const r = await call("/api/hub/search?q=qwen3&kind=model", { auth: true });
    expect(r.status === 200, `got ${r.status} ${r.text.slice(0, 120)}`); return { snap: snapOf(r) };
  });

  // dashboard: sign in with the token at /login, then load the page and its scripts with the session cookie
  let cookie = null;
  await check("sign in at /login", async () => {
    const r = await call("/login", { method: "POST", body: new URLSearchParams({ token: TOKEN, next: "" }).toString(), headers: { "content-type": "application/x-www-form-urlencoded" } });
    expect(r.status === 303, `got ${r.status}`);
    cookie = (r.headers.get("set-cookie") || "").split(";")[0];
    expect(cookie.includes("="), "no session cookie");
    return { snap: { status: r.status } };
  });
  const served = {};
  await check("dashboard loads signed in", async () => {
    const r = await call("/", { headers: { cookie, accept: "text/html" } });
    expect(r.status === 200 && /START_VIEW/.test(r.text) && /ram-scout-macs\.js/.test(r.text), `got ${r.status}`);
    served["index.html"] = r.text;
    for (const f of ["consider-core.js", "ram-scout-macs.js", "map.js", "bench.js", "lab.js"]) {
      const s = await call("/" + f, { headers: { cookie } }); expect(s.status === 200, `${f}: ${s.status}`); served[f] = s.text;
    }
    return { snap: { status: r.status } };
  });

  // RAM Scout's "Test in A1 Scout" link (#ram-scout-macs=<base64url ram-scout-a1-macs/v1>) still lands on Bench with the Macs
  const payload = { schema: "ram-scout-a1-macs/v1", generated_at: "2026-12-08T00:00:00Z",
    macs: [{ id: "e2e-m4-pro-48gb", chip: "M4 Pro", gb: 48, bandwidth_gbs: null, bandwidth_source: null, variants: [], lowest_observed: null }] };
  const hash = "#ram-scout-macs=" + Buffer.from(JSON.stringify(payload)).toString("base64url");
  await check("RAM Scout link: sign-in keeps it and opens Bench", async () => {
    const r = await call("/login", { method: "POST", body: new URLSearchParams({ token: TOKEN, next: hash }).toString(), headers: { "content-type": "application/x-www-form-urlencoded" } });
    expect(r.status === 303 && (r.headers.get("location") || "") === "/?view=bench" + hash, `got ${r.status} ${(r.headers.get("location") || "").slice(0, 40)}`);
    const m = served["index.html"]?.match(/const START_VIEW = [\s\S]*?\}\)\(\);/);
    expect(m, "START_VIEW not found in served page");
    const ctx = { location: { search: "?view=bench" }, URLSearchParams, window: {} };
    expect(vm.runInNewContext(m[0] + "; START_VIEW", ctx) === "bench", "?view=bench does not open Bench");
    return { snap: { status: r.status } };
  });
  await check("RAM Scout link: served scripts read the payload", async () => {
    const ls = new Map();
    const ctx = { window: {}, console, atob, TextDecoder, Uint8Array,
      document: { head: { appendChild() {} }, createElement: () => ({}), querySelector: () => null, querySelectorAll: () => [] },
      matchMedia: () => ({ matches: true }), location: { hash, pathname: "/", search: "?view=bench" },
      history: { replaceState: () => { ctx.location.hash = ""; } },
      localStorage: { getItem: k => ls.get(k) ?? null, setItem: (k, v) => ls.set(k, String(v)), removeItem: k => ls.delete(k) } };
    ctx.window.window = ctx.window; ctx.window.addEventListener = () => {};
    Object.assign(ctx, ctx.window); vm.createContext(ctx);
    for (const f of ["consider-core.js", "ram-scout-macs.js", "map.js", "bench.js", "lab.js"]) vm.runInContext(served[f], ctx);
    const ids = JSON.parse(JSON.stringify(ctx.window.RamScoutMacs.list().map(m => m.id)));
    expect(ids.includes("e2e-m4-pro-48gb"), `macs read: ${ids.join(",")}`);
    return { snap: { macs: ids.length } };
  });

  if (BROWSER) await check("browser: dashboard + RAM Scout link in WebKit", async () => {
    const mod = await import(BROWSER); const webkit = mod.webkit || mod.default?.webkit;
    const b = await webkit.launch();
    try {
      const page = await b.newPage();
      await page.goto(BASE + "/login");
      await page.fill('input[name="token"]', TOKEN);
      await Promise.all([page.waitForNavigation(), page.press('input[name="token"]', "Enter")]);
      await page.goto(BASE + "/?view=bench" + hash);
      await page.waitForTimeout(2500);
      const s = await page.evaluate(() => ({ view: typeof view === "string" ? view : null,
        macs: (window.RamScoutMacs?.list() || []).map(m => m.id), title: document.title }));
      expect(s.view === "bench" || s.view === "lab", `view is ${s.view}`);
      expect(s.macs.includes("e2e-m4-pro-48gb"), `macs ${s.macs.join(",")}`);
      return { note: `view=${s.view}` };
    } finally { await b.close(); }
  });

  if (WRITE) await check("Speed Lab: upload one fixture row and read it back", async () => {
    const uid = "e2e-fixture-" + new Date().toISOString().replace(/[^0-9]/g, "").slice(0, 14);
    const row = { uid, suite: "speed", machine: "e2e-fixture", model: "e2e-fixture-model", bank: "e2e-fixture", task_id: "e2e-fixture-check",
      target: "endpoint", phase: "decode", workload: "chat", fit: null, reason: "e2e fixture row from tests/e2e/prod.mjs; not a measurement",
      write_tok_s: 1, prompt_tokens: 1, reply_tokens: 1, started: new Date().toISOString(), runtime: "e2e-fixture" };
    const w = await call("/api/bench/speed", { method: "POST", auth: true, body: row });
    expect(w.status === 200 && w.json?.ok, `post ${w.status} ${w.text.slice(0, 120)}`);
    const r = await call("/api/bench/speed?machine=e2e-fixture&limit=20", { auth: true });
    expect(r.status === 200 && r.json.rows.some(x => x.uid === uid), `readback ${r.status}`);
    return { note: `uid ${uid}, id ${w.json.id}` };
  });

  if (CONSIDER) await check("consider: fixture Mac returns a verdict", async () => {
    const r = await call("/api/bench/consider", { method: "POST", auth: true, bearer: CONSIDER, body: { machine: { chip: "M4", variant: "Pro", memory_gb: 48 } } });
    expect(r.status === 200 && r.json && (r.json.summary || r.json.headline || r.json.verdict), `got ${r.status} ${r.text.slice(0, 160)}`);
    return { note: String(r.json.summary?.head || r.json.headline || "").slice(0, 100) };
  });
}

// ---- compare with an earlier snapshot ----
if (COMPARE) {
  const before = JSON.parse(readFileSync(COMPARE, "utf8"));
  for (const [name, b] of Object.entries(before)) {
    const now = snapshot[name];
    if (!now) { if (b.status && b.status < 400) results.push({ name: `compare ${name}`, ok: false, error: "answered before, missing now" }); continue; }
    const lost = (b.keys || []).filter(k => !(now.keys || []).includes(k));
    const ok = !(b.status < 400 && now.status >= 400) && !lost.length;
    results.push({ name: `compare ${name}`, ok, ...(ok ? {} : { error: `before ${b.status} now ${now.status}${lost.length ? `; keys gone: ${lost.join(",")}` : ""}` }) });
  }
}
if (SNAP) writeFileSync(SNAP, JSON.stringify(snapshot, null, 2));
for (const r of results) console.log(`${r.ok ? "PASS" : "FAIL"}  ${r.name}${r.note ? `  (${r.note})` : ""}${r.error ? `  -- ${r.error}` : ""}`);
const failed = results.filter(r => !r.ok).length;
console.log(`\n${results.length - failed} passed, ${failed} failed against ${BASE}`);
process.exit(failed ? 1 : 0);
