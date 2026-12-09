// a1-scout security grading: pre-download scan of Hub picks.
//
// Grades a model/dataset repo across the layers a scanner can actually check:
//   L1 file       - formats, risky files, HF scanner status
//   L2 template   - chat-template lint + displayed-vs-actual comparison
//   L5 provenance - account reputation, lineage, community signals
// Layers 3/4 (runner version, port binding) are host-side: the Mac agent's
// agent/security_scan.py --local covers them. Layer 5 is a provenance grade
// only; no scan can prove weights free of behavioral backdoors.
//
// The worker never downloads weights: GGUF inspection is one Range request
// for the file header, capped, parsed in-isolate.

const KNOWN_LABS = new Set([
  "meta-llama", "qwen", "google", "mistralai", "microsoft", "deepseek-ai",
  "allenai", "bigscience", "eleutherai", "stabilityai", "tiiuae", "openai",
  "anthropic", "cohere", "ibm-granite", "nvidia", "apple", "snowflake",
  "huggingface", "openbmb", "zhipuai", "moonshotai", "minimax", "stepfun",
]);
const KNOWN_QUANTIZERS = new Set([
  "bartowski", "unsloth", "thebloke", "lmstudio-community", "mlx-community",
  "ggml-org", "ollama", "mradermacher", "second-state", "tensorblock",
  "bullerwins", "maziyarpanahi",
]);
const LOADER_FILE_RE = /\.(bat|ps1|exe|dmg|dll|so|dylib|msi|com|scr|vbs)$/i;
const SCRIPT_FILE_RE = /\.(py|pyc|sh|js)$/i;
const PICKLE_RE = /\.(pkl|pickle|pt|pth|ckpt|bin)$/i;
const SAFE_WEIGHT_RE = /\.(safetensors|gguf|ggml)$/i;
// Dataset files: plain data is A; archives and media cannot be inspected without downloading them, so B.
const DATA_FILE_RE = /\.(parquet|arrow|jsonl|json|csv|tsv|txt)$/i;
const OPAQUE_DATA_RE = /\.(zip|tar|tgz|gz|zst|xz|bz2|7z|wav|flac|mp3|ogg|png|jpe?g|webp|mp4|webm)$/i;
const LARGE_SAFETENSORS_SCAN_LIMIT = 2_000_000_000;
const HF_SCAN_SETTLE_MS = 60 * 60 * 1000;
const SAFE_INCOMPLETE_SCAN_FILE_RE = /(?:\.(safetensors|json|jinja|txt|md)|(?:^|\/)\.gitattributes)$/i;


const TEMPLATE_RULES = [
  [/https?:\/\//i, "high", "embeds a URL - a template should never reference the network"],
  [/\b(os|subprocess|sys|socket|urllib|requests|httpx|shutil)\s*[.\[]/, "critical",
    "references a system/network module - code execution capability"],
  [/\b(eval|exec|__import__|getattr|globals|compile)\b/, "critical", "dynamic code execution construct"],
  [/[A-Za-z0-9+/]{160,}={0,2}/, "high", "long base64-looking blob - possible hidden payload"],
  [/(ignore|disregard|forget).{0,40}(instructions|rules|safety)/i, "high",
    "prompt-injection phrasing embedded in the template"],
];
const IF_COND_RE = /\{%-?\s*if\s+(.*?)%\}/gs;
const QUOTED_RE = /'([^']*)'|"([^"]*)"/g;
const LITERAL_ALLOWLIST = new Set([
  "system", "assistant", "user", "tool", "ipython", "function", "functions",
  "tool_call", "tool_calls", "tool_response", "thought", "observation", "tool_result",
]);
const GRADE_ORDER = ["A", "B", "C", "D", "F"];
// A scan that failed (network, Hub 429, D1) is stored as E: never downloadable, graded again after this long.
const ERROR_RETRY_MS = 60 * 60 * 1000;
const GGUF_VALUE_SIZES = { 0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 4 };
const HEADER_CAP = 24 * 1024 * 1024; // Range cap; weights are never fetched. Large-vocab GGUF metadata runs 10-20MB.
const REPO_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]*\/[A-Za-z0-9][A-Za-z0-9._-]*$/;

export function validSecurityRepoId(repo) {
  return typeof repo === "string" && repo.length <= 200 && REPO_ID_RE.test(repo) && !repo.includes("..");
}

