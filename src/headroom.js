// Agent Headroom on the A1 Bench: how big a model box do these agents need?
//   POST /api/headroom/plans   one estimate (agent.py headroom plan). Never "measured".
//   POST /api/headroom/runs    one measured run (agent.py headroom run). "estimate" is refused.
//   GET  /api/headroom?machine= the latest plan per (test, arrangement) and the latest run per test.
// Behind the same SCOUT_TOKEN or session guard as /api/bench/* (api() in index.js checks it before this runs).
// Same D1 contract as bench_runs: created on first use, append-only, JSON text columns parsed on the way out.

const MACHINE = /^[\w.\-]+$/;
const PLAN_TESTS = ["ladder", "inference"];
const RUN_TESTS = ["ladder", "inference", "host_pressure", "residency", "warm_contexts"];
const ARRANGEMENTS = ["split", "co-located"];
const RUN_STATUSES = ["ok", "failed", "refused", "server_failed", "replay_failed"];
const SHA = /^[0-9a-f]{40}$/;
const PLAN_BODY_MAX = 64 * 1024, RUN_BODY_MAX = 256 * 1024, JSON_FIELD_MAX = 32 * 1024;
const WARNINGS_MAX = 50, WARNING_CHARS = 200;

let ready = null;         // per isolate: create the tables once, not on every request
export async function headroomTables(env) {
  if (ready === env.DB) return;
  await env.DB.batch([
    env.DB.prepare(`CREATE TABLE IF NOT EXISTS headroom_plans (id INTEGER PRIMARY KEY AUTOINCREMENT, machine TEXT NOT NULL, ram_gb REAL,
      arrangement TEXT NOT NULL, test TEXT NOT NULL, model_id TEXT, quant TEXT, context_tokens INTEGER, total_bytes INTEGER,
      status TEXT NOT NULL, warnings TEXT, headroom_sha TEXT NOT NULL, created_at TEXT NOT NULL)`),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS headroom_plans_key ON headroom_plans(machine, test, arrangement, id)"),
    env.DB.prepare(`CREATE TABLE IF NOT EXISTS headroom_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT UNIQUE, machine TEXT NOT NULL,
      test TEXT NOT NULL, status TEXT NOT NULL, result_id TEXT, selection TEXT, metrics TEXT, memory TEXT, warnings TEXT,
      server_version TEXT, replay TEXT, output_policy TEXT, headroom_sha TEXT NOT NULL, created_at TEXT NOT NULL)`),
    env.DB.prepare("CREATE INDEX IF NOT EXISTS headroom_runs_key ON headroom_runs(machine, test, id)"),
  ]);
  ready = env.DB;
}

const enc = new TextEncoder();
const str = (v, n) => (typeof v === "string" ? v.slice(0, n) : null);
const machineOk = m => typeof m === "string" && m.length <= 40 && MACHINE.test(m);
const nonneg = v => (Number.isInteger(v) && v >= 0 ? v : null);
const ramGb = v => (typeof v === "number" && Number.isFinite(v) && v >= 1 && v <= 1024 ? v : null);

// Object or array only; anything else (including a JSON array at the top level) is refused.
function parseObject(raw) {
  let b; try { b = JSON.parse(raw); } catch { return null; }
  return b && typeof b === "object" && !Array.isArray(b) ? b : null;
}
const parseJson = t => { if (t == null) return null; try { return JSON.parse(t); } catch { return null; } };

// Drop non-finite numbers wherever they sit: object keys and array items that hold NaN or Infinity go away.
// (JSON.parse turns 1e400 into Infinity, so this can see one even though JSON has no NaN.)
function finiteOnly(v) {
  if (typeof v === "number") return Number.isFinite(v) ? v : undefined;
  if (Array.isArray(v)) return v.map(finiteOnly).filter(x => x !== undefined);
  if (v && typeof v === "object") {
    const o = {};
    for (const [k, x] of Object.entries(v)) { const y = finiteOnly(x); if (y !== undefined) o[k] = y; }
    return o;
  }
  return v;
}
// A JSON text column: cleaned, then stored only if it fits in 32 KB. A cut-off JSON document cannot be parsed back,
// so an oversize value is stored as null rather than truncated.
function jsonField(v) {
  const clean = finiteOnly(v);
  if (clean === undefined) return null;
  const s = JSON.stringify(clean);
  return enc.encode(s).length <= JSON_FIELD_MAX ? s : null;
}

