// Live Hugging Face search for the Scout tab: the Hub as it is right now, not what the last scan kept.
//   GET  /api/hub/search  models, datasets or Spaces by name, owner/name or a pasted huggingface.co link
//   GET  /api/hub/files   the big files of one repo, so a GGUF repo can be added as one file instead of every size
//   POST /api/picks/dates fills in Hub dates on picks saved before dates were kept (a batch per call)
// Nothing here writes a pick: the page adds one through POST /api/picks/add, the same route chat uses.

// What the page calls a sort, and the Hub's name for it. Spaces have no download count.
export const HUB_SORTS = { recent: "createdAt", updated: "lastModified", trending: "trendingScore", likes: "likes", downloads: "downloads" };
export const HUB_KINDS = ["model", "dataset", "space"];
const FORMATS = ["mlx", "gguf"];
const EXPAND = {
  model: ["createdAt", "lastModified", "likes", "downloads", "gated", "pipeline_tag", "library_name", "tags", "sha", "trendingScore", "safetensors", "cardData"],
  dataset: ["createdAt", "lastModified", "likes", "downloads", "gated", "tags", "sha", "trendingScore", "cardData", "mainSize", "description"],
  space: ["createdAt", "lastModified", "likes", "sdk", "sha", "trendingScore", "cardData"],
};
// No segment may start with a dot, so "../x" can never walk out of the Hub path it is put into.
const REPO_ID = /^(?!\.)[\w.-]+\/(?!\.)[\w.-]+$/;

// "owner/name", or a huggingface.co link to a repo (with or without /datasets/ or /spaces/, and anything after the name).
// Returns { repo, kind } (kind only when the link says so), or null for plain search words.
export function repoFromQuery(q) {
  const s = String(q || "").trim();
  const m = s.match(/^(?:https?:\/\/)?(?:www\.)?(?:huggingface\.co|hf\.co)\/(?:(datasets|spaces)\/)?((?!\.)[\w.-]+\/(?!\.)[\w.-]+)/i);
  if (m) return { repo: m[2], kind: m[1] ? m[1].slice(0, -1).toLowerCase() : null };
  return REPO_ID.test(s) ? { repo: s, kind: null } : null;
}

// The date a pick is ordered by under "recent": when the repo was created on the Hub, so a new release stays on top
// however often its README is edited afterwards. Rows without a Hub date fall back to when Scout first saw them.
export const RECENT_ORDER = "COALESCE(json_extract(extra, '$.created'), first_seen) DESC, id";

