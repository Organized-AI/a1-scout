CREATE TABLE IF NOT EXISTS picks (
  id TEXT PRIMARY KEY,              -- "<kind>:<repo>"
  kind TEXT NOT NULL,               -- model | dataset | space | paper | collection
  title TEXT,                       -- papers, collections, spaces: human title
  summary TEXT,                     -- one-paragraph description when the Hub gives one
  extra TEXT,                       -- JSON: sdk, collection items, github repo, etc.
  repo TEXT NOT NULL,
  sha TEXT,
  size_bytes INTEGER,
  score REAL NOT NULL,
  theme TEXT,
  reasons TEXT,                     -- JSON array of short strings
  matched_repos TEXT,               -- JSON array of Organized-AI repo names
  license TEXT,
  gated TEXT,
  flags TEXT,                       -- JSON array: gated, non-commercial, large, no-license
  status TEXT NOT NULL DEFAULT 'new', -- new | approved | skipped | stashed
  auto INTEGER NOT NULL DEFAULT 0,  -- 1 if auto-approved
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  stashed_at TEXT,
  stashed_sha TEXT,
  stash_path TEXT
);
CREATE INDEX IF NOT EXISTS picks_status ON picks(status, score DESC);

CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL, updated TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started TEXT NOT NULL,
  trigger TEXT NOT NULL,
  candidates INTEGER,
  new_picks INTEGER,
  auto_approved INTEGER,
  note TEXT
);

-- "I tried this" survey answers from the drive map (also created on first use by the Worker).
CREATE TABLE IF NOT EXISTS notes (
  path TEXT PRIMARY KEY,      -- stash-relative path of the item
  name TEXT, role TEXT, kind TEXT,
  answers TEXT NOT NULL,      -- JSON {question id: answer}
  created TEXT NOT NULL, updated TEXT NOT NULL
);

-- A1 Bench (also created on first use by the Worker). One row per model x suite x machine run from `agent.py bench`.
CREATE TABLE IF NOT EXISTS bench_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT UNIQUE,   -- uid: set by the agent, makes re-sent runs no-ops
  suite TEXT NOT NULL, machine TEXT NOT NULL, model TEXT NOT NULL, model_path TEXT, runtime TEXT,
  bank TEXT,                  -- content hash of the task bank, so runs compare like for like
  ttft_ms REAL, tok_s REAL, peak_rss INTEGER, load_s REAL,
  passed INTEGER NOT NULL, total INTEGER NOT NULL, score REAL NOT NULL,
  error TEXT,
  results TEXT,               -- JSON [{id, pass, score, why, ttft_ms, tok_s, output, prompt}], feeds the battles
  started TEXT, created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS bench_runs_key ON bench_runs(suite, machine, model, id);
-- Pending blind battles (an hour each); a vote claims its row with DELETE … RETURNING, so one vote per battle.
CREATE TABLE IF NOT EXISTS bench_battles (id TEXT PRIMARY KEY, suite TEXT NOT NULL, task_id TEXT, a TEXT NOT NULL, b TEXT NOT NULL, expires INTEGER NOT NULL);
-- Battle votes; Elo ratings live in Workers KV (elo:<suite>), rebuilt from this log on every vote.
CREATE TABLE IF NOT EXISTS bench_votes (
  id INTEGER PRIMARY KEY AUTOINCREMENT, suite TEXT NOT NULL, task_id TEXT,
  model_a TEXT NOT NULL, model_b TEXT NOT NULL, vote TEXT NOT NULL, created TEXT NOT NULL
);

-- Public docs waitlist (scout.organizedai.vip/docs). Survey answers are JSON.
CREATE TABLE IF NOT EXISTS waitlist (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE, token TEXT NOT NULL,
  source TEXT, referrer TEXT, ip_hash TEXT, country TEXT, survey TEXT, survey_at TEXT, created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS waitlist_ip ON waitlist(ip_hash, created);

-- Company enrichment for waitlist sign-ups (Context.dev brand + homepage, Apify crawl).
CREATE TABLE IF NOT EXISTS companies (
  domain TEXT PRIMARY KEY, status TEXT NOT NULL, brand TEXT, homepage TEXT, pages TEXT,
  apify_run TEXT, apify_status TEXT, errors TEXT, requested TEXT NOT NULL, updated TEXT NOT NULL);
-- waitlist also gets company_domain and domain_source (added at runtime with ALTER TABLE).

-- Coding-session alerts (also created on first use by the Worker): Monday cron compares the last complete week with the
-- 4 before it. One row per (week, metric); detail is a JSON list of names for new_tools / new_llms.
CREATE TABLE IF NOT EXISTS session_alerts (week TEXT NOT NULL, metric TEXT NOT NULL, value REAL, baseline REAL, change REAL,
  baseline_weeks INTEGER NOT NULL, flag INTEGER NOT NULL, tone TEXT NOT NULL, detail TEXT, created TEXT NOT NULL, PRIMARY KEY (week, metric));

-- Considering a Mac (POST /api/bench/consider, src/consider.js). Both are append-only: rows are never updated or deleted.
-- bench_considers: one row per answer (the request spec, the result, the bank hash it was computed from).
CREATE TABLE IF NOT EXISTS bench_considers (id INTEGER PRIMARY KEY AUTOINCREMENT, machine_id TEXT NOT NULL,
  bank_hash TEXT NOT NULL, request TEXT NOT NULL, result TEXT NOT NULL, created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS bench_considers_machine ON bench_considers(machine_id, id);
-- bench_consider_checks: when a real bench run arrives for a considered Mac, how far the estimate was from it.
CREATE TABLE IF NOT EXISTS bench_consider_checks (id INTEGER PRIMARY KEY AUTOINCREMENT, consider_id INTEGER NOT NULL,
  machine_id TEXT NOT NULL, suite TEXT NOT NULL, model TEXT NOT NULL, est_tok_s REAL, measured_tok_s REAL, error_pct REAL, created TEXT NOT NULL);

-- Agent Headroom on the Bench (POST /api/headroom/*, src/headroom.js). Also created on first use by the Worker.
-- headroom_plans: one estimate per (machine, test, arrangement) planned by `agent.py headroom plan`. Never "measured".
CREATE TABLE IF NOT EXISTS headroom_plans (id INTEGER PRIMARY KEY AUTOINCREMENT, machine TEXT NOT NULL, ram_gb REAL,
  arrangement TEXT NOT NULL, test TEXT NOT NULL, model_id TEXT, quant TEXT, context_tokens INTEGER, total_bytes INTEGER,
  status TEXT NOT NULL, warnings TEXT, headroom_sha TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS headroom_plans_key ON headroom_plans(machine, test, arrangement, id);
-- headroom_runs: one measured run per test on a Mac. uid makes a re-post a no-op. JSON columns hold the agent's objects.
CREATE TABLE IF NOT EXISTS headroom_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT UNIQUE, machine TEXT NOT NULL,
  test TEXT NOT NULL, status TEXT NOT NULL, result_id TEXT, selection TEXT, metrics TEXT, memory TEXT, warnings TEXT,
  server_version TEXT, replay TEXT, output_policy TEXT, headroom_sha TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS headroom_runs_key ON headroom_runs(machine, test, id);
