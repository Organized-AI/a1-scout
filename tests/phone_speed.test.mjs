// Speed Lab on the phone (public/m/speed.js): the model behind the cards, in a VM. No browser, server or model.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const plain = x => JSON.parse(JSON.stringify(x));
const read = f => readFileSync(new URL("../" + f, import.meta.url), "utf8");
function load() {
  const context = { console };
  context.globalThis = context;
  vm.createContext(context);
  for (const f of ["public/speed-core.js", "public/m/speed.js"]) vm.runInContext(read(f), context);
  return context.PhoneSpeed;
}
let id = 0;
const row = (over = {}) => ({ id: ++id, uid: "u" + id, suite: "speed", machine: "m1", model: "Qwen3-4B-4bit", bank: "bank1", tokenizer: "Qwen3", precision: "q4",
  target: "omlx", engine_version: null, phase: "prefill", workload: "agent", task_id: "t", target_prompt_tokens: 1000, prompt_tokens: 1008, reply_tokens: 1,
  max_tokens: 1, prompt_tok_s: null, write_tok_s: null, ttft_ms: null, latency_ms: null, fit: true, reason: null, error: null, cache_state: "not_applicable",
  probes: { probe_scope: "local-machine", chip: "M1 Pro", memory_bytes: 16 * 2 ** 30 }, ...over });
const decode = (over = {}) => row({ phase: "decode", max_tokens: 256, reply_tokens: 256, ...over });
const TAIL = "m4_jordans-mac-mini_via_Tailnet_from_m1";

test("a Tailnet label names the Mac and the Mac it was measured from, with spaces or underscores", () => {
  const S = load();
  assert.deepEqual({ ...S.parseMachine("m4 jordans-mac-mini via Tailnet from m1") }, { id: "m4 jordans-mac-mini via Tailnet from m1", mac: "m4 jordans-mac-mini", route: "tailnet", from: "m1" });
  assert.deepEqual({ ...S.parseMachine(TAIL) }, { id: TAIL, mac: "m4 jordans-mac-mini", route: "tailnet", from: "m1" });
  assert.deepEqual({ ...S.parseMachine("m1") }, { id: "m1", mac: "m1", route: "local", from: null });
});

test("one card per Mac; prompt sizes run down the card smallest first", () => {
  const S = load();
  const macs = S.build([
    decode({ target_prompt_tokens: 8000, prompt_tok_s: 300, write_tok_s: 25, ttft_ms: 26000 }),
    decode({ target_prompt_tokens: 1000, prompt_tok_s: 380, write_tok_s: 40, ttft_ms: 2600 }),
    row({ target_prompt_tokens: 1000, latency_ms: 2750 }),
    decode({ workload: "chat", target_prompt_tokens: 500, prompt_tok_s: 360, write_tok_s: 41, ttft_ms: 1400 }),
    decode({ machine: "m4", target_prompt_tokens: 1000, prompt_tok_s: 500, write_tok_s: 30, ttft_ms: 2000, probes: { probe_scope: "local-machine", chip: "M4" } }),
  ]);
  assert.deepEqual(plain(macs.map(m => [m.mac, m.chip, m.memory_gb])), [["m1", "M1 Pro", 16], ["m4", "M4", 16]]);
  const sizes = macs[0].models[0].views["local|not_applicable"];
  assert.deepEqual(plain(sizes.map(s => [s.workload, s.tokens])), [["chat", 500], ["agent", 1000], ["agent", 8000]]);
  const k = sizes[1];
  assert.equal(k.reading.tok_s, 380);
  assert.equal(k.reading.from, "writing probe", "the reading probe had no speed of its own, so the writing probe's figure is used and named");
  assert.equal(k.writing.tok_s, 40);
  assert.deepEqual([k.first.ms, k.first.from], [2600, "writing probe"]);
});

test("the wait for the first word falls back to the one-token reply when there is no writing probe", () => {
  const S = load();
  const [mac] = S.build([row({ latency_ms: 2750 })]);
  const s = mac.models[0].views["local|not_applicable"][0];
  assert.deepEqual([s.first.ms, s.first.from, s.reading, s.writing], [2750, "one-token reply", null, null]);
});

test("Consider's estimate comes from the other Macs' runs, never from the Mac's own measurement", () => {
  const S = load();
  const own = [decode({ prompt_tok_s: 380, write_tok_s: 40, ttft_ms: 2600 })];
  // Alone, there is nothing to estimate from: handing back 40 tok/s would be the measurement, not a prediction.
  const alone = S.build(own)[0].models[0].views["local|not_applicable"][0];
  assert.equal(alone.estimate.writing.tok_s, null);
  assert.match(alone.estimate.writing.basis, /no other Mac has a matching run/);
  // With an M4 run of the same model, bank, tokenizer, target and cache state, writing scales by memory bandwidth (200 / 120).
  const m4 = decode({ machine: "m4", write_tok_s: 30, prompt_tok_s: 500, ttft_ms: 2000, probes: { probe_scope: "local-machine", chip: "M4" } });
  const withPeer = S.build([...own, m4]).find(m => m.mac === "m1").models[0].views["local|not_applicable"][0];
  assert.equal(withPeer.estimate.writing.tok_s, 50);
  assert.match(withPeer.estimate.writing.basis, /memory-bandwidth ratio, from m4/);
  // Reading needs comparable compute, which Apple does not publish, so it stays unknown and says why.
  assert.equal(withPeer.estimate.reading.tok_s, null);
  assert.equal(withPeer.estimate.first.ms, null);
});