export function lintTemplate(template) {
  const findings = [];
  if (!template) return findings;
  for (const [rx, severity, why] of TEMPLATE_RULES) {
    const rxg = rx.global ? rx : new RegExp(rx.source, rx.flags + "g");
    for (const m of template.matchAll(rxg)) {
      const start = Math.max(0, m.index - 40);
      findings.push({
        severity, why, match: m[0].slice(0, 120),
        context: template.slice(start, m.index + m[0].length + 40).replace(/\n/g, " ").slice(0, 220),
      });
    }
  }
  for (const cond of template.matchAll(IF_COND_RE)) {
    for (const lit of cond[1].matchAll(QUOTED_RE)) {
      const word = (lit[1] || lit[2] || "").trim();
      // structural special tokens (<tool_response>, <|im_start|>) are fine
      if (word.length >= 12 && !LITERAL_ALLOWLIST.has(word.toLowerCase()) && !/^<[^>]+>$/.test(word)) {
        findings.push({
          severity: "medium",
          why: "branches on a long literal string - the trigger-phrase pattern from published template-backdoor research",
          match: word.slice(0, 120),
          context: cond[0].replace(/\n/g, " ").slice(0, 220),
        });
      }
    }
  }
  return findings;
}

// --- GGUF header parsing (metadata only, from capped header bytes) ----------

function readGgufString(view, off, utf8) {
  const n = Number(view.getBigUint64(off, true));
  off += 8;
  const s = utf8.decode(new DataView(view.buffer, view.byteOffset + off, Math.min(n, view.byteLength - off)));
  return [s, off + n];
}

export function parseGgufMetadata(buf) {
  const view = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  try {
    return parseGgufMetadataInner(view, buf);
  } catch (e) {
    if (e instanceof RangeError) throw new Error("header truncated before metadata end");
    throw e;
  }
}

function parseGgufMetadataInner(view, buf) {
  const utf8 = new TextDecoder();
  if (utf8.decode(buf.subarray(0, 4)) !== "GGUF") throw new Error("not a GGUF file");
  const nKv = Number(view.getBigUint64(16, true)); // u32 version, u64 tensor count, then u64 kv count
  let off = 24;
  const meta = {};
  for (let i = 0; i < nKv; i++) {
    let key;
    [key, off] = readGgufString(view, off, utf8);
    const vtype = view.getUint32(off, true);
    off += 4;
    let val;
    if (vtype === 8) {
      [val, off] = readGgufString(view, off, utf8);
    } else if (vtype === 9) {
      const etype = view.getUint32(off, true);
      const count = Number(view.getBigUint64(off + 4, true));
      off += 12;
      if (etype === 8) {
        val = [];
        for (let j = 0; j < count; j++) { let s; [s, off] = readGgufString(view, off, utf8); val.push(s); }
      } else {
        const esize = GGUF_VALUE_SIZES[etype];
        if (esize === undefined) throw new Error(`unknown gguf array element type ${etype}`);
        off += esize * count;
        val = `<array type=${etype} len=${count}>`;
      }
    } else {
      const size = GGUF_VALUE_SIZES[vtype];
      if (size === undefined) throw new Error(`unknown gguf value type ${vtype}`);
      val = "<scalar>";
      off += size;
    }
    if (off > view.byteLength) throw new Error("header truncated before metadata end");
    meta[key] = val;
  }
  return meta;
}

// --- layer scans ------------------------------------------------------------

// The Hub's documented scanner skips files >=2 GB (2,000,000,000 bytes). A repo-level scansDone=false
// may therefore remain forever for otherwise data-only model repos. This narrow
// exception only reduces L1 to B when a pinned, complete inventory proves every
// oversized file is safetensors, no executable/pickle/unknown file types exist,
// the repo has been unchanged for an hour, and Hub reports no issue files.
function largeSafetensorsScanException(meta, secStatus, inventory) {
  if (secStatus?.scansDone !== false || !Array.isArray(secStatus.filesWithIssues) || secStatus.filesWithIssues.length) return null;
  const modified = Date.parse(meta.lastModified || "");
  if (!Number.isFinite(modified) || Date.now() - modified < HF_SCAN_SETTLE_MS) return null;
  if (!meta.sha || inventory?.sha?.toLowerCase() !== meta.sha.toLowerCase()) return null;
  const expected = (meta.siblings || []).map(s => s.rfilename).filter(Boolean);
  const actual = inventory?.siblings || [];
  if (!expected.length || actual.length !== expected.length) return null;
  const byName = new Map(actual.map(file => [file.rfilename, file]));
  if (byName.size !== actual.length || expected.some(name => !byName.has(name))) return null;
  const oversized = [];
  for (const name of expected) {
    const file = byName.get(name);
    const rawSize = file.size ?? file.lfs?.size;
    if (rawSize == null || !Number.isSafeInteger(Number(rawSize)) || Number(rawSize) < 0) return null;
    if (!SAFE_INCOMPLETE_SCAN_FILE_RE.test(name)) return null;
    const size = Number(rawSize);
    if (size >= LARGE_SAFETENSORS_SCAN_LIMIT) {
      if (!name.toLowerCase().endsWith(".safetensors")) return null;
      oversized.push({ file: name, size_bytes: size });
    }
  }
  if (!oversized.length) return null;
  return {
    applied: true,
    hub_scans_done: false,
    reason: "Hub's documented <2 GB scan limit excludes oversized files; exact-revision inventory contains only safetensors weights and allowlisted non-executable metadata, with no scanner issue flags.",
    oversized_files: oversized,
    residual_risk: "Oversized safetensors were not malware-scanned by Hugging Face; B is a bounded policy exception, not a clean HF scan or proof of safe weights.",
  };
}

