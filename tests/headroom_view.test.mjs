// Headroom dashboard: five cards per Mac, Split and Co-located side by side, RAM Scout deals, reduced motion,
// and the Bench toggle. Browser scripts run in a vm with stub globals (same pattern as lab.test.mjs).
//   cd ~/nvme-stash/a1-scout && node --test tests/headroom_view.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const read = f => readFileSync(new URL("../" + f, import.meta.url), "utf8");
// A DOM stub: with domOn, every selector matches one stable object, so wire() can attach handlers and tests can fire them.
let domOn = false;
const fakes = {};
const fake = sel => (fakes[sel] ??= { addEventListener() {}, querySelector: s => fake(s), querySelectorAll: s => [fake(s)] });
const ctx = { window: {}, console,
  document: { head: { appendChild() {} }, createElement: () => ({}),
    querySelector: sel => (domOn ? fake(sel) : null), querySelectorAll: sel => (domOn ? [fake(sel)] : []) },
  matchMedia: () => ({ matches: false }) };
ctx.window.window = ctx.window; Object.assign(ctx, ctx.window);
vm.createContext(ctx);
vm.runInContext(read("public/consider-core.js"), ctx);
vm.runInContext(read("public/bench.js"), ctx);
vm.runInContext(read("public/headroom.js"), ctx);
const { HeadroomView: HV, BenchView: BV } = ctx.window;

const plan = (machine, test, arrangement, over = {}) => ({ machine, ram_gb: 16, arrangement, test, model_id: "qwen3.8-27b",
  quant: "4bit", context_tokens: 24576, total_bytes: 1e10, status: "estimate", warnings: [], headroom_sha: "60456e74b6", created_at: "2026-11-20", ...over });
const MACS = [{ id: "m1", label: "M1 Pro 16 GB", gb: 16, bandwidth_gbs: 200 }, { id: "m4", label: "M4 16 GB", gb: 16, bandwidth_gbs: 120 }];
const cardsOf = html => html.split('<section class="hr-card').slice(1);
const cardNamed = (html, key) => cardsOf(html).find(c => c.includes(`data-card="${key}"`));
const dealOrder = html => [...html.matchAll(/data-deal="([\w-]+)"/g)].map(m => m[1]);
const dealChunk = (html, id) => html.split('<article class="hr-deal"').find(c => c.includes(`data-deal="${id}"`)) || "";

test("five cards and badges", () => {
  HV.setData({
    m1: { plans: [plan("m1", "ladder", "split"), plan("m1", "ladder", "co-located", { model_id: null, context_tokens: 0 }),
      plan("m1", "inference", "split", { context_tokens: 8192 })], runs: [] },
    m4: { plans: [], runs: [] },
  });
  const html = HV.html({ macs: MACS, deals: [] });
  const cards = cardsOf(html);
  assert.equal(cards.length, 10, "five cards for each of two Macs");
  assert.deepEqual(cards.slice(0, 5).map(c => c.match(/data-card="(\w+)"/)[1]), ["RUNG", "PACE", "CROWD", "TENANTS", "RECALL"]);
  for (const c of cards) {
    assert.equal(c.split('class="hr-badge').length - 1, 1, "exactly one badge");
    assert.match(c, /class="hr-badge [^"]*">(Measured|Estimate)</);
  }
  // Cards without a run say so, and carry the estimate note
  const crowd = cardNamed(html, "CROWD");
  assert.match(crowd, />Estimate</);
  assert.match(crowd, /not estimated yet/);
  assert.match(crowd, /planner estimate, simulated probe, not run/);
  assert.match(html, /Agent Headroom 0\.1\.0 \(unmodified, commit 60456e7\)/);
  assert.equal(html.split("Agent Headroom 0.1.0").length - 1, 1, "credit line once");
  // A measured PACE run switches that card to Measured, and drops the estimate note there
  HV.setData({ m1: { plans: [], runs: [{ machine: "m1", test: "inference", status: "ok", measured: true,
    metrics: { end_to_end_output_tokens_per_second: 21.4 }, memory: { peak_host_used_bytes: 13e9 } }] } });
  const pace = cardNamed(HV.html({ macs: [MACS[0]], deals: [] }), "PACE");
  assert.match(pace, /class="hr-badge ok">Measured</);
  assert.match(pace, /21\.4 tok\/s/);
  assert.doesNotMatch(pace, /planner estimate, simulated probe, not run/);
});

test("rung side by side", () => {
  HV.setData({ m1: { plans: [plan("m1", "ladder", "split"), plan("m1", "ladder", "co-located", { model_id: null, context_tokens: 0 })], runs: [] } });
  const rung = cardNamed(HV.html({ macs: [MACS[0]], deals: [] }), "RUNG");
  const s = rung.indexOf('data-arr="split"'), c = rung.indexOf('data-arr="co-located"');
  assert.ok(s > 0 && c > s, "Split then Co-located");
  assert.ok(rung.includes('class="hr-arrs"'), "both columns share one row");
  assert.ok(rung.includes(">Split<") && rung.includes(">Co-located<"));
  assert.ok(rung.includes("qwen3.8-27b") && rung.includes("4bit") && rung.includes("24,576 context tokens"));
  assert.ok(rung.includes("does not fit"), "co-located has no selection");
});

