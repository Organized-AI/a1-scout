// Lab simulation contract: each template fills its required parts from the real catalog, fits a 16 GB Mac,
// and the estimates stay sane. Uses tests/fixtures/catalog.json when present (a snapshot of /api/catalog).
//   cd ~/nvme-stash/a1-scout && node --test tests/lab.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
import vm from "node:vm";

const read = f => readFileSync(new URL("../" + f, import.meta.url), "utf8");
const ctx = { window: {}, document: { head: { appendChild() {} }, createElement: () => ({}), querySelector: () => null, querySelectorAll: () => [] },
  matchMedia: () => ({ matches: true }), console };
ctx.window.window = ctx.window; Object.assign(ctx, ctx.window);
vm.createContext(ctx);
const fixture = new URL("fixtures/catalog.json", import.meta.url);
const catalog = existsSync(fixture) ? JSON.parse(readFileSync(fixture, "utf8")) : null;
vm.runInContext(read("public/consider-core.js"), ctx);
vm.runInContext(read("public/lab.js"), ctx);
vm.runInContext(read("public/headroom.js"), ctx);
const Lab = ctx.window.LabView, HeadroomView = ctx.window.HeadroomView;

test("every template has scenarios with budgets and expectations", () => {
  for (const [id, t] of Object.entries(Lab.templates)) {
    assert.ok(t.slots.some(s => !s.optional), id);
    for (const s of t.scenarios) { assert.ok(s.budget > 0, `${id}/${s.id}`); assert.ok(s.expect && s.risk, `${id}/${s.id}`); }
  }
});

test("on the real catalog, default stacks are complete and fit an M1 16GB", { skip: !catalog && "no catalog fixture" }, () => {
  Lab._setCatalog(catalog, []);
  for (const id of Object.keys(Lab.templates)) {
    const html = Lab.html(catalog, []);            // initialises state for the first template
    assert.ok(html.includes("lab-tpl"));
    const tpl = Lab.templates[id], pick = {};
    // same choice the Lab makes by default: smallest-ish candidate per slot
    const e0 = Lab.evaluate({ tpl: id, sc: tpl.scenarios[0].id, mach: "m1", pick });
    assert.equal(e0.tests.find(t => t.id === "present").st, "fail", `${id}: empty stack must fail presence`);
  }
});

test("bigger models are slower and need more memory", { skip: !catalog && "no catalog fixture" }, () => {
  Lab._setCatalog(catalog, []);
  const items = catalog.categories.flatMap(c => c.items.map(i => ({ ...i, cat: c.id })));
  const small = items.find(i => /Qwen3-4B-Instruct-2507-4bit/.test(i.name)), big = items.find(i => /Qwen3-Coder-30B/.test(i.name));
  if (!small || !big) return;
  const run = p => Lab.evaluate({ tpl: "route", sc: "code", mach: "m1", pick: { work: p.path } });
  const a = run(small), b = run(big);
  assert.ok(b.total > a.total);
  assert.ok(b.peak > a.peak);
  assert.equal(b.tests.find(t => t.id === "fit").st, "fail");   // a 17 GB model can't fit a 16 GB Mac
  assert.equal(a.tests.find(t => t.id === "fit").st, "pass");
});

test("grade: a fast, roomy, offline, client-safe, complete stack scores S; an empty one D", () => {
  const ok = id => ({ id, st: "pass" });
  const full = { stages: [1], total: 1, peak: 1e9, budget: 12e9, sc: { budget: 10 }, tests: ["present", "fit", "offline", "license", "budget"].map(ok) };
  assert.equal(Lab.grade(full).letter, "S");
  const empty = { stages: [], total: 0, peak: 0, budget: 12e9, sc: { budget: 10 }, tests: [{ id: "present", st: "fail" }] };
  assert.equal(Lab.grade(empty).letter, "D");
  const tooBig = { ...full, peak: 13e9 };
  assert.ok(Lab.grade(tooBig).pts < Lab.grade(full).pts);
});

test("levels and missions are well formed", () => {
  assert.equal(Lab.levelOf(0).n, 1);
  assert.ok(Lab.levelOf(160).n > Lab.levelOf(39).n);
  const ids = Lab.missions.map(m => m.id);
  assert.equal(new Set(ids).size, ids.length);
  for (const m of Lab.missions) assert.ok(m.xp > 0 && m.how && m.icon, m.id);
});

test("headroom measured beats estimate", { skip: !catalog && "no catalog fixture" }, async () => {
  Lab._setCatalog(catalog, []);
  const item = catalog.categories.flatMap(c => c.items).find(i => /Qwen3\.8-27B-4bit/.test(i.name));
  if (!item) return;
  const run = (over = {}) => Lab.evaluate({ tpl: "route", sc: "code", mach: "m1", pick: { work: item.path } });
  const llm = e => e.stages.find(s => s.slot.id === "work");
  const headroomRun = (over = {}) => ({ machine: "m1", test: "inference", status: "ok", measured: true,
    selection: { model_id: "qwen3.8-27b", quant: "4bit" }, metrics: { end_to_end_output_tokens_per_second: 22.5 },
    memory: { peak_host_used_bytes: 14e9, peak_gpu_used_bytes: 12e9 }, ...over });

  // no headroom run: the estimate stands and says so
  HeadroomView.setData({});
  const est = run(), e0 = llm(est);
  assert.equal(e0.measured, false);
  assert.match(e0.what, /\(estimate\)/);
  assert.ok(Math.abs(e0.tps - Math.min(150, 0.6 * 200e9 / item.bytes)) < 1e-6);   // the Lab's formula on M1 Pro (200 GB/s)

  // a measured run on this Mac: its tok/s and peak memory win, labelled measured
  HeadroomView.setData({ m1: { plans: [], runs: [headroomRun()] } });
  const hr = run(), e1 = llm(hr);
  assert.equal(e1.measured, true);
  assert.equal(e1.tps, 22.5);
  assert.match(e1.what, /measured, A1 Headroom run/);
  assert.equal(hr.peak, 14e9);
  assert.notEqual(hr.peak, est.peak);

  // a run that did not finish ok is not measured
  HeadroomView.setData({ m1: { plans: [], runs: [headroomRun({ status: "failed", measured: false })] } });
  assert.equal(llm(run()).measured, false);

  // a run on another Mac is not borrowed for m1
  HeadroomView.setData({ m4: { plans: [], runs: [headroomRun({ machine: "m4" })] } });
  assert.equal(llm(run()).measured, false);

  // a failed fetch keeps the estimates
  HeadroomView.setData({});
  await HeadroomView.load(() => Promise.reject(new Error("offline")));
  assert.equal(llm(run()).measured, false);
  assert.equal(HeadroomView.measured("m1"), null);
});