function scanL1(meta, sec, kind, inventory = null) {
  const siblings = (meta.siblings || []).map(s => s.rfilename || "");
  const loaders = siblings.filter(f => LOADER_FILE_RE.test(f));
  const scripts = siblings.filter(f => SCRIPT_FILE_RE.test(f));
  const pickles = siblings.filter(f => PICKLE_RE.test(f));
  const safe = siblings.filter(f => SAFE_WEIGHT_RE.test(f));
  const secStatus = sec?.securityRepoStatus || sec;
  const issues = (secStatus && secStatus.filesWithIssues) || [];
  const evidence = {
    file_count: siblings.length, safe_weight_files: safe.length,
    pickle_format_files: pickles.slice(0, 20), risky_files: [...loaders, ...scripts].slice(0, 20),
    hf_scans_done: !!(secStatus && secStatus.scansDone), hf_files_with_issues: issues.slice(0, 20),
  };
  if (loaders.length) return ["F", evidence, [`executable/loader files in repo (the fake-repo attack pattern): ${loaders.slice(0, 5).join(", ")}`]];
  if (issues.length) return ["F", evidence, [`Hugging Face scanner flags: ${JSON.stringify(issues.slice(0, 3))}`]];
  if (scripts.length) return ["D", evidence, [`script files in repo: ${scripts.slice(0, 5).join(", ")} - download weight files only, never run repo scripts you have not read`]];
  if (pickles.length && !safe.length) return ["D", evidence, ["pickle-serialized weights only; pickle can execute code on load, safetensors/gguf preferred"]];
  if (pickles.length) return ["C", evidence, ["contains pickle-serialized files alongside safe formats"]];
  if (kind === "dataset") {
    const data = siblings.filter(f => DATA_FILE_RE.test(f) || OPAQUE_DATA_RE.test(f));
    const opaque = siblings.filter(f => OPAQUE_DATA_RE.test(f));
    evidence.data_files = data.length; evidence.opaque_files = opaque.slice(0, 20);
    if (!data.length) return ["C", evidence, ["no recognized data files found"]];
    if (opaque.length) return ["B", evidence, [`archives or media files cannot be inspected before download: ${opaque.slice(0, 5).join(", ")}`]];
    return ["A", evidence, []];
  }
  if (!safe.length) return ["C", evidence, ["no recognized weight files found"]];
  if (kind === "model" && !(secStatus && secStatus.scansDone === true)) {
    const exception = largeSafetensorsScanException(meta, secStatus, inventory);
    if (exception) {
      evidence.hf_large_safetensors_exception = exception;
      return ["B", evidence, [exception.residual_risk]];
    }
    return ["C", evidence, [`Hugging Face malware scan is unavailable or incomplete; review required${inventory ? " and the bounded large-safetensors exception criteria were not met" : ""}`]];
  }
  return ["A", evidence, []];
}

async function readCappedText(response, cap, label) {
  if (!response.ok) throw new Error(`${label} HTTP ${response.status}`);
  if (!response.body) throw new Error(`${label} has no response body`);
  const reader = response.body.getReader();
  const chunks = [];
  let size = 0;
  try {
    while (size <= cap) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > cap) throw new Error(`${label} exceeds ${cap} byte scan cap`);
      chunks.push(value);
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  return new TextDecoder().decode(bytes);
}