const formatsOf = (kind, x) => kind !== "model" ? [] : FORMATS.filter(f =>
  (x.tags || []).includes(f) || (f === "mlx" ? x.library_name === "mlx" || /^mlx-community\//.test(x.id) : /gguf/i.test(x.id)));

function shape(kind, x) {
  const lic = x.cardData?.license;
  return {
    id: `${kind}:${x.id}`, kind, repo: x.id, title: kind === "space" ? x.cardData?.title || null : null,
    created: x.createdAt || null, modified: x.lastModified || null,
    likes: x.likes || 0, downloads: x.downloads ?? null, trending: x.trendingScore || 0,
    gated: String(x.gated ?? false), license: lic ? [].concat(lic).join(",") : null,
    pipeline: x.pipeline_tag || null, library: x.library_name || null, sdk: x.sdk || null, formats: formatsOf(kind, x),
    // The list API gives no download size for a model or Space (parameter counts mislead for packed and GGUF weights),
    // so the page reads it from the file list (/api/hub/files) when asked, and the pick is sized when it is added.
    size_bytes: kind === "dataset" ? x.mainSize ?? null : null,
    summary: kind === "dataset" ? String(x.description || "").replace(/\s+/g, " ").trim().slice(0, 200) || null : null,
  };
}

// deps: { hf, qs } from index.js (the Hub fetch with the token, the expand[] query builder).
export async function hubSearch(env, deps, params) {
  const q = String(params.q || "").trim().slice(0, 200);
  const exact = repoFromQuery(q);
  const kind = exact?.kind || params.kind || "model";
  if (!HUB_KINDS.includes(kind)) return { error: `kind must be one of ${HUB_KINDS.join("|")}`, status: 400 };
  const sort = params.sort || "recent";
  if (!Object.hasOwn(HUB_SORTS, sort) || (sort === "downloads" && kind === "space"))
    return { error: `sort must be one of ${Object.keys(HUB_SORTS).filter(s => kind !== "space" || s !== "downloads").join("|")}`, status: 400 };
  const format = params.format || "";
  if (format && !(kind === "model" && FORMATS.includes(format))) return { error: `format must be one of ${FORMATS.join("|")} (models only)`, status: 400 };
  const limit = /^\d+$/.test(params.limit || "") ? Math.min(Math.max(+params.limit, 1), 100) : 30;

  const list = deps.hf(`/${kind}s?${deps.qs({ ...(q ? { search: exact ? exact.repo : q } : {}), sort: HUB_SORTS[sort], direction: "-1",
    limit: String(limit), ...(format ? { filter: format } : {}) }, EXPAND[kind])}`, env);
  // A pasted link or owner/name: that repo comes first whatever the sort, even when the search index hasn't caught up.
  const one = exact ? deps.hf(`/${kind}s/${exact.repo}?${deps.qs({}, EXPAND[kind])}`, env).catch(() => null) : null;
  const [rows, hit] = await Promise.all([list, one]);
  const out = [];
  if (hit?.id) out.push({ ...shape(kind, hit), exact: true });
  for (const x of Array.isArray(rows) ? rows : []) if (x?.id && !out.some(o => o.repo === x.id)) out.push(shape(kind, x));

  // Which of these are already picks, and where they stand.
  if (out.length) {
    const have = (await env.DB.prepare(`SELECT id, status FROM picks WHERE id IN (${out.map(() => "?").join(",")})`).bind(...out.map(o => o.id)).all()).results;
    const st = new Map(have.map(r => [r.id, r.status]));
    for (const o of out) o.pick = st.get(o.id) || null;
  }
  return { q, kind, sort, format: format || null, results: out };
}

// The files worth choosing between: 50 MB and up, biggest names first by path. total_bytes is the whole repo at main.
export async function hubFiles(env, deps, { repo, kind = "model" }) {
  if (!REPO_ID.test(repo || "")) return { error: "repo must be owner/name", status: 400 };
  if (!HUB_KINDS.includes(kind)) return { error: `kind must be one of ${HUB_KINDS.join("|")}`, status: 400 };
  const tree = await deps.hf(`/${kind}s/${repo}/tree/main?recursive=true&limit=1000`, env);
  const files = (Array.isArray(tree) ? tree : []).filter(f => f.type === "file");
  return {
    repo, kind, total_bytes: files.reduce((a, f) => a + (f.size || 0), 0), count: files.length,
    files: files.filter(f => (f.size || 0) >= 50e6).map(f => ({ path: f.path, size: f.size })).sort((a, b) => a.path.localeCompare(b.path)).slice(0, 200),
  };
}

// Picks saved before Hub dates were kept: read created and last-modified for a batch, so "recent" orders them by release
// too. A repo the Hub no longer serves is marked and not asked again. The page calls this until left is 0.
export async function fillDates(env, deps, batch = 40) {
  const missing = "kind IN ('model','dataset','space') AND json_extract(extra, '$.created') IS NULL AND json_extract(extra, '$.no_date') IS NULL";
  const rows = (await env.DB.prepare(`SELECT id, kind, repo FROM picks WHERE ${missing} ORDER BY id LIMIT ?`).bind(batch).all()).results;
  let filled = 0, gone = 0, failed = 0;
  await Promise.all(rows.map(async r => {
    let info = null, status = 0;
    try { info = await deps.hf(`/${r.kind}s/${r.repo}?${deps.qs({}, ["createdAt", "lastModified"])}`, env); }
    catch (e) { status = +(String(e.message).match(/HF (\d{3})/)?.[1] || 0); }
    if (info?.createdAt) {
      await env.DB.prepare("UPDATE picks SET extra=json_set(COALESCE(extra, '{}'), '$.created', ?, '$.modified', ?) WHERE id=?")
        .bind(info.createdAt, info.lastModified || info.createdAt, r.id).run();
      filled++;
    } else if (info || status === 401 || status === 403 || status === 404) {   // gone, private or renamed: the Hub answers 401 for a repo it won't show
      await env.DB.prepare("UPDATE picks SET extra=json_set(COALESCE(extra, '{}'), '$.no_date', 1) WHERE id=?").bind(r.id).run();
      gone++;
    } else failed++;                                                            // rate limit or a network error: asked again next call
  }));
  const left = (await env.DB.prepare(`SELECT COUNT(*) n FROM picks WHERE ${missing}`).first())?.n || 0;
  return { filled, gone, failed, left };
}