async function postPlan(req, env, { json, now }) {
  const raw = await req.text();
  if (enc.encode(raw).length > PLAN_BODY_MAX) return json({ error: "plan too large" }, 413);
  const b = parseObject(raw);
  if (!b) return json({ error: "JSON object required" }, 400);
  if (!machineOk(b.machine)) return json({ error: "machine required: letters, digits, . _ - (40 characters max)" }, 400);
  if (b.status !== "estimate") return json({ error: 'status must be "estimate"; measured results are posted to /api/headroom/runs' }, 400);
  if (!PLAN_TESTS.includes(b.test)) return json({ error: `test must be one of ${PLAN_TESTS.join(", ")}` }, 400);
  if (!ARRANGEMENTS.includes(b.arrangement)) return json({ error: `arrangement must be one of ${ARRANGEMENTS.join(", ")}` }, 400);
  if (typeof b.headroom_sha !== "string" || !SHA.test(b.headroom_sha)) return json({ error: "headroom_sha must be 40 lowercase hex characters" }, 400);
  if (b.ram_gb === undefined) return json({ error: "ram_gb required" }, 400);
  const warnings = (Array.isArray(b.warnings) ? b.warnings : [])
    .filter(w => typeof w === "string").slice(0, WARNINGS_MAX).map(w => w.slice(0, WARNING_CHARS));
  const row = await env.DB.prepare(`INSERT INTO headroom_plans (machine, ram_gb, arrangement, test, model_id, quant, context_tokens,
    total_bytes, status, warnings, headroom_sha, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id`)
    .bind(b.machine, ramGb(b.ram_gb), b.arrangement, b.test, str(b.model_id, 80), str(b.quant, 80), nonneg(b.context_tokens),
      nonneg(b.total_bytes), "estimate", JSON.stringify(warnings), b.headroom_sha, now()).first();
  return json({ ok: true, id: row.id });
}

async function postRun(req, env, { json, now }) {
  const raw = await req.text();
  if (enc.encode(raw).length > RUN_BODY_MAX) return json({ error: "run too large" }, 413);
  const b = parseObject(raw);
  if (!b) return json({ error: "JSON object required" }, 400);
  if (!machineOk(b.machine)) return json({ error: "machine required: letters, digits, . _ - (40 characters max)" }, 400);
  if (!RUN_TESTS.includes(b.test)) return json({ error: `test must be one of ${RUN_TESTS.join(", ")}` }, 400);
  if (!RUN_STATUSES.includes(b.status)) return json({ error: `status must be one of ${RUN_STATUSES.join(", ")}; "estimate" is not a run` }, 400);
  if (typeof b.headroom_sha !== "string" || !SHA.test(b.headroom_sha)) return json({ error: "headroom_sha must be 40 lowercase hex characters" }, 400);
  // uid is the client's idempotency key: a value that would be cut to 64 characters is refused, not truncated.
  let uid = null;
  if (b.uid !== undefined && b.uid !== null) {
    if (typeof b.uid !== "string" || b.uid.length < 1 || b.uid.length > 64) return json({ error: "uid must be a string of 1 to 64 characters" }, 400);
    uid = b.uid;
    const dup = await env.DB.prepare("SELECT id FROM headroom_runs WHERE uid=?").bind(uid).first();
    if (dup) return json({ ok: true, id: dup.id, duplicate: true });
  }
  const row = await env.DB.prepare(`INSERT INTO headroom_runs (uid, machine, test, status, result_id, selection, metrics, memory, warnings,
    server_version, replay, output_policy, headroom_sha, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id`)
    .bind(uid, b.machine, b.test, b.status, str(b.result_id, 120), jsonField(b.selection), jsonField(b.metrics), jsonField(b.memory),
      jsonField(b.warnings), str(b.server_version, 120), jsonField(b.replay), str(b.output_policy, 120), b.headroom_sha, now()).first();
  return json({ ok: true, id: row.id });
}

// The latest plan per (test, arrangement) and the latest run per test, for one machine.
async function getHeadroom(env, url, { json }) {
  const machine = url.searchParams.get("machine");
  if (!machineOk(machine)) return json({ error: "machine query parameter required" }, 400);
  const plans = (await env.DB.prepare(`SELECT * FROM headroom_plans WHERE machine=? AND id IN (SELECT MAX(id) FROM headroom_plans
    WHERE machine=? GROUP BY test, arrangement) ORDER BY test, arrangement`).bind(machine, machine).all()).results
    .map(r => ({ ...r, warnings: parseJson(r.warnings) ?? [] }));
  const runs = (await env.DB.prepare(`SELECT * FROM headroom_runs WHERE machine=? AND id IN (SELECT MAX(id) FROM headroom_runs
    WHERE machine=? GROUP BY test) ORDER BY test`).bind(machine, machine).all()).results
    .map(r => ({ ...r, selection: parseJson(r.selection), metrics: parseJson(r.metrics), memory: parseJson(r.memory),
      warnings: parseJson(r.warnings), replay: parseJson(r.replay), measured: r.status === "ok" }));
  return json({ machine, plans, runs });
}

export async function headroomApi(req, env, url, p, helpers) {
  await headroomTables(env);
  if (p === "/api/headroom/plans" && req.method === "POST") return postPlan(req, env, helpers);
  if (p === "/api/headroom/runs" && req.method === "POST") return postRun(req, env, helpers);
  if (p === "/api/headroom" && req.method === "GET") return getHeadroom(env, url, helpers);
  return helpers.json({ error: "not found" }, 404);
}