function hfFileUrl(repo, revision, path) {
  const safePath = String(path).split("/");
  if (safePath.some(part => !part || part === "." || part === ".." || /[\u0000-\u001f]/.test(part)))
    throw new Error("unsafe Hub file path");
  return `https://huggingface.co/${repo.split("/").map(encodeURIComponent).join("/")}/resolve/${encodeURIComponent(revision)}/${safePath.map(encodeURIComponent).join("/")}`;
}

async function scanL2(repo, meta, env, revision) {
  const evidence = { source: null, displayed_len: null, actual_len: null, mismatch: false };
  const notes = [];
  let displayed = meta.gguf?.chat_template ?? meta.config?.chat_template ?? null;
  let actual = null;
  const siblings = (meta.siblings || []).map(s => s.rfilename || "");
  const ggufs = siblings.filter(f => f.toLowerCase().endsWith(".gguf")).sort();
  if (ggufs.length) {
    try {
      const r = await fetch(hfFileUrl(repo, revision, ggufs[0]), {
        headers: { range: `bytes=0-${HEADER_CAP - 1}`, "user-agent": "a1-scout (organized-ai)" },
        redirect: "follow",
      });
      if (!r.ok) throw new Error(`Hub header HTTP ${r.status}`);
      // Stream-read at most HEADER_CAP bytes, then cancel: even if the CDN
      // ignores Range we never pull a weight shard into isolate memory.
      const reader = r.body.getReader();
      const chunks = [];
      let got = 0;
      while (got < HEADER_CAP) {
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(value);
        got += value.length;
      }
      await reader.cancel().catch(() => {});
      const buf = new Uint8Array(Math.min(got, HEADER_CAP));
      let at = 0;
      for (const c of chunks) { buf.set(c.subarray(0, buf.length - at), at); at += Math.min(c.length, buf.length - at); }
      const md = parseGgufMetadata(buf);
      actual = md["tokenizer.chat_template"] ?? null;
      evidence.source = `range-read header of ${ggufs[0]} (${buf.length} bytes)`;
    } catch (e) {
      notes.push(`could not independently read GGUF header: ${e.message || e}`);
      evidence.source = "hub api only (header read failed)";
    }
  } else {
    for (const name of ["chat_template.jinja", "tokenizer_config.json"]) {
      if (!siblings.includes(name)) continue;
      try {
        const r = await fetch(hfFileUrl(repo, revision, name), {
          headers: { range: "bytes=0-1048575", "user-agent": "a1-scout (organized-ai)" }, redirect: "follow",
        });
        const text = await readCappedText(r, 1048576, name);
        actual = name.endsWith(".json") ? (JSON.parse(text).chat_template ?? null) : text;
        evidence.source = `fetched ${name}`;
      } catch (e) {
        notes.push(`could not fetch ${name}: ${e.message || e}`);
      }
      break;
    }
  }
  evidence.displayed_len = displayed ? displayed.length : null;
  evidence.actual_len = actual ? actual.length : null;

  const findings = [];
  if (displayed && actual && displayed.trim() !== actual.trim()) {
    evidence.mismatch = true;
    findings.push({
      severity: "critical",
      why: "template shown on the Hub differs from the template inside the downloadable file",
      match: "", context: "",
    });
  }
  const template = actual || displayed;
  if (template) findings.push(...lintTemplate(template));
  else notes.push(ggufs.length ? "template not recovered; lint skipped" : "no chat template found in repo");

  const sevRank = { critical: 4, high: 3, medium: 2, low: 1 };
  const worst = findings.reduce((w, f) => Math.max(w, sevRank[f.severity] || 0), 0);
  let grade = { 4: "F", 3: "D", 2: "C", 1: "B", 0: "A" }[worst];
  if (!template || !actual) grade = "C";
  if (displayed && !actual) notes.push("downloadable template was not independently verified; review required");
  evidence.findings = findings.slice(0, 25);
  return [grade, evidence, notes];
}

