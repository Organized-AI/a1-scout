// Scout tab: search Hugging Face as it is right now and add what you choose to the picks.
// Type a name, an owner/name or paste a huggingface.co link; newest first unless you pick another sort.
// A GGUF repo holds one file per size, so "Choose a file" lists them and adds just the one you want.
// index.html gives the hooks: HubSearch.html(kind) in the Scout view, HubSearch.wire({ call, onChange }) after each render.
(() => {
  const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const gb = b => b == null ? null : b >= 1e9 ? (b / 1e9).toFixed(1) + " GB" : b >= 1e6 ? (b / 1e6).toFixed(0) + " MB" : (b / 1e3).toFixed(0) + " KB";
  const num = n => n == null ? null : n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(n);
  const day = d => { const t = Date.parse(d || ""); return isNaN(t) ? null : new Date(t).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }); };

  const KINDS = { model: "models", dataset: "datasets", space: "spaces" };
  const SORTS = { recent: "newest", updated: "updated", trending: "trending", likes: "likes", downloads: "downloads" };
  const FORMATS = { "": "any format", mlx: "MLX", gguf: "GGUF" };
  // Kept across renders of the Scout view (a scan or an approval repaints it), so a search isn't lost.
  const st = { q: "", kind: "model", sort: "recent", format: "", results: null, err: "", busy: false, files: {}, seq: 0 };
  let ctx = null, timer = null;

  const hubUrl = r => `https://huggingface.co/${r.kind === "dataset" ? "datasets/" : r.kind === "space" ? "spaces/" : ""}${r.repo}`;
  const chips = (name, map, cur, skip = () => false) => Object.entries(map).filter(([k]) => !skip(k)).map(([k, label]) =>
    `<button type="button" class="kchip" data-hub-${name}="${k}" aria-pressed="${k === cur}">${label}</button>`).join("");

  function html(kind) {
    if (st.results === null && !st.q && KINDS[kind]) st.kind = kind;      // opens on the type the list is showing
    return `<div class="hub" id="hub">
      <div class="hub-bar"><input id="hub-q" type="search" value="${esc(st.q)}" autocomplete="off" spellcheck="false" enterkeyhint="search"
        aria-label="Search Hugging Face" placeholder="Search Hugging Face live: a name, owner/name, or paste a link">
        <button type="button" class="btn go" id="hub-go">Search</button></div>
      <div class="hub-opts" id="hub-opts">${optsHtml()}</div>
      <div id="hub-out" aria-live="polite">${outHtml()}</div></div>`;
  }
  const optsHtml = () => `<span class="kchips" role="group" aria-label="Type to search">${chips("kind", KINDS, st.kind)}</span>
    ${st.kind === "model" ? `<span class="kchips" role="group" aria-label="Model format">${chips("format", FORMATS, st.format)}</span>` : ""}
    <span class="ksort" role="group" aria-label="Sort results">sort ${chips("sort", SORTS, st.sort, k => k === "downloads" && st.kind === "space")}</span>`;

  function outHtml() {
    if (st.busy && !st.results) return `<div class="hub-note">Searching Hugging Face…</div>`;
    if (st.err) return `<div class="hub-note" role="alert" style="color:var(--bad)">${esc(st.err)}</div>`;
    if (!st.results) return "";
    const head = `<div class="hub-head"><span>${st.results.length ? `${st.results.length} on Hugging Face now${st.q ? ` for “${esc(st.q)}”` : ""}, ${SORTS[st.sort]} first` : "Nothing on Hugging Face matches that."}</span>
      <button type="button" class="btn" id="hub-clear">Clear</button></div>`;
    return head + st.results.map(rowHtml).join("");
  }
  function rowHtml(r) {
    const meta = [KINDS[r.kind].slice(0, -1), r.created && `released ${day(r.created)}`, r.modified && day(r.modified) !== day(r.created) && `updated ${day(r.modified)}`,
      `${num(r.likes)} likes`, r.downloads != null && `${num(r.downloads)} downloads`, gb(r.size_bytes), r.license, r.library || r.sdk, r.pipeline].filter(Boolean);
    const gated = r.gated && !["false", "False", "null"].includes(r.gated);
    const acts = r.pick
      ? `<span class="chip st-${esc(r.pick)}">in picks · ${esc(r.pick)}</span>${["new", "skipped"].includes(r.pick) ? `<button type="button" class="btn go" data-hub-approve="${esc(r.id)}">Approve</button>` : ""}`
      : `<button type="button" class="btn" data-hub-files="${esc(r.id)}">${r.formats.includes("gguf") ? "Choose a file" : "Size and files"}</button>
         <button type="button" class="btn" data-hub-add="${esc(r.id)}">Add to picks</button><button type="button" class="btn go" data-hub-add="${esc(r.id)}" data-approve="1">Add and approve</button>`;
    return `<div class="hub-row${r.exact ? " exact" : ""}" data-hub-row="${esc(r.id)}">
      <div><div class="repo"><a href="${hubUrl(r)}" target="_blank" rel="noopener">${esc(r.title || r.repo)}</a></div>
        <div class="meta">${meta.map(esc).join(" · ")}</div>
        ${r.summary ? `<div class="summ">${esc(r.summary)}</div>` : ""}
        <div class="chips">${r.exact ? `<span class="chip st-approved">the link you pasted</span>` : ""}${r.formats.map(f => `<span class="chip">${FORMATS[f]}</span>`).join("")}${gated ? `<span class="chip flag">gated: accept its license on Hugging Face first</span>` : ""}${r.msg ? `<span class="chip flag">${esc(r.msg)}</span>` : ""}</div>
        ${filesHtml(r)}</div>
      <div class="acts">${acts}</div></div>`;
  }
  // One row per weight file: adding one saves the pick with that file as its include list, so only it downloads.
  function filesHtml(r) {
    const f = st.files[r.id];
    if (!f || r.pick) return "";
    if (f === "loading") return `<div class="hub-files"><span class="meta">Reading the file list…</span></div>`;
    if (f.error) return `<div class="hub-files"><span class="meta" style="color:var(--bad)">${esc(f.error)}</span></div>`;
    // Only GGUF files stand alone (one file is one whole model); other weights are shards that need each other.
    const list = f.files.filter(x => /\.gguf$/i.test(x.path)), pick = list.length > 0, show = pick ? list : f.files;
    return `<div class="hub-files"><div class="meta">Whole repo: ${gb(f.total_bytes)} in ${f.count} files.${pick ? " Pick one file to download only that:" : ""}</div>
      ${show.map(x => `<div class="hub-file"><code>${esc(x.path)}</code><span>${gb(x.size)}</span>${pick ? `
        <button type="button" class="btn" data-hub-add="${esc(r.id)}" data-file="${esc(x.path)}">Add</button><button type="button" class="btn go" data-hub-add="${esc(r.id)}" data-file="${esc(x.path)}" data-approve="1">Add and approve</button>` : ""}</div>`).join("")}</div>`;
  }

  function paint() {
    const out = $("#hub-out"); if (!out) return;
    out.innerHTML = outHtml(); out.classList.toggle("busy", st.busy);
    const o = $("#hub-opts"); if (o) o.innerHTML = optsHtml();
    wireOut();
  }
  async function search() {
    clearTimeout(timer);
    const seq = ++st.seq; st.busy = true; st.err = ""; paint();
    const p = new URLSearchParams({ q: st.q, kind: st.kind, sort: st.sort });
    if (st.format && st.kind === "model") p.set("format", st.format);
    let r; try { r = await ctx.call(`/api/hub/search?${p}`); } catch (e) { r = { error: `Couldn't reach A1 Scout: ${e.message}` }; }
    if (seq !== st.seq) return;                       // a newer search took over
    st.busy = false;
    if (r?.error || !Array.isArray(r?.results)) { st.err = r?.error || "Hugging Face search failed."; st.results = st.results || null; }
    else { st.results = r.results; st.kind = r.kind; st.files = {}; }   // a pasted /datasets/ link switches the type
    paint();
  }
  const clear = () => { st.seq++; st.q = ""; st.results = null; st.err = ""; st.busy = false; st.files = {}; const i = $("#hub-q"); if (i) i.value = ""; paint(); };

  async function showFiles(id) {
    const r = st.results?.find(x => x.id === id); if (!r) return;
    if (st.files[id] && st.files[id] !== "loading") { delete st.files[id]; return paint(); }   // second click closes
    st.files[id] = "loading"; paint();
    let f; try { f = await ctx.call(`/api/hub/files?${new URLSearchParams({ repo: r.repo, kind: r.kind })}`); } catch (e) { f = { error: e.message }; }
    st.files[id] = f?.files ? f : { error: f?.error || "Couldn't read the file list." };
    paint();
  }
  async function add(id, btn) {
    const r = st.results?.find(x => x.id === id); if (!r) return;
    const file = btn.dataset.file || null, approve = btn.dataset.approve === "1";
    $$(`[data-hub-row="${CSS.escape(id)}"] button`).forEach(b => b.disabled = true); btn.textContent = "Adding…";
    let a; try {
      a = await ctx.call("/api/picks/add", { method: "POST", body: JSON.stringify({ repo: r.repo, kind: r.kind, via: "search",
        source: "added from Hugging Face search", ...(file ? { include: [file], note: `only ${file}` } : {}) }) });
      if (a?.ok && approve) await ctx.call("/api/picks/status", { method: "POST", body: JSON.stringify({ id: a.id, status: "approved" }) });
    } catch (e) { a = { error: e.message }; }
    if (a?.ok) { r.pick = a.already || (approve ? "approved" : "new"); r.msg = ""; delete st.files[id]; ctx.onChange?.(); }
    else r.msg = `Couldn't add it: ${a?.error || "no answer"}`;
    paint();
  }
  async function approve(id) {
    const r = st.results?.find(x => x.id === id); if (!r) return;
    let a; try { a = await ctx.call("/api/picks/status", { method: "POST", body: JSON.stringify({ id, status: "approved" }) }); } catch (e) { a = null; }
    if (a?.ok) { r.pick = "approved"; ctx.onChange?.(); } else r.msg = "Couldn't approve it.";
    paint();
  }

  function wireOut() {
    $$("[data-hub-kind]").forEach(b => b.onclick = () => { st.kind = b.dataset.hubKind; if (st.kind === "space" && st.sort === "downloads") st.sort = "recent"; search(); });
    $$("[data-hub-format]").forEach(b => b.onclick = () => { st.format = b.dataset.hubFormat; search(); });
    $$("[data-hub-sort]").forEach(b => b.onclick = () => { st.sort = b.dataset.hubSort; search(); });
    $$("[data-hub-add]").forEach(b => b.onclick = () => add(b.dataset.hubAdd, b));
    $$("[data-hub-approve]").forEach(b => b.onclick = () => approve(b.dataset.hubApprove));
    $$("[data-hub-files]").forEach(b => b.onclick = () => showFiles(b.dataset.hubFiles));
    const c = $("#hub-clear"); if (c) c.onclick = clear;
  }
  function wire(c) {
    ctx = c;
    const i = $("#hub-q"); if (!i) return;
    // Typing searches after a pause (two letters or more); Enter or Search runs it now, and with an empty box lists the newest.
    i.oninput = () => { st.q = i.value.trim(); clearTimeout(timer); if (st.q.length >= 2) timer = setTimeout(search, 400); };
    i.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); st.q = i.value.trim(); search(); } };
    i.addEventListener("search", () => { if (!i.value && st.results) clear(); });   // the field's own clear button
    $("#hub-go").onclick = () => { st.q = i.value.trim(); search(); };
    wireOut();
  }
  window.HubSearch = { html, wire };
})();
