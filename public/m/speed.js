// Speed Lab on the phone. One Mac per card, prompt sizes down the card, no wide tables.
// Reads only GET /api/bench/speed. The Consider estimate beside each measured value is computed here with the same
// math the Worker uses (public/speed-core.js), from the runs of the other Macs, so it is a prediction for this Mac and
// never its own measurement handed back.
(() => {
  const positive = n => typeof n === "number" && Number.isFinite(n) && n > 0;
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const MEMORY_GB = { m1: 16, m4: 16, m6: 32, m5p: 64, "dgx-spark": 128, "m5-max-128gb": 128 };
  const CACHE_LABEL = { "not_applicable": "No cache pair", "first-use-unconfirmed": "First use", "warm-repeat": "Warm" };
  const PAGE = 200, MAX_PAGES = 5;

  // "m4 jordans-mac-mini via Tailnet from m1" (spaces, or underscores once it has been through the upload rules)
  // is the Mac "m4 jordans-mac-mini", measured over Tailnet from m1. Anything else was measured on the Mac itself.
  function parseMachine(id) {
    const text = String(id ?? "");
    const m = /^(.*?)[ _]+via[ _]+tailnet[ _]+from[ _]+(.+)$/i.exec(text);
    if (!m) return { id: text, mac: text, route: "local", from: null };
    return { id: text, mac: m[1].replace(/_/g, " ").trim(), route: "tailnet", from: m[2].replace(/_/g, " ").trim() };
  }
  // The id Consider knows a Mac by: the whole name (m1), else its first word (m4 jordans-mac-mini -> m4).
  function chipId(mac) {
    const core = globalThis.SpeedCore;
    if (core?.MACHINE_CHIPS[mac]) return mac;
    const first = String(mac).split(/[ _]/)[0];
    return core?.MACHINE_CHIPS[first] ? first : null;
  }
  function macSpec(mac, rows) {
    const core = globalThis.SpeedCore, id = chipId(mac);
    const own = rows.find(r => r.probes?.probe_scope !== "client" && r.probes?.chip);
    const chip = (id && core?.MACHINE_CHIPS[id]) || own?.probes?.chip || null;
    const memory_gb = (id && MEMORY_GB[id]) || (own?.probes?.memory_bytes ? Math.round(own.probes.memory_bytes / 2 ** 30) : null);
    return { id: id || mac, chip, memory_gb };
  }
  const newest = rows => rows.reduce((best, r) => !best || (r.id || 0) > (best.id || 0) ? r : best, null);
  const sizeKey = r => `${r.workload}|${r.target_prompt_tokens}`;

  // What one prompt size measured under one condition: reading and writing speed and the wait for the first word.
  function cell(rows) {
    const read = newest(rows.filter(r => r.phase === "prefill")), write = newest(rows.filter(r => r.phase === "decode"));
    if (!read && !write) return null;
    const failed = [read, write].find(r => r && (r.fit === false || r.error));
    const ok = r => r && r.fit !== false && !r.error;
    // Reading speed: the reading probe's own figure, else the one the writing probe measured on the same text.
    const reading = ok(read) && positive(read.prompt_tok_s) ? { tok_s: read.prompt_tok_s, from: "reading probe", uid: read.uid }
      : ok(write) && positive(write.prompt_tok_s) ? { tok_s: write.prompt_tok_s, from: "writing probe", uid: write.uid } : null;
    const writing = ok(write) && positive(write.write_tok_s) ? { tok_s: write.write_tok_s, uid: write.uid } : null;
    // First word: time to the first token, else the whole one-token reading probe (its only token is the first word).
    const first = ok(write) && positive(write.ttft_ms) ? { ms: write.ttft_ms, from: "writing probe", uid: write.uid }
      : ok(read) && positive(read.ttft_ms) ? { ms: read.ttft_ms, from: "reading probe", uid: read.uid }
      : ok(read) && positive(read.latency_ms) ? { ms: read.latency_ms, from: "one-token reply", uid: read.uid } : null;
    return { reading, writing, first, read, write,
      problem: failed ? { kind: failed.fit === false ? "fit" : "error", text: failed.reason || failed.error || "No detail recorded" } : null };
  }

  // Consider's estimate for one phase at one prompt size on this Mac, from every other Mac's runs.
  function estimate(phase, size, spec, seed, others) {
    const core = globalThis.SpeedCore;
    if (!core?.phaseEstimate || !seed) return null;
    if (!spec.chip) return { tok_s: null, basis: "this Mac's chip is not known" };
    if (!seed.tokenizer || seed.tokenizer === "unknown") return { tok_s: null, basis: "this run did not record its tokenizer, so no other run can be matched to it" };
    const request = Object.fromEntries(["model", "bank", "tokenizer", "cache_state", "target", "engine_version", "precision"].map(k => [k, seed[k] ?? null]));
    const e = core.phaseEstimate(phase, size, spec, request, others, core.DEFAULT_SPECS, {});
    return { tok_s: e.tok_s, basis: e.tok_s == null ? "no other Mac has a matching run to estimate from" : `${e.basis}, from ${e.source_machine}` };
  }

  // rows -> [{ mac, chip, memory_gb, models: [{ model, routes, caches, views: { "<route>|<cache>": [size rows] }, coldWarm, routesCompared }] }]
  function build(rows) {
    const all = (rows || []).map(r => ({ ...r, _m: parseMachine(r.machine) }));
    const macs = new Map();
    for (const r of all) {
      if (!macs.has(r._m.mac)) macs.set(r._m.mac, []);
      macs.get(r._m.mac).push(r);
    }
    const out = [];
    for (const [mac, macRows] of macs) {
      const spec = macSpec(mac, macRows);
      const others = all.filter(r => r._m.mac !== mac);
      const models = [];
      for (const model of [...new Set(macRows.map(r => r.model))]) {
        const mine = macRows.filter(r => r.model === model);
        const routes = [...new Set(mine.map(r => r._m.route))].sort();
        const sizes = [...new Map(mine.map(r => [sizeKey(r), { workload: r.workload, tokens: r.target_prompt_tokens }])).values()]
          .sort((a, b) => a.tokens - b.tokens || a.workload.localeCompare(b.workload));
        const pick = (route, cache, s) => mine.filter(r => r._m.route === route && r.cache_state === cache && r.workload === s.workload && r.target_prompt_tokens === s.tokens);
        const views = {}, caches = {};
        for (const route of routes) {
          caches[route] = [...new Set(mine.filter(r => r._m.route === route).map(r => r.cache_state))]
            .sort((a, b) => Object.keys(CACHE_LABEL).indexOf(a) - Object.keys(CACHE_LABEL).indexOf(b));
          for (const cache of caches[route]) {
            views[`${route}|${cache}`] = sizes.map(s => {
              const c = cell(pick(route, cache, s));
              if (!c) return null;
              const seed = c.read || c.write;
              const er = c.problem ? null : estimate("prefill", s.tokens, spec, seed, others);
              const ew = c.problem ? null : estimate("decode", s.tokens, spec, seed, others);
              return { ...s, ...c, estimate: { reading: er, writing: ew,
                first: er && positive(er.tok_s) ? { ms: s.tokens / er.tok_s * 1000, basis: `${s.tokens.toLocaleString("en-US")} tokens at the estimated reading speed` } : er ? { ms: null, basis: er.basis } : null } };
            }).filter(Boolean);
          }
        }
        // Cold vs warm: the same prompt size, first use beside the warm repeat, on the Mac itself when it has both.
        const coldWarm = [];
        for (const route of routes) {
          if (!caches[route].includes("first-use-unconfirmed") || !caches[route].includes("warm-repeat")) continue;
          for (const s of sizes) {
            const cold = cell(pick(route, "first-use-unconfirmed", s)), warm = cell(pick(route, "warm-repeat", s));
            if (cold && warm) coldWarm.push({ ...s, route, cold, warm });
          }
        }
        // Local vs Tailnet: the same prompt size measured on the Mac and over Tailnet. A Mac measured only over Tailnet
        // is compared with the runs filed under its chip id (m4), and the card says which runs those are.
        const routesCompared = [];
        const peerId = chipId(mac);
        const local = routes.includes("local") ? { rows: mine.filter(r => r._m.route === "local"), from: mac }
          : peerId && peerId !== mac ? { rows: all.filter(r => r._m.route === "local" && r._m.mac === peerId && r.model === model), from: peerId } : null;
        if (routes.includes("tailnet") && local?.rows.length) {
          const tail = mine.filter(r => r._m.route === "tailnet");
          for (const s of sizes) {
            const at = list => cell(list.filter(r => r.workload === s.workload && r.target_prompt_tokens === s.tokens && r.cache_state === (newest(list.filter(x => x.workload === s.workload && x.target_prompt_tokens === s.tokens))?.cache_state)));
            const l = at(local.rows), t = at(tail);
            if (l && t) routesCompared.push({ ...s, local: l, tailnet: t, localFrom: local.from, tailnetFrom: tail[0]._m.from });
          }
        }
        models.push({ model, routes, caches, views, coldWarm, routesCompared, measurements: mine.length });
      }
      out.push({ mac, chip: spec.chip, memory_gb: spec.memory_gb, models: models.sort((a, b) => b.measurements - a.measurements) });
    }
    return out.sort((a, b) => a.mac.localeCompare(b.mac));
  }

  const rate = n => !positive(n) ? "—" : n >= 100 ? `${Math.round(n).toLocaleString("en-US")} tok/s` : `${n.toFixed(1)} tok/s`;
  const wait = ms => !positive(ms) ? "—" : ms < 950 ? `${Math.round(ms)} ms` : ms < 59500 ? `${(ms / 1000).toFixed(1)} s` : `${Math.floor(ms / 60000)} min ${Math.round(ms % 60000 / 1000)} s`;
  const sizeLabel = s => `${s.tokens.toLocaleString("en-US")} tokens · ${s.workload}`;
  const slug = text => String(text).replace(/[^a-z0-9]+/gi, "-");

  // One measured value with its Consider estimate beside it, and a bar scaled to the card's largest value.
  function metric(label, measured, est, max, format) {
    const value = measured?.tok_s ?? measured?.ms ?? null, guess = est?.tok_s ?? est?.ms ?? null;
    const width = positive(value) && positive(max) ? Math.max(3, Math.min(100, value / max * 100)) : 0;
    return `<div class="sl-metric"><dt>${label}</dt>
      <dd class="sl-val">${positive(value) ? `<b>${format(value)}</b>` : "not measured"}</dd>
      <dd class="sl-est"><small>Consider</small> ${positive(guess) ? `<b>${format(guess)}</b>` : "no estimate"}</dd>
      <dd class="sl-bar" aria-hidden="true"><i style="width:${width}%"></i></dd></div>`;
  }
  // Where the figures came from, said once per prompt size instead of under every number.
  function notes(s) {
    const out = [];
    if (s.reading?.from === "writing probe") out.push("Reading speed is the writing probe's figure for the same prompt.");
    if (s.first?.from === "one-token reply") out.push("First word is the whole one-token reply.");
    const bases = [["reading", s.estimate.reading], ["writing", s.estimate.writing]].filter(([, e]) => e?.basis);
    if (bases.length === 2 && bases[0][1].basis === bases[1][1].basis) out.push(`Consider: ${bases[0][1].basis}.`);
    else for (const [name, e] of bases) out.push(`Consider ${name}: ${e.basis}.`);
    return out.length ? `<p class="sl-notes">${out.map(esc).join(" ")}</p>` : "";
  }
  function sizeBlock(s, maxes, shared = "") {
    if (s.problem) return `<section class="sl-size"><h4>${sizeLabel(s)}</h4><p class="sl-problem">${s.problem.kind === "fit" ? "Did not fit" : "Run failed"}: ${esc(s.problem.text)}</p></section>`;
    return `<section class="sl-size"><h4>${sizeLabel(s)}</h4><dl>
      ${metric("Reading", s.reading, s.estimate.reading, maxes.reading, rate)}
      ${metric("Writing", s.writing, s.estimate.writing, maxes.writing, rate)}
      ${metric("First word", s.first, s.estimate.first, maxes.first, wait)}</dl>${notes(s) === shared ? "" : notes(s)}</section>`;
  }
  const pair = (label, a, b, format, key) => `<div class="sl-pair"><dt>${label}</dt><dd>${format(a?.[key]?.tok_s ?? a?.[key]?.ms)}</dd><dd>${format(b?.[key]?.tok_s ?? b?.[key]?.ms)}</dd></div>`;
  function compare(title, note, heads, list, a, b) {
    if (!list.length) return "";
    return `<details class="sl-compare"><summary>${title}</summary><p class="sub">${note}</p>${list.map(s => `<section class="sl-size"><h4>${sizeLabel(s)}</h4>
      <dl class="sl-pairs"><div class="sl-pair sl-heads"><dt></dt><dd>${heads[0]}</dd><dd>${heads[1]}</dd></div>
      ${pair("Reading", s[a], s[b], rate, "reading")}${pair("Writing", s[a], s[b], rate, "writing")}${pair("First word", s[a], s[b], wait, "first")}</dl>
      ${[s[a], s[b]].map((c, i) => c.problem ? `<p class="sl-problem">${heads[i]}: ${c.problem.kind === "fit" ? "did not fit" : "failed"}: ${esc(c.problem.text)}</p>` : "").join("")}</section>`).join("")}</details>`;
  }
  const chips = (label, attr, values, selected) => values.length < 2 ? "" : `<div class="phone-chips" role="group" aria-label="${label}">${values.map(([value, text]) => `<button ${attr}="${esc(value)}" aria-pressed="${value === selected}">${esc(text)}</button>`).join("")}</div>`;

  // state: { [mac]: { model, route, cache } } — what each card is showing.
  function cardHtml(mac, state = {}) {
    const chosen = state[mac.mac] || {};
    const model = mac.models.find(m => m.model === chosen.model) || mac.models[0];
    const route = model.routes.includes(chosen.route) ? chosen.route : model.routes.includes("local") ? "local" : model.routes[0];
    const cacheList = model.caches[route];
    const cache = cacheList.includes(chosen.cache) ? chosen.cache : cacheList[0];
    const sizes = model.views[`${route}|${cache}`] || [];
    const top = key => Math.max(0, ...sizes.map(s => s[key]?.tok_s ?? s[key]?.ms ?? 0));
    const maxes = { reading: top("reading"), writing: top("writing"), first: top("first") };
    const tailnetFrom = model.routesCompared[0]?.tailnetFrom;
    // A note every measured size shares is said once, above them.
    const measured = sizes.filter(s => !s.problem).map(notes);
    const shared = measured.length > 1 && measured.every(n => n === measured[0]) ? measured[0] : "";
    return `<article class="card sl-card" data-mac="${esc(mac.mac)}" id="sl-${slug(mac.mac)}">
      <h3>${esc(mac.mac)}</h3><p class="sub">${esc(mac.chip || "Chip not recorded")}${mac.memory_gb ? ` · ${mac.memory_gb} GB` : ""} · ${model.measurements} measurements</p>
      ${chips("Model", "data-sl-model", mac.models.map(m => [m.model, m.model]), model.model)}
      ${mac.models.length < 2 ? `<p class="sl-model">${esc(model.model)}</p>` : ""}
      ${chips("Where it was measured", "data-sl-route", model.routes.map(r => [r, r === "local" ? "On this Mac" : "Over Tailnet"]), route)}
      ${model.routes.length < 2 && route === "tailnet" ? `<p class="sub">Measured over Tailnet${tailnetFrom ? ` from ${esc(tailnetFrom)}` : ""}.</p>` : ""}
      ${chips("Cache", "data-sl-cache", cacheList.map(c => [c, CACHE_LABEL[c] || c]), cache)}
      ${shared}${sizes.map(s => sizeBlock(s, maxes, shared)).join("") || '<p class="sub">No measurements for this choice.</p>'}
      ${compare("Cold vs warm cache", "First use is not confirmed cold: nothing is evicted before it. Each line is the same prompt, first use then the warm repeat.", ["First use", "Warm"], model.coldWarm, "cold", "warm")}
      ${compare("Local vs Tailnet", model.routesCompared.length && model.routesCompared[0].localFrom !== mac.mac ? `Local figures are the runs filed under ${esc(model.routesCompared[0].localFrom)}. Tailnet adds the trip from ${esc(tailnetFrom || "the other Mac")}.` : `The same prompt on the Mac itself, then over Tailnet from ${esc(tailnetFrom || "another Mac")}.`, ["Local", "Tailnet"], model.routesCompared, "local", "tailnet")}
    </article>`;
  }

  function html(data, state = {}) {
    const macs = build(data?.rows || []);
    return `<h2>Speed Lab</h2>
      <p class="sub">Reading is how fast a Mac takes in the prompt. Writing is how fast it produces the reply. Each measured value has Consider's estimate beside it, worked out from the other Macs' runs.</p>
      ${macs.map(m => cardHtml(m, state)).join("") || '<p class="card">No speed runs yet. On a Mac, run <code>python3 agent/agent.py bench speed</code>.</p>'}
      <p class="sub" role="status" data-sl-count>${(data?.rows || []).length} measurements loaded${data?.has_more ? " · older ones not loaded" : ""}</p>
      ${data?.has_more ? "<button data-sl-more>Load older measurements</button>" : ""}`;
  }

  // Every page the API has, up to MAX_PAGES. Read-only.
  async function load(call, before = null) {
    let rows = [], cursor = before, more = false;
    for (let page = 0; page < MAX_PAGES; page++) {
      const result = await call(`/api/bench/speed?limit=${PAGE}${cursor ? `&before=${cursor}` : ""}`);
      rows = rows.concat(result.rows || []);
      more = !!result.has_more; cursor = result.next_before;
      if (!more) break;
    }
    return { rows, has_more: more, next_before: more ? cursor : null };
  }

  // Draw into the phone panel. current() says whether this view is still the one on screen.
  async function mount(panel, call, current = () => true) {
    const state = {};
    let data = await load(call);
    if (!current()) return;
    const draw = () => {
      panel.innerHTML = html(data, state);
      const set = (attr, key) => panel.querySelectorAll(`[${attr}]`).forEach(button => button.onclick = () => {
        const mac = button.closest("[data-mac]").dataset.mac;
        state[mac] = { ...(state[mac] || {}), [key]: button.getAttribute(attr) };
        draw();
        panel.querySelector(`#sl-${slug(mac)}`)?.scrollIntoView({ block: "nearest" });
      });
      set("data-sl-model", "model"); set("data-sl-route", "route"); set("data-sl-cache", "cache");
      const moreButton = panel.querySelector("[data-sl-more]");
      if (moreButton) moreButton.onclick = async () => {
        moreButton.disabled = true;
        try {
          const older = await load(call, data.next_before);
          if (!current()) return;
          const seen = new Set(data.rows.map(r => r.uid));
          data = { rows: data.rows.concat(older.rows.filter(r => !seen.has(r.uid))), has_more: older.has_more, next_before: older.next_before };
          draw();
        } catch (error) { moreButton.disabled = false; panel.querySelector("[data-sl-count]").textContent = error.message; }
      };
    };
    draw();
  }

  globalThis.PhoneSpeed = { parseMachine, build, html, load, mount };
})();