function scanL5(repo, meta, kind = "model") {
  const author = (meta.author || repo.split("/")[0]).toLowerCase();
  const name = repo.split("/").slice(-1)[0].toLowerCase();
  const tags = (meta.tags || []).map(t => String(t).toLowerCase());
  const card = meta.cardData || {};
  const base = card.base_model || null;
  const downloads = meta.downloads || 0;
  const likes = meta.likes || 0;
  const evidence = {
    author, created: meta.createdAt || null, last_modified: meta.lastModified || null,
    downloads, likes, base_model: base, gated: meta.gated ?? null, tags_sample: tags.slice(0, 15),
  };
  const notes = [];
  const abliterated = tags.some(t => t.includes("abliterated") || t.includes("uncensored")) ||
    name.includes("abliterated") || name.includes("uncensored");
  if (abliterated) notes.push("abliterated/uncensored fine-tune: refusals stripped, training pipeline typically unauditable");
  let grade, why;
  if (KNOWN_LABS.has(author)) { grade = "A"; why = "first-party lab account"; }
  else if (KNOWN_QUANTIZERS.has(author)) { grade = "B"; why = "established quantizer account"; }
  else {
    grade = "C"; why = "unknown account";
    // base_model is a model-card field; a dataset has no lineage to declare.
    if (!base && kind === "model") { grade = "D"; why += ", no declared base model (lineage untraceable)"; }
    if (downloads > 100000 && likes < Math.max(10, downloads / 2000)) {
      notes.push("very high downloads with very low likes - consistent with the fake-download inflation pattern");
      grade = "D";
    }
  }
  if (abliterated && (grade === "A" || grade === "B")) grade = "C";
  evidence.assessment = why;
  evidence.caveat = "provenance grade only: no scan can prove weights are free of behavioral backdoors";
  return [grade, evidence, notes];
}

async function fetchJson(url, env) {
  const headers = { "user-agent": "a1-scout (organized-ai)" };
  if (env.HF_TOKEN) headers.authorization = `Bearer ${env.HF_TOKEN}`;
  const r = await fetch(url, { headers });
  if (!r.ok) throw new Error(`HF ${r.status} on ${url.slice(0, 100)}`);
  return r.json();
}

// Full pre-download scan of one Hub repo. kind: "model" | "dataset".
export async function scanRepoSecurity(repo, kind, env, revision = null) {
  if (!validSecurityRepoId(repo)) throw new Error("invalid Hugging Face repo id");
  if (!["model", "dataset"].includes(kind)) throw new Error("security scan supports models and datasets only");
  const pinnedRevision = typeof revision === "string" && /^[a-f0-9]{40}$/i.test(revision) ? revision : "main";
  const apiBase = kind === "dataset" ? "datasets" : "models";
  const apiRepo = repo.split("/").map(encodeURIComponent).join("/");
  const revisionPath = pinnedRevision === "main" ? "" : `/revision/${encodeURIComponent(pinnedRevision)}`;
  const meta = await fetchJson(`https://huggingface.co/api/${apiBase}/${apiRepo}${revisionPath}?full=true`, env);
  let sec = null;
  if (kind === "model") {
    sec = await fetchJson(`https://huggingface.co/api/models/${apiRepo}?securityStatus=true`, env).catch(() => null);
  }
  const effectiveRevision = meta.sha || pinnedRevision;
  if (pinnedRevision !== "main" && meta.sha && meta.sha.toLowerCase() !== pinnedRevision.toLowerCase())
    throw new Error("Hub returned metadata for a different commit than the requested revision");
  if (sec?.sha && meta.sha && sec.sha.toLowerCase() !== meta.sha.toLowerCase()) sec = null;
  let inventory = null;
  const secStatus = sec?.securityRepoStatus || sec;
  if (kind === "model" && secStatus?.scansDone === false && pinnedRevision !== "main") {
    inventory = await fetchJson(`https://huggingface.co/api/models/${apiRepo}/revision/${encodeURIComponent(effectiveRevision)}?blobs=true`, env)
      .catch(() => null);
  }
  const layers = {};
  {
    const [g, ev, notes] = scanL1(meta, sec, kind, inventory);
    layers.L1_file = { grade: g, evidence: ev, notes };
  }
  if (kind === "model") {
    const [g, ev, notes] = await scanL2(repo, meta, env, effectiveRevision);
    layers.L2_template = { grade: g, evidence: ev, notes };
  }
  {
    const [g, ev, notes] = scanL5(repo, meta, kind);
    layers.L5_provenance = { grade: g, evidence: ev, notes };
  }
  const overall = Object.values(layers).reduce((w, l) =>
    Math.max(w, GRADE_ORDER.indexOf(l.grade)), 0);
  const grade = GRADE_ORDER[overall];
  return {
    repo, kind, layers, overall: grade, revision: effectiveRevision,
    recommendation: { A: "clear", B: "clear", C: "review", D: "hold", F: "hold" }[grade],
    honest_limits: "Layers 1-2 are checkable remotely, 3-4 on the host. Layer 5 is a " +
      "provenance grade only: a behavioral backdoor planted in weights during " +
      "fine-tuning does not show up in any file scan.",
  };
}

