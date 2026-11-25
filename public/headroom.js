// A1 Headroom: what each Mac can run before memory runs out. Per Mac, five test cards (RUNG, PACE, CROWD, TENANTS,
// RECALL): planner estimates from agent.py headroom plan, and measured runs from agent.py headroom run. Below them,
// RAM Scout's Best deals with price, percent under the market median, $ per GB and an estimated tok/s.
// Bench shows it behind a Headroom toggle; lab.js reads HeadroomView.measured() and paceOf() for PACE.
(() => {
  const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const gb = b => b == null ? "—" : (b / 1e9).toFixed(1) + " GB";
  const money = n => "$" + Number(n).toLocaleString("en-US", { maximumFractionDigits: 2 });
  const RM = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  const store = { get: (k, d) => window.__a1store?.get(k, d) ?? d, set: (k, v) => window.__a1store?.set(k, v) };
  const num = x => typeof x === "number" && isFinite(x) && x > 0 ? x : null;
  const norm = s => String(s ?? "").toLowerCase().replace(/[^a-z0-9]/g, "");

  const CREDIT = "Agent Headroom 0.1.0 (unmodified, commit 60456e7)";
  const NOTE = "planner estimate, simulated probe, not run";
  // Five cards, in this order. Only RUNG and PACE come from planner rows; the others show "not estimated yet" until a run exists.
  const CARDS = [
    { key: "RUNG", test: "ladder", sub: "Largest model and context that fit, split and co-located", estimated: true },
    { key: "PACE", test: "inference", sub: "Qwen3.8-27B inference: model, quant and context, split and co-located", estimated: true },
    { key: "CROWD", test: "host_pressure", sub: "Host memory under pressure from other apps" },
    { key: "TENANTS", test: "residency", sub: "Models that stay resident together" },
    { key: "RECALL", test: "warm_contexts", sub: "Contexts that stay warm for a repeat request" },
  ];
  const ARRS = [{ id: "split", label: "Split" }, { id: "co-located", label: "Co-located" }];
  const SORTS = [{ id: "gbpd", label: "Usable GPU GB per dollar" }, { id: "tps", label: "Estimated tok/s" }];
  // Speed reference: the Lab's formula (0.6 x bandwidth / weights) on the PACE model's 4-bit weights from the catalog.
  const REF = /qwen3\.?8-27b-4bit/i, REF_LABEL = "Qwen3.8-27B 4-bit";
  const LAB_MACS = [{ id: "m1", label: "M1 Pro 16 GB" }, { id: "m4", label: "M4 16 GB" }, { id: "m6", label: "M6 32 GB" }, { id: "m5p", label: "M5 Pro 64 GB" }];

  let byMac = {}, reference = null, loaded = false, loading = null, err = null;
  let callFn = null, rerenderFn = () => {}, enterNext = false;
  let sort = store.get("a1-headroom-sort", "gbpd"); if (!SORTS.some(s => s.id === sort)) sort = "gbpd";

  // Lab Macs (bandwidth from the shared Apple-spec table) plus the RAM Scout Macs.
  function macList() {
    const cs = window.ConsiderCore;
    const lab = LAB_MACS.map(m => ({ ...m, gb: cs?.LAB_SPECS?.[m.id]?.memory_gb ?? null, bandwidth_gbs: cs?.bandwidthForMachine?.(m.id)?.gbs ?? null }));
    const ram = (window.RamScoutMacs?.list?.() || []).filter(m => !lab.some(l => l.id === m.id))
      .map(m => ({ id: m.id, label: m.label, gb: m.gb, bandwidth_gbs: m.bandwidth_gbs }));
    return [...lab, ...ram];
  }

  // ---------- data ----------
  function load(call, macIds) {
    callFn = call || callFn;
    if (!callFn) return Promise.resolve(null);
    const ids = macIds || macList().map(m => m.id);
    const one = id => callFn(`/api/headroom?machine=${encodeURIComponent(id)}`).then(d => {
      if (!d || d.error || !Array.isArray(d.plans)) throw new Error(d?.error || `no headroom data for ${id}`);
      byMac[id] = { plans: d.plans, runs: Array.isArray(d.runs) ? d.runs : [] };
    });
    const cat = callFn("/api/catalog").then(c => {
      const item = (c?.categories || []).filter(x => x.id === "models").flatMap(x => x.items || []).find(i => REF.test(i.name));
      reference = num(item?.bytes);
    });
    loading = Promise.allSettled([...ids.map(one), cat]).then(rs => {
      const bad = rs.find(r => r.status === "rejected");
      err = bad ? (bad.reason?.message || "request failed") : null;
      loaded = true; return byMac;
    }).finally(() => { loading = null; });
    return loading;
  }
  function setData(d) { byMac = d || {}; loaded = true; }
  function setReference(bytes) { reference = num(bytes); }

  // The latest measured inference run for a Mac (status ok), or null. Lab reads it for PACE.
  function measured(mid) {
    return (byMac[mid]?.runs || []).find(r => r.test === "inference" && r.measured === true) || null;
  }
  // PACE numbers from a run: tok/s from the metrics, peak memory from the memory block (host first, then GPU).
  // Field names as the run records them; a missing one is null.
  function paceOf(run) {
    const m = run?.metrics || {}, mem = run?.memory || {};
    return { tok_s: num(m.end_to_end_output_tokens_per_second) ?? num(m.output_tokens_per_second),
      peak: num(mem.peak_host_used_bytes) ?? num(mem.peak_gpu_used_bytes) };
  }

  function sortBy(key) {
    if (!SORTS.some(s => s.id === key)) return;
    sort = key; store.set("a1-headroom-sort", sort);
  }
  function show() { enterNext = true; }

  // ---------- deals ----------
  const tpsFor = gbs => gbs && reference ? 0.6 * gbs * 1e9 / reference : null;
  function dealRows(deals) {
    return deals.filter(m => m?.deal).map(m => {
      const d = m.deal, usable = (m.gb || 0) * (m.gb <= 36 ? 0.67 : 0.75);
      return { m, d, pct: d.market_median ? Math.round((1 - d.price / d.market_median) * 100) : null,
        perGb: m.gb ? d.price / m.gb : null, perDollar: usable / d.price, tps: tpsFor(m.bandwidth_gbs),
        link: /^https:\/\//.test(d.item_url || "") ? d.item_url : null };
    });
  }
  function ordered(rows) {
    if (sort === "tps") return [...rows].sort((a, b) => (a.tps == null) - (b.tps == null) || (b.tps ?? 0) - (a.tps ?? 0));
    return [...rows].sort((a, b) => b.perDollar - a.perDollar);
  }
  function dealHtml(r) {
    const d = r.d;
    const pct = r.pct == null ? "no market median" : r.pct >= 0 ? `${r.pct}% under market median` : `${-r.pct}% over market median`;
    return `<article class="hr-deal" data-deal="${esc(r.m.id)}">
      <div class="hr-deal-h"><span class="hr-rank">#${esc(d.rank)}</span><div><b>${esc(r.m.label)}</b><small>${esc([d.place, d.source].filter(Boolean).join(" · "))}</small></div></div>
      <dl class="hr-figs">
        <div><dt>Price</dt><dd>${money(d.price)}</dd></div>
        <div><dt>Market median</dt><dd>${d.market_median != null ? money(d.market_median) : "—"}</dd></div>
        <div><dt>vs market</dt><dd>${esc(pct)}</dd></div>
        <div><dt>Per GB</dt><dd>${r.perGb != null ? `$${r.perGb.toFixed(2)}` : "—"}</dd></div>
        <div><dt>Usable GPU GB per $100</dt><dd>${(r.perDollar * 100).toFixed(2)}</dd></div>
        <div><dt>Est. speed</dt><dd>${r.tps != null ? `${r.tps.toFixed(1)} tok/s` : "no speed estimate"}</dd></div>
      </dl>
      ${r.link ? `<a class="hr-link" href="${esc(r.link)}" target="_blank" rel="noopener">View listing</a>` : `<small class="hr-mut">No listing link</small>`}
    </article>`;
  }
  function dealsHtml(deals) {
    const rows = ordered(dealRows(deals));
    return `<section class="hr-deals" aria-label="RAM Scout deals">
      <header class="hr-deals-h"><h3>RAM Scout deals</h3>
        <label class="hr-sort">Sort by <select data-hr-sort>${SORTS.map(s => `<option value="${s.id}"${s.id === sort ? " selected" : ""}>${esc(s.label)}</option>`).join("")}</select></label></header>
      ${rows.length ? `<div class="hr-deal-list">${rows.map(dealHtml).join("")}</div>`
        : `<p class="hr-mut">No RAM Scout deals yet. Use "Test in A1 Scout" in RAM Scout, or import its JSON on the Lab.</p>`}
      <p class="hr-note">Usable GPU GB is 67% of memory up to 36 GB and 75% above, the planner's budgets. Est. tok/s is 0.6 × memory bandwidth ÷ weights,
        the Lab's formula, with ${REF_LABEL} weights (${reference ? gb(reference) : "not loaded"}). "No speed estimate" where the Mac's bandwidth or the catalog is missing.</p>
    </section>`;
  }

  // ---------- cards ----------
  function arrHtml(a, rows) {
    const r = rows.find(x => x.arrangement === a.id);
    const max = Math.max(1, ...rows.map(x => Number(x.context_tokens) || 0));
    const fits = !!(r?.model_id && Number(r.context_tokens) > 0);
    const warn = Array.isArray(r?.warnings) ? r.warnings : [];
    return `<div class="hr-arr" data-arr="${a.id}"><span class="hr-kick">${esc(a.label)}</span>
      ${fits ? `<b>${esc(r.model_id)}</b><small>${esc(r.quant || "quant not stated")} · ${Number(r.context_tokens).toLocaleString("en-US")} context tokens</small>
        <i class="hr-bar" aria-hidden="true"><b data-bar style="width:${(Number(r.context_tokens) / max * 100).toFixed(1)}%"></b></i>`
        : `<b class="hr-nofit">does not fit</b>`}
      ${warn.length ? `<details class="hr-warn"><summary>${warn.length} planner warning${warn.length > 1 ? "s" : ""}</summary><ul>${warn.map(w => `<li>${esc(w)}</li>`).join("")}</ul></details>` : ""}
    </div>`;
  }
  function cardHtml(c, rows, run) {
    const measured = run?.measured === true;
    let body;
    if (measured) {
      const p = paceOf(run);
      const figs = c.key === "PACE" ? `<p class="hr-big">${p.tok_s != null ? `${p.tok_s.toFixed(1)} tok/s` : "no tok/s in the run"} · ${p.peak != null ? `${gb(p.peak)} peak memory` : "no peak memory in the run"}</p>` : "";
      body = `${figs}<p class="hr-mut">Measured run, status ${esc(run.status)}${run.created_at ? `, ${esc(String(run.created_at).slice(0, 10))}` : ""}.</p>`;
    } else if (c.estimated) {
      body = rows.length ? `<div class="hr-arrs">${ARRS.map(a => arrHtml(a, rows)).join("")}</div>${run ? `<p class="hr-mut">Last run: ${esc(run.status)}.</p>` : ""}`
        : `<p class="hr-mut">No plan yet. Run <code>agent.py headroom plan</code>.</p>`;
    } else {
      body = `<p class="hr-mut">Not run; not estimated yet${run ? `; last run ${esc(run.status)}` : ""}.</p>`;
    }
    return `<section class="hr-card${measured ? " is-measured" : ""}" data-card="${c.key}" data-test="${c.test}">
      <header><b>${c.key}</b><span class="hr-badge ${measured ? "ok" : "est"}">${measured ? "Measured" : "Estimate"}</span></header>
      <small class="hr-sub">${esc(c.sub)}</small>
      ${body}${measured ? "" : `<small class="hr-note">${NOTE}</small>`}
    </section>`;
  }
  function macHtml(m) {
    const d = byMac[m.id] || {}, rows = d.plans || [], runs = d.runs || [];
    const bits = [m.gb ? `${m.gb} GB` : null, m.bandwidth_gbs ? `${m.bandwidth_gbs} GB/s` : null].filter(Boolean).join(" · ");
    return `<article class="hr-mac" data-mac="${esc(m.id)}"><header><h3>${esc(m.label || m.id)}</h3><small>${esc(bits)}</small></header>
      <div class="hr-cards">${CARDS.map(c => cardHtml(c, rows.filter(r => r.test === c.test), runs.find(r => r.test === c.test))).join("")}</div></article>`;
  }

  // ---------- rendering ----------
  function html(opts = {}) {
    const macs = opts.macs || macList();
    const deals = opts.deals || (window.RamScoutMacs?.list?.() || []).filter(m => m.deal);
    const status = err ? `<p class="hr-err" role="status">Couldn't load all headroom data: ${esc(err)}</p>`
      : !loaded ? `<p class="hr-mut">${loading ? "Loading headroom plans and runs…" : "No headroom data loaded yet."}</p>` : "";
    return `<section class="hr${opts.embedded ? " hr-embed" : ""}" aria-label="A1 Headroom">
      <header class="hr-top"><span class="hr-kick">Headroom · planner estimates and measured runs</span>
        <p class="hr-credit">${esc(CREDIT)}</p></header>
      ${status}
      <div class="hr-macs">${macs.map(macHtml).join("")}</div>
      ${dealsHtml(deals)}
    </section>`;
  }

  // ---------- motion (GSAP only when present and reduced motion is off) ----------
  function animateIn(root) {
    if (RM() || !window.gsap) return;
    const cards = $$(".hr-card", root), bars = $$(".hr-bar b", root), deals = $$(".hr-deal", root);
    gsap.from(cards, { y: 12, opacity: 0, duration: .4, stagger: .05, ease: "power2.out", clearProps: "transform,opacity" });
    gsap.from(bars, { scaleX: 0, transformOrigin: "left", duration: .7, stagger: .03, ease: "power3.out", delay: .1 });
    gsap.from(deals, { y: 10, opacity: 0, duration: .35, stagger: .05, ease: "power2.out", clearProps: "transform,opacity", delay: .15 });
  }

  function wire(first, rerender, call) {
    rerenderFn = rerender || rerenderFn; callFn = call || callFn;
    const root = $(".hr"); if (!root) return;
    if (!loaded && !loading && callFn) load().then(() => rerenderFn());
    const sel = $("[data-hr-sort]", root);
    if (sel) sel.onchange = e => { sortBy(e.target.value); rerenderFn(); };
    const enter = first || enterNext; enterNext = false;
    if (enter) animateIn(root);
  }

  window.HeadroomView = { html, wire, load, setData, setReference, sortBy, show, measured, paceOf, macs: macList,
    loaded: () => loaded, sorts: SORTS };

  const css = document.createElement("style");
  css.textContent = `
  .hr{display:grid;gap:14px;min-width:0}
  .hr-kick{font:500 11px "IBM Plex Mono",monospace;letter-spacing:.12em;text-transform:uppercase;color:var(--accent)}
  .hr-top h3,.hr-deals h3,.hr-mac h3{font:600 15px "IBM Plex Mono",monospace;margin:4px 0}
  .hr-credit{font:12px "IBM Plex Mono",monospace;color:var(--mute);margin:4px 0 0}
  .hr-mut{color:var(--mute);font-size:13px;margin:0;line-height:1.5}
  .hr-err{color:var(--bad);font-size:13px;margin:0}
  .hr-macs{display:grid;gap:12px}
  .hr-mac{border:1px solid var(--line);border-radius:12px;padding:14px;background:var(--panel);min-width:0}
  .hr-mac>header{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}.hr-mac>header small{color:var(--mute);font-size:12px}
  .hr-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:10px;margin-top:10px}
  .hr-card{border:1px solid var(--line);border-radius:10px;padding:12px;background:var(--bg);display:grid;gap:6px;align-content:start;min-width:0}
  .hr-card.is-measured{border-color:var(--brand)}
  .hr-card>header{display:flex;justify-content:space-between;align-items:center;gap:8px}
  .hr-card>header b{font:700 13px "IBM Plex Mono",monospace}
  .hr-badge{font:600 10.5px "IBM Plex Mono",monospace;text-transform:uppercase;letter-spacing:.06em;padding:2px 8px;border-radius:999px;border:1px solid var(--line)}
  .hr-badge.ok{background:var(--brand);color:var(--on-brand);border-color:var(--brand)}
  .hr-badge.est{color:var(--mute)}
  .hr-sub{color:var(--mute);font-size:11.5px;line-height:1.4}
  .hr-note{color:var(--mute);font-size:11.5px;font-style:italic}
  .hr-big{font:600 15px "IBM Plex Mono",monospace;margin:0}
  .hr-arrs{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
  .hr-arr{display:grid;gap:3px;align-content:start;min-width:0}
  .hr-arr b{font:600 12.5px "IBM Plex Mono",monospace;overflow-wrap:anywhere}.hr-arr small{color:var(--mute);font-size:11.5px}
  .hr-nofit{color:var(--bad)}
  .hr-bar{display:block;height:6px;border-radius:3px;background:var(--chip);overflow:hidden;margin-top:4px}
  .hr-bar b{display:block;height:100%;background:var(--accent);border-radius:3px}
  .hr-warn{font-size:11px;color:var(--mute)}.hr-warn summary{cursor:pointer}.hr-warn ul{margin:4px 0 0;padding-left:16px}
  .hr-code,.hr code{font:12px "IBM Plex Mono",monospace;background:var(--chip);padding:1px 5px;border-radius:4px}
  .hr-deals{border:1px solid var(--line);border-radius:12px;padding:14px;background:var(--panel);min-width:0}
  .hr-deals-h{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
  .hr-sort{font:500 12px "IBM Plex Mono",monospace;display:flex;gap:8px;align-items:center}
  .hr-sort select{padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);min-height:36px}
  .hr-deal-list{display:grid;gap:8px;margin-top:10px}
  .hr-deal{border:1px solid var(--line);border-radius:10px;padding:12px;background:var(--bg);display:grid;gap:8px;min-width:0}
  .hr-deal-h{display:flex;gap:10px;align-items:center}.hr-deal-h b{font:600 13px "IBM Plex Mono",monospace;display:block}.hr-deal-h small{color:var(--mute);font-size:11.5px}
  .hr-rank{font:600 14px "IBM Plex Mono",monospace;color:var(--accent)}
  .hr-figs{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:6px;margin:0}
  .hr-figs dt{color:var(--mute);font-size:11px}.hr-figs dd{margin:0;font:600 13px "IBM Plex Mono",monospace;font-variant-numeric:tabular-nums}
  .hr-link{font:600 12.5px "IBM Plex Mono",monospace;color:var(--accent)}
  `;
  document.head.appendChild(css);
})();
