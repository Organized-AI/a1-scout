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
const GGUF_VALUE_SIZES = { 0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8 };
const HEADER_CAP = 24 * 1024 * 1024; // Range cap; weights are never fetched. Large-vocab GGUF metadata runs 10-20MB.
const HEADER_FIRST_TRY = 1024 * 1024; // most headers (and every later shard's) parse long before the cap
// Every GGUF a download would fetch is inspected. Above this many the pick is held: narrow it with an include list.
const MAX_GGUF_FILES = 24;
const REPO_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]*\/[A-Za-z0-9][A-Za-z0-9._-]*$/;

export function validSecurityRepoId(repo) {
  return typeof repo === "string" && repo.length <= 200 && REPO_ID_RE.test(repo) && !repo.includes("..");
}

// --- which files a grade covers ----------------------------------------------

// The include list (hf download --include globs) a pick is limited to, or null for the whole repo.
export function includeOf(pick) {
  let extra = pick?.extra;
  if (typeof extra === "string") { try { extra = JSON.parse(extra); } catch { return null; } }
  return Array.isArray(extra?.include) && extra.include.length ? extra.include : null;
}

const includeKey = include => JSON.stringify(include?.length ? [...new Set(include)].sort() : null);

export function validInclude(include) {
  return include == null || (Array.isArray(include) && include.length <= 20 &&
    include.every(g => typeof g === "string" && g && g.length <= 300 && !g.includes("..")));
}