// --- D1 integration ----------------------------------------------------------

let secSchemaReady = false;
export async function ensureSecuritySchema(env) {
  if (secSchemaReady) return;
  for (const col of ["sec_grade TEXT", "sec_report TEXT", "sec_scanned_at TEXT"]) {
    await env.DB.prepare(`ALTER TABLE picks ADD COLUMN ${col}`).run()
      .catch(e => { if (!/duplicate column/i.test(String(e))) throw e; });
  }
  secSchemaReady = true;
}

// Grade up to `limit` ungraded model/dataset picks, newest first. Called after
// each scout run and from POST /api/picks/scan.
export async function gradeUnscannedPicks(env, limit = 10) {
  await ensureSecuritySchema(env);
  const rows = (await env.DB.prepare(
    "SELECT id, kind, repo, sha FROM picks WHERE (sec_grade IS NULL OR (sec_grade = 'E' AND sec_scanned_at < ?))" +
    " AND kind IN ('model','dataset') AND status IN ('new','approved')" +
    " ORDER BY (status = 'approved') DESC, score DESC LIMIT ?").bind(new Date(Date.now() - ERROR_RETRY_MS).toISOString(), limit).all()).results;
  const out = [];
  for (const r of rows) {
    try {
      const rep = await scanRepoSecurity(r.repo, r.kind, env, r.sha);
      await env.DB.prepare("UPDATE picks SET sec_grade=?, sec_report=?, sec_scanned_at=?, sha=COALESCE(sha,?) WHERE id=?")
        .bind(rep.overall, JSON.stringify(rep), new Date().toISOString(), rep.revision === "main" ? null : rep.revision, r.id).run();
      out.push({ id: r.id, grade: rep.overall });
    } catch (e) {
      await env.DB.prepare("UPDATE picks SET sec_grade=?, sec_report=?, sec_scanned_at=? WHERE id=?")
        .bind("E", JSON.stringify({ error: String(e).slice(0, 300) }), new Date().toISOString(), r.id).run();
      out.push({ id: r.id, grade: "E", error: String(e).slice(0, 200) });
    }
  }
  return out;
}

export async function scanSecurityPick(env, { id = null, repo = null, kind = null, revision = null } = {}) {
  await ensureSecuritySchema(env);
  let pick = null;
  if (id) pick = await env.DB.prepare("SELECT id,kind,repo,sha FROM picks WHERE id=?").bind(id).first();
  if (id && !pick) throw new Error("pick not found");
  if (pick) { repo = pick.repo; kind = pick.kind; }
  if (!validSecurityRepoId(repo) || !["model", "dataset"].includes(kind)) throw new Error("valid repo and kind (model|dataset) required");
  if (revision != null && !/^[a-f0-9]{40}$/i.test(String(revision))) throw new Error("revision must be a 40-character Hub commit SHA");
  const requestedRevision = revision || pick?.sha || null;
  const rep = await scanRepoSecurity(repo, kind, env, requestedRevision);
  // A revision override is a preflight only: never stamp its grade onto a pick
  // whose pinned/downloaded revision is different.
  if (pick && (!revision || revision === pick.sha || !pick.sha)) {
    await env.DB.prepare("UPDATE picks SET sec_grade=?, sec_report=?, sec_scanned_at=?, sha=COALESCE(sha,?) WHERE id=?")
      .bind(rep.overall, JSON.stringify(rep), new Date().toISOString(), rep.revision === "main" ? null : rep.revision, id).run();
  }
  return rep;
}

// Hard download gate. Only A/B model and dataset grades pass; no environment
// override may turn missing, C, D, or F into a downloadable pick.
export function secDownloadOk(pick) {
  if (!["model", "dataset"].includes(pick.kind)) return true;
  if (!(pick.sec_grade === "A" || pick.sec_grade === "B")) return false;
  return gradedRevision(pick) !== null && gradedRevision(pick) === String(pick.sha || "").toLowerCase();
}

// The commit the stored grade was given for (sec_report.revision), lower-cased, or null.
export function gradedRevision(pick) {
  let rep = pick.sec_report;
  if (typeof rep === "string") { try { rep = JSON.parse(rep); } catch { return null; } }
  const rev = rep && typeof rep.revision === "string" ? rep.revision.toLowerCase() : null;
  return rev && /^[a-f0-9]{40}$/.test(rev) ? rev : null;
}