test("a run that did not record its tokenizer gets no estimate, and says so", () => {
  const S = load();
  const [mac] = S.build([decode({ tokenizer: "unknown", prompt_tok_s: 380, write_tok_s: 40, ttft_ms: 2600 })]);
  assert.match(mac.models[0].views["local|not_applicable"][0].estimate.reading.basis, /did not record its tokenizer/);
});

test("a refused or failed run shows its reason in place of numbers", () => {
  const S = load();
  const [mac] = S.build([
    row({ fit: false, reason: "free RAM below model weights" }),
    row({ target_prompt_tokens: 32000, fit: null, error: "HTTP 400" }),
  ]);
  const [small, big] = mac.models[0].views["local|not_applicable"];
  assert.deepEqual({ ...small.problem }, { kind: "fit", text: "free RAM below model weights" });
  assert.deepEqual({ ...big.problem }, { kind: "error", text: "HTTP 400" });
  const html = S.html({ rows: [row({ fit: false, reason: "free RAM below model weights" })] });
  assert.match(html, /Did not fit: free RAM below model weights/);
});

test("cold vs warm pairs the same prompt size; local vs Tailnet pairs the Mac with its Tailnet runs", () => {
  const S = load();
  const macs = S.build([
    decode({ cache_state: "first-use-unconfirmed", prompt_tok_s: 300, write_tok_s: 38, ttft_ms: 3300 }),
    decode({ cache_state: "warm-repeat", prompt_tok_s: 900, write_tok_s: 39, ttft_ms: 1100 }),
    decode({ machine: "m4", target: "endpoint", prompt_tok_s: 520, write_tok_s: 44, ttft_ms: 1900, probes: { probe_scope: "client", chip: "M1 Pro" } }),
    decode({ machine: TAIL, target: "endpoint", prompt_tok_s: 386, write_tok_s: 39.8, ttft_ms: 2608, probes: { probe_scope: "client", chip: "M1 Pro" } }),
  ]);
  const m1 = macs.find(m => m.mac === "m1").models[0];
  assert.deepEqual(plain(m1.caches.local), ["first-use-unconfirmed", "warm-repeat"]);
  assert.equal(m1.coldWarm.length, 1);
  assert.deepEqual([m1.coldWarm[0].cold.first.ms, m1.coldWarm[0].warm.first.ms], [3300, 1100]);
  const mini = macs.find(m => m.mac === "m4 jordans-mac-mini");
  assert.equal(mini.chip, "M4", "the chip comes from the Mac's name, not from the client that measured it over Tailnet");
  const cmp = mini.models[0].routesCompared;
  assert.equal(cmp.length, 1);
  assert.deepEqual([cmp[0].local.first.ms, cmp[0].tailnet.first.ms, cmp[0].localFrom, cmp[0].tailnetFrom], [1900, 2608, "m4", "m1"]);
});

test("the page is cards and definition lists: no table, and every choice is a button", () => {
  const S = load();
  const html = S.html({ rows: [
    decode({ cache_state: "first-use-unconfirmed", prompt_tok_s: 300, write_tok_s: 38, ttft_ms: 3300 }),
    decode({ cache_state: "warm-repeat", prompt_tok_s: 900, write_tok_s: 39, ttft_ms: 1100 }),
    decode({ model: "Qwen3-0.6B-4bit", prompt_tok_s: 2000, write_tok_s: 120, ttft_ms: 500 }),
  ], has_more: true });
  assert.doesNotMatch(html, /<table/);
  assert.match(html, /<article class="card sl-card" data-mac="m1"/);
  assert.match(html, /data-sl-model="Qwen3-0.6B-4bit"/);
  assert.match(html, /data-sl-cache="warm-repeat" aria-pressed="false">Warm</);
  assert.match(html, /Cold vs warm cache/);
  assert.match(html, /Load older measurements/);
  assert.equal(S.html({ rows: [] }).includes("No speed runs yet"), true);
});

test("loading reads only GET /api/bench/speed and follows the cursor", async () => {
  const S = load();
  const calls = [];
  const call = async (path, opts) => { calls.push([path, opts]); return calls.length === 1 ? { rows: [row()], has_more: true, next_before: 7 } : { rows: [row()], has_more: false, next_before: null }; };
  const data = await S.load(call);
  assert.deepEqual(calls, [["/api/bench/speed?limit=200", undefined], ["/api/bench/speed?limit=200&before=7", undefined]]);
  assert.equal(data.rows.length, 2);
  assert.equal(data.has_more, false);
});