// fnmatch as the hf CLI applies it: * and ? also cross folders, and "dir/" means everything under dir.
// Character classes are not translated, so a pattern with one is refused rather than matched differently here.
function includeMatcher(include) {
  if (!include?.length) return () => true;
  if (include.some(g => g.includes("["))) return null;
  const res = include.map(g => new RegExp("^" + (g.endsWith("/") ? g + "*" : g)
    .replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*").replace(/\?/g, ".") + "$", "s"));
  return name => res.some(rx => rx.test(name));
}

// A failure of the network or the Hub, not a finding about the repo: the pick is stored as E and graded again later.
class TransientScanError extends Error {}
const isTransientStatus = status => status === 408 || status === 425 || status === 429 || status >= 500;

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
        // Vocabularies: step over them without decoding, so inspecting many files stays cheap.
        for (let j = 0; j < count; j++) off += 8 + Number(view.getBigUint64(off, true));
        val = `<array type=8 len=${count}>`;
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

// GET one file of a repo. The HF token goes to huggingface.co only: redirects to the CDN are followed by hand, without it.
async function fetchHubFile(url, range, env) {
  let next = url;
  for (let hop = 0; hop < 5; hop++) {
    const target = new URL(next);
    if (target.protocol !== "https:") throw new Error("Hub redirected to a non-https address");
    const headers = { range, "user-agent": "a1-scout (organized-ai)" };
    if (env.HF_TOKEN && target.hostname === "huggingface.co") headers.authorization = `Bearer ${env.HF_TOKEN}`;
    let r;
    try { r = await fetch(next, { headers, redirect: "manual" }); }
    catch (e) { throw new TransientScanError(`Hub file request failed: ${e.message || e}`); }
    const location = r.headers.get("location");
    if (r.status >= 300 && r.status < 400 && location) {
      await r.body?.cancel().catch(() => {});
      next = new URL(location, next).href;
      continue;
    }
    if (!r.ok) {
      await r.body?.cancel().catch(() => {});
      const message = `Hub file HTTP ${r.status}`;
      throw isTransientStatus(r.status) ? new TransientScanError(message) : new Error(message);
    }
    return r;
  }
  throw new Error("too many redirects from the Hub");
}

// Stream a GGUF's metadata, stopping as soon as it parses and never past HEADER_CAP, even if the CDN ignores Range.
async function readGgufHeader(url, env) {
  const r = await fetchHubFile(url, `bytes=0-${HEADER_CAP - 1}`, env);
  if (!r.body) throw new Error("GGUF header has no response body");
  const reader = r.body.getReader();
  let buf = new Uint8Array(HEADER_FIRST_TRY), got = 0, tryAt = HEADER_FIRST_TRY;
  try {
    for (;;) {
      let chunk;
      try { chunk = await reader.read(); }
      catch (e) { throw new TransientScanError(`GGUF header read failed: ${e.message || e}`); }
      if (!chunk.done) {
        const part = chunk.value.subarray(0, HEADER_CAP - got);
        if (got + part.length > buf.length) {
          const bigger = new Uint8Array(Math.min(HEADER_CAP, Math.max(buf.length * 2, got + part.length)));
          bigger.set(buf.subarray(0, got));
          buf = bigger;
        }
        buf.set(part, got);
        got += part.length;
      }
      const last = chunk.done || got >= HEADER_CAP;
      if (!last && got < tryAt) continue;
      try { return { metadata: parseGgufMetadata(buf.subarray(0, got)), bytes: got }; }
      catch (e) {
        if (last || !/^header truncated/.test(e.message)) throw e;
        tryAt = got * 2;
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}

const SEV_RANK = { critical: 4, high: 3, medium: 2, low: 1 };

async function scanL2(repo, meta, env, revision, include = null) {
  const evidence = { source: null, displayed_len: null, actual_len: null, mismatch: false };
  const notes = [];
  const findings = [];
  const displayed = meta.gguf?.chat_template ?? meta.config?.chat_template ?? null;
  const siblings = (meta.siblings || []).map(s => s.rfilename || "");
  const inScope = includeMatcher(include);
  evidence.displayed_len = displayed ? displayed.length : null;
  if (!inScope) return ["C", evidence, ["include list uses a [..] pattern, which cannot be matched to exact files; review required"]];
  const covered = siblings.filter(inScope);
  if (!covered.length) return ["C", evidence, ["include list matches no file at this revision; review required"]];
  const ggufs = covered.filter(f => f.toLowerCase().endsWith(".gguf")).sort();
  const templates = []; // [file, template] for every template a download would bring
  let unread = false;
  if (ggufs.length > MAX_GGUF_FILES) {
    evidence.source = "not inspected";
    return ["C", evidence, [`${ggufs.length} GGUF files would download, more than the ${MAX_GGUF_FILES} one scan inspects; add an include list for the files you want`]];
  }
  if (ggufs.length) {
    evidence.gguf_files = [];
    for (const file of ggufs) {
      try {
        const { metadata, bytes } = await readGgufHeader(hfFileUrl(repo, revision, file), env);
        // tokenizer.chat_template, plus named variants (tokenizer.chat_template.tool_use and the like)
        const own = Object.entries(metadata).filter(([k, v]) => /^tokenizer\.chat_template(\.|$)/.test(k) && typeof v === "string" && v);
        for (const [key, template] of own) templates.push([file, template, key === "tokenizer.chat_template"]);
        evidence.gguf_files.push({ file, header_bytes: bytes, templates: own.length });
      } catch (e) {
        if (e instanceof TransientScanError) throw e;
        unread = true;
        evidence.gguf_files.push({ file, error: String(e.message || e).slice(0, 160) });
        notes.push(`could not independently read GGUF header of ${file}: ${e.message || e}`);
      }
    }
    evidence.source = `range-read headers of ${ggufs.length} GGUF file${ggufs.length === 1 ? "" : "s"}`;
  } else {
    for (const name of ["chat_template.jinja", "tokenizer_config.json"]) {
      if (!siblings.includes(name)) continue;
      try {
        const r = await fetchHubFile(hfFileUrl(repo, revision, name), "bytes=0-1048575", env);
        const text = await readCappedText(r, 1048576, name);
        const actual = name.endsWith(".json") ? (JSON.parse(text).chat_template ?? null) : text;
        // tokenizer_config.json may hold a list of named templates instead of one string
        if (Array.isArray(actual)) for (const t of actual) { if (typeof t?.template === "string") templates.push([name, t.template, t.name === "default"]); }
        else if (typeof actual === "string" && actual) templates.push([name, actual, true]);
        evidence.source = `fetched ${name}`;
      } catch (e) {
        if (e instanceof TransientScanError) throw e;
        unread = true;
        notes.push(`could not fetch ${name}: ${e.message || e}`);
      }
      break;
    }
  }
  evidence.actual_len = templates.length ? templates[0][1].length : null;

  // The same template usually repeats across quants: lint each distinct one once, but name every file that differs
  // from the one the Hub shows.
  const linted = new Set();
  for (const [file, template, main] of templates) {
    if (main && typeof displayed === "string" && displayed && displayed.trim() !== template.trim()) {
      evidence.mismatch = true;
      findings.push({
        severity: "critical", file,
        why: "template shown on the Hub differs from the template inside the downloadable file",
        match: "", context: "",
      });
    }
    if (linted.has(template)) continue;
    linted.add(template);
    findings.push(...lintTemplate(template).map(f => ({ ...f, file })));
  }
  if (!templates.length && typeof displayed === "string") findings.push(...lintTemplate(displayed));
  if (!templates.length) notes.push(ggufs.length ? "template not recovered from any GGUF" : "no chat template found in repo");

  const worst = findings.reduce((w, f) => Math.max(w, SEV_RANK[f.severity] || 0), 0);
  let grade = { 4: "F", 3: "D", 2: "C", 1: "B", 0: "A" }[worst];
  // A file that could not be read never clears, and never hides a worse finding in another file.
  if ((unread || !templates.length) && ["A", "B"].includes(grade)) grade = "C";
  if (displayed && !templates.length) notes.push("downloadable template was not independently verified; review required");
  evidence.findings = findings.sort((x, y) => (SEV_RANK[y.severity] || 0) - (SEV_RANK[x.severity] || 0)).slice(0, 25);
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
  let r;
  try { r = await fetch(url, { headers }); }
  catch (e) { throw new TransientScanError(`HF request failed: ${e.message || e}`); }
  if (!r.ok) {
    const message = `HF ${r.status} on ${url.slice(0, 100)}`;
    throw isTransientStatus(r.status) ? new TransientScanError(message) : new Error(message);
  }
  return r.json();
}

// Optional evidence: a definite refusal means "no evidence" (null, so the pick is held); an outage is retried.
const orNull = e => { if (e instanceof TransientScanError) throw e; return null; };

// Full pre-download scan of one Hub repo. kind: "model" | "dataset".
export async function scanRepoSecurity(repo, kind, env, revision = null, include = null) {
  if (!validSecurityRepoId(repo)) throw new Error("invalid Hugging Face repo id");
  if (!["model", "dataset"].includes(kind)) throw new Error("security scan supports models and datasets only");
  if (!validInclude(include)) throw new Error("include must be up to 20 file patterns");
  const pinnedRevision = typeof revision === "string" && /^[a-f0-9]{40}$/i.test(revision) ? revision : "main";
  const apiBase = kind === "dataset" ? "datasets" : "models";
  const apiRepo = repo.split("/").map(encodeURIComponent).join("/");
  const revisionPath = pinnedRevision === "main" ? "" : `/revision/${encodeURIComponent(pinnedRevision)}`;
  const meta = await fetchJson(`https://huggingface.co/api/${apiBase}/${apiRepo}${revisionPath}?full=true`, env);
  let sec = null;
  if (kind === "model") {
    sec = await fetchJson(`https://huggingface.co/api/models/${apiRepo}?securityStatus=true`, env).catch(orNull);
  }
  if (!/^[a-f0-9]{40}$/i.test(meta.sha || "")) throw new Error("Hub metadata names no commit, so a grade could not be tied to one");
  const effectiveRevision = meta.sha;
  if (pinnedRevision !== "main" && meta.sha.toLowerCase() !== pinnedRevision.toLowerCase())
    throw new Error("Hub returned metadata for a different commit than the requested revision");
  // The malware-scan status is for the repo's current commit; for any other commit it is no evidence.
  if (String(sec?.sha || "").toLowerCase() !== meta.sha.toLowerCase()) sec = null;
  let inventory = null;
  const secStatus = sec?.securityRepoStatus || sec;
  if (kind === "model" && secStatus?.scansDone === false && pinnedRevision !== "main") {
    inventory = await fetchJson(`https://huggingface.co/api/models/${apiRepo}/revision/${encodeURIComponent(effectiveRevision)}?blobs=true`, env)
      .catch(orNull);
  }
  const layers = {};
  {
    const [g, ev, notes] = scanL1(meta, sec, kind, inventory);
    layers.L1_file = { grade: g, evidence: ev, notes };
  }
  if (kind === "model") {
    const [g, ev, notes] = await scanL2(repo, meta, env, effectiveRevision, include);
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
    // What the grade covers: this commit, limited to these patterns (null = every file). The download gates compare both.
    scope: { include: include?.length ? include : null },
    recommendation: { A: "clear", B: "clear", C: "review", D: "hold", F: "hold" }[grade],
    honest_limits: "Layers 1-2 are checkable remotely, 3-4 on the host. Layer 5 is a " +
      "provenance grade only: a behavioral backdoor planted in weights during " +
      "fine-tuning does not show up in any file scan.",
  };
}

// --- D1 integration ----------------------------------------------------------

// --- clearing a C after review -----------------------------------------------
// A person can clear a C, never a D, F or E. The clearance holds for one commit, one include list and the reasons that
// were on screen; anything else is a new review. It never approves a pick, and the grade stays C.

// Why a report is C, in words: what the reviewer reads, and what a later scan must still match.
function reviewReasons(rep) {
  const out = [];
  for (const [layer, l] of Object.entries(rep.layers)) {
    if (l.grade !== "C") continue;
    const name = { L1_file: "Files", L2_template: "Template", L5_provenance: "Publisher" }[layer] || layer;
    const found = [...(l.notes || []), ...(l.evidence?.findings || []).map(f => `${f.file ? f.file + ": " : ""}${f.why}${f.match ? ` (${f.match})` : ""}`)];
    if (layer === "L5_provenance" && l.evidence?.assessment) found.unshift(l.evidence.assessment);
    for (const why of found.length ? found : ["graded C"]) out.push(`${name}: ${why}`);
  }
  return out;
}

const REVIEW_KEY = "kind=? AND repo=? AND revision=? AND files=?";
const reviewKey = r => [r.kind, r.repo, r.revision.toLowerCase(), includeKey(r.scope.include)];
const clearedMark = (rep, at) => ({ grade: "C", revision: rep.revision, include: rep.scope.include, at });

// Attach a standing clearance to a fresh C report. `preflight` scans (updates, companion files) have no pick row to
// show on the dashboard, so their C is kept here for review.
async function withClearance(env, rep, preflight = false) {
  const key = reviewKey(rep);
  const drop = () => env.DB.prepare(`DELETE FROM sec_reviews WHERE ${REVIEW_KEY}`).bind(...key).run();
  const row = await env.DB.prepare(`SELECT reasons, cleared_at FROM sec_reviews WHERE ${REVIEW_KEY}`).bind(...key).first();
  if (rep.overall !== "C") { if (row) await drop(); return rep; }
  rep.reasons = reviewReasons(rep);
  const same = row?.reasons === JSON.stringify(rep.reasons);
  if (same && row.cleared_at) return { ...rep, cleared: clearedMark(rep, row.cleared_at) };
  if (row && !same) await drop();
  if (preflight && !same) {
    // An older commit of the same files still waiting for review is moot once a newer one is asked about.
    await env.DB.prepare("DELETE FROM sec_reviews WHERE kind=? AND repo=? AND files=? AND cleared_at IS NULL AND origin='preflight'")
      .bind(key[0], key[1], key[3]).run();
    await env.DB.prepare("INSERT OR REPLACE INTO sec_reviews (kind,repo,revision,files,origin,reasons,report,scanned_at) VALUES (?,?,?,?,'preflight',?,?,?)")
      .bind(...key, JSON.stringify(rep.reasons), JSON.stringify(rep), new Date().toISOString()).run();
  }
  return rep;
}

// Clear (or, with undo, un-clear) the C the reviewer was looking at: `scanned_at` must be the one on screen.
export async function setClearance(env, { kind, repo, revision, include = null, scanned_at, undo = false } = {}) {
  await ensureSecuritySchema(env);
  if (!["model", "dataset"].includes(kind) || !validSecurityRepoId(repo) || !/^[a-f0-9]{40}$/i.test(String(revision || "")) ||
      !validInclude(include) || typeof scanned_at !== "string" || typeof undo !== "boolean")
    throw new Error("kind, repo, revision, include and scanned_at of the reviewed grade are required");
  const want = { kind, repo, revision, scope: { include } }, key = reviewKey(want);
  const covers = rep => rep?.overall === "C" && Array.isArray(rep.reasons) && rep.scope && String(rep.revision).toLowerCase() === key[2] && includeKey(rep.scope.include) === key[3];
  const pick = await env.DB.prepare("SELECT id,sha,sec_grade,sec_report,sec_scanned_at FROM picks WHERE kind=? AND repo=?").bind(kind, repo).first();
  const pickRep = pick?.sec_grade === "C" ? gradeReport(pick) : null;
  const row = await env.DB.prepare(`SELECT report, scanned_at FROM sec_reviews WHERE ${REVIEW_KEY}`).bind(...key).first();
  const rep = covers(pickRep) && pick.sec_scanned_at === scanned_at ? pickRep
    : row && row.scanned_at === scanned_at ? gradeReport({ sec_report: row.report }) : null;
  if (!covers(rep)) return null;
  const { cleared: _was, ...plain } = rep, reasons = JSON.stringify(rep.reasons), at = undo ? null : new Date().toISOString();
  const stmts = [env.DB.prepare(`INSERT INTO sec_reviews (kind,repo,revision,files,origin,reasons,report,scanned_at,cleared_at) VALUES (?,?,?,?,'pick',?,?,?,?)
    ON CONFLICT(kind,repo,revision,files) DO UPDATE SET reasons=excluded.reasons, report=excluded.report, cleared_at=excluded.cleared_at`)
    .bind(...key, reasons, JSON.stringify(plain), scanned_at, at)];
  // The pick's own report carries the mark, so its next scan, new commit or new include list drops it with the report.
  if (covers(pickRep) && JSON.stringify(pickRep.reasons) === reasons) {
    const { cleared: _old, ...own } = pickRep;
    stmts.push(env.DB.prepare("UPDATE picks SET sec_report=? WHERE id=? AND sec_report IS ?")
      .bind(JSON.stringify(at ? { ...own, cleared: clearedMark(own, at) } : own), pick.id, pick.sec_report));
  }
  await env.DB.batch(stmts);
  return { ok: true, kind, repo, revision: key[2], include, cleared_at: at };
}

// C grades with no pick row to show them: updates and companion files. Cleared ones stay a week, for undo.
export async function heldReviews(env) {
  await ensureSecuritySchema(env);
  const rows = (await env.DB.prepare(`SELECT kind, repo, revision, files, reasons, scanned_at, cleared_at FROM sec_reviews
    WHERE origin='preflight' AND (cleared_at IS NULL OR cleared_at > ?) ORDER BY cleared_at IS NOT NULL, scanned_at DESC LIMIT 50`)
    .bind(new Date(Date.now() - 7 * 86400e3).toISOString()).all()).results;
  return rows.map(({ files, reasons, ...r }) => ({ ...r, include: JSON.parse(files), reasons: JSON.parse(reasons) }));
}

let secSchemaReady = false;
export async function ensureSecuritySchema(env) {
  if (secSchemaReady) return;
  for (const col of ["sec_grade TEXT", "sec_report TEXT", "sec_scanned_at TEXT"]) {
    await env.DB.prepare(`ALTER TABLE picks ADD COLUMN ${col}`).run()
      .catch(e => { if (!/duplicate column/i.test(String(e))) throw e; });
  }
  await env.DB.prepare(`CREATE TABLE IF NOT EXISTS sec_reviews (kind TEXT NOT NULL, repo TEXT NOT NULL, revision TEXT NOT NULL, files TEXT NOT NULL,
    origin TEXT NOT NULL, reasons TEXT NOT NULL, report TEXT NOT NULL, scanned_at TEXT NOT NULL, cleared_at TEXT,
    PRIMARY KEY (kind, repo, revision, files))`).run();
  secSchemaReady = true;
}

// Drop grades that no longer describe what would download: another commit, another include list, or a report from
// before reports named their scope (those inspected only a repo's first GGUF). The picks are then graded again.
const clearStaleGrades = env => env.DB.prepare(
  "UPDATE picks SET sec_grade=NULL, sec_report=NULL, sec_scanned_at=NULL" +
  " WHERE sec_grade IS NOT NULL AND sec_grade <> 'E' AND kind IN ('model','dataset') AND status IN ('new','approved')" +
  " AND CASE WHEN json_valid(sec_report) THEN json_type(sec_report, '$.scope') IS NOT 'object'" +
  "   OR lower(json_extract(sec_report, '$.revision')) IS NOT lower(sha)" +
  "   OR json_extract(sec_report, '$.scope.include') IS NOT json_extract(extra, '$.include') ELSE 1 END").run();

// Store a grade only while the pick still points at what was scanned; a scan takes seconds and the pick can change.
const storeGrade = (env, pick, grade, report, revision = null) => env.DB.prepare(
  "UPDATE picks SET sec_grade=?, sec_report=?, sec_scanned_at=?, sha=COALESCE(sha,?) WHERE id=? AND sha IS ? AND extra IS ?")
  .bind(grade, JSON.stringify(report), new Date().toISOString(), revision, pick.id, pick.sha ?? null, pick.extra ?? null).run();

// Grade up to `limit` ungraded model/dataset picks, approved ones first. Called after
// each scout run and from POST /api/picks/scan.
export async function gradeUnscannedPicks(env, limit = 10) {
  await ensureSecuritySchema(env);
  await clearStaleGrades(env);
  const rows = (await env.DB.prepare(
    "SELECT id, kind, repo, sha, extra FROM picks WHERE (sec_grade IS NULL OR (sec_grade = 'E' AND sec_scanned_at < ?))" +
    " AND kind IN ('model','dataset') AND status IN ('new','approved')" +
    " ORDER BY (status = 'approved') DESC, score DESC LIMIT ?").bind(new Date(Date.now() - ERROR_RETRY_MS).toISOString(), limit).all()).results;
  const out = [];
  for (const r of rows) {
    try {
      const rep = await withClearance(env, await scanRepoSecurity(r.repo, r.kind, env, r.sha, includeOf(r)));
      await storeGrade(env, r, rep.overall, rep, rep.revision);
      out.push({ id: r.id, grade: rep.overall });
    } catch (e) {
      await storeGrade(env, r, "E", { error: String(e).slice(0, 300) });
      out.push({ id: r.id, grade: "E", error: String(e).slice(0, 200) });
    }
  }
  return out;
}

export async function scanSecurityPick(env, { id = null, repo = null, kind = null, revision = null, include = undefined } = {}) {
  await ensureSecuritySchema(env);
  let pick = null;
  if (id) pick = await env.DB.prepare("SELECT id,kind,repo,sha,extra FROM picks WHERE id=?").bind(id).first();
  if (id && !pick) throw new Error("pick not found");
  if (pick) { repo = pick.repo; kind = pick.kind; }
  if (!validSecurityRepoId(repo) || !["model", "dataset"].includes(kind)) throw new Error("valid repo and kind (model|dataset) required");
  if (revision != null && !/^[a-f0-9]{40}$/i.test(String(revision))) throw new Error("revision must be a 40-character Hub commit SHA");
  const requestedRevision = revision || pick?.sha || null;
  if (!validInclude(include)) throw new Error("include must be up to 20 file patterns");
  const own = pick ? includeOf(pick) : null;
  const requestedInclude = include === undefined ? own : include;
  const scanned = await scanRepoSecurity(repo, kind, env, requestedRevision, requestedInclude);
  // A revision or include override is a preflight only: never stamp its grade onto a pick
  // that would download something else.
  const forPick = pick && (!revision || revision === pick.sha || !pick.sha) && includeKey(requestedInclude) === includeKey(own);
  const rep = await withClearance(env, scanned, !forPick);
  if (forPick) {
    await storeGrade(env, pick, rep.overall, { ...rep, scope: { include: own } }, rep.revision);
  }
  return rep;
}

// Hard download gate. Only an A or B, or a C a person cleared for this commit and these files, passes; no environment
// override may turn a missing grade, C, D, or F into a downloadable pick.
export function secDownloadOk(pick) {
  if (!["model", "dataset"].includes(pick.kind)) return true;
  if (!["A", "B", "C"].includes(pick.sec_grade)) return false;
  const rep = gradeReport(pick);
  const rev = typeof rep?.revision === "string" ? rep.revision.toLowerCase() : "";
  if (!/^[a-f0-9]{40}$/.test(rev) || rev !== String(pick.sha || "").toLowerCase()) return false;
  // A report without a scope predates per-file checks and does not say what it covered.
  const files = includeKey(includeOf(pick));
  if (!rep.scope || typeof rep.scope !== "object" || includeKey(rep.scope.include) !== files) return false;
  if (pick.sec_grade !== "C") return true;
  const c = rep.cleared;
  return !!c && c.grade === "C" && "include" in c && String(c.revision).toLowerCase() === rev && includeKey(c.include) === files;
}

function gradeReport(pick) {
  let rep = pick.sec_report;
  if (typeof rep === "string") { try { rep = JSON.parse(rep); } catch { return null; } }
  return rep && typeof rep === "object" ? rep : null;
}