test("deal sort and figures", () => {
  const deal = (id, label, gb, bandwidth_gbs, d) => ({ id, label, gb, bandwidth_gbs, deal: { rank: 1, price: 0, market_median: null, item_url: null,
    place: "Shop", source: "Test", flags: [], warranty: null, value_rating: null, observed_at: null, vs_market: 0, ...d } });
  const deals = [
    deal("x16", "M1 Pro 16GB", 16, 200, { rank: 1, price: 500, market_median: 600, item_url: "https://deals.example/x16" }),
    deal("y32", "M2 Max 32GB", 32, 100, { rank: 2, price: 900, market_median: 1000, item_url: "http://deals.example/y32" }),
    deal("z64", "M1 Max 64GB", 64, null, { rank: 3, price: 1500, market_median: null, item_url: "javascript:alert(1)" }),
  ];
  HV.setReference(16.08e9);                  // Qwen3.8-27B 4-bit weights, from the catalog

  HV.sortBy("gbpd");
  let html = HV.html({ macs: [], deals });
  assert.deepEqual(dealOrder(html), ["z64", "y32", "x16"], "usable GPU GB per dollar, higher first");
  assert.match(html, /Usable GPU GB per dollar/);
  assert.match(html, /Estimated tok\/s/);

  HV.sortBy("tps");
  html = HV.html({ macs: [], deals });
  assert.deepEqual(dealOrder(html), ["x16", "y32", "z64"], "tok/s higher first; no speed estimate last");

  const x = dealChunk(html, "x16"), y = dealChunk(html, "y32"), z = dealChunk(html, "z64");
  assert.match(x, />\$500</);
  assert.match(x, /17% under market median/);                   // 1 - 500/600 = 16.7, rounded
  assert.match(x, /\$31\.25/);                                  // 500 / 16
  assert.match(x, /7\.5 tok\/s/);                               // 0.6 x 200 / 16.08
  assert.match(x, /href="https:\/\/deals\.example\/x16"/);
  assert.match(y, /10% under market median/);
  assert.match(y, /3\.7 tok\/s/);
  assert.doesNotMatch(y, /href=/, "http listing gets no link");
  assert.match(y, /No listing link/);
  assert.match(z, /no speed estimate/);
  assert.match(z, /no market median/);
  assert.doesNotMatch(z, /href=/, "javascript: listing gets no link");

  HV.sortBy("gbpd");                          // restore the default for later tests
});

test("reduced motion", () => {
  const calls = [];
  const tween = name => (...a) => calls.push([name, a]);
  // in the browser gsap is both window.gsap and the global the code calls
  ctx.window.gsap = ctx.gsap = { from: tween("from"), fromTo: tween("fromTo"), to: tween("to") };
  domOn = true;
  try {
    ctx.matchMedia = () => ({ matches: true });
    HV.wire(true, () => {}, null);
    assert.equal(calls.length, 0, "no tween under reduced motion");
    const final = HV.html({ macs: MACS, deals: [] });
    assert.doesNotMatch(final, /opacity:\s*0/, "final state, no hidden start styles");

    ctx.matchMedia = () => ({ matches: false });
    HV.wire(true, () => {}, null);
    assert.ok(calls.some(([name]) => name === "from"), "a tween runs without reduced motion");
  } finally {
    domOn = false; delete ctx.window.gsap; delete ctx.gsap; ctx.matchMedia = () => ({ matches: false });
  }
});

test("toggle present, default unchanged", () => {
  BV.setData({ rows: [], suites: [], machines: [], devices: [], best: {} });
  const def = BV.html({ suite: "rag-notes", embedded: true });
  assert.match(def, /data-headroom[^>]*aria-pressed="false"/);
  assert.match(def, />Headroom</);
  assert.match(def, /role="tablist" aria-label="Bench views"/);
  assert.match(def, /Leaderboard/);
  assert.match(def, /Blind battle/);
  assert.doesNotMatch(def, /hr-card/, "the default body is the Bench leaderboard, not Headroom");

  // Clicking the toggle swaps the body to Headroom; clicking again returns the default
  domOn = true;
  let renders = 0;
  const rerender = () => { renders++; };
  try {
    BV.wire(false, rerender, null);
    fake("[data-headroom]").onclick();
    assert.equal(renders, 1);
    const on = BV.html({ suite: "rag-notes", embedded: true });
    assert.match(on, /aria-pressed="true"/);
    assert.match(on, /hr-card/);
    assert.doesNotMatch(on, /role="tablist"/);

    BV.wire(false, rerender, null);
    fake("[data-headroom]").onclick();
    assert.equal(BV.html({ suite: "rag-notes", embedded: true }), def, "back to the default view");
  } finally {
    domOn = false;
  }
});
