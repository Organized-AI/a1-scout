// The session collector reports tokens.max_context: the largest prompt one model call carried, not a session total.
//   cd ~/nvme-stash/a1-scout && node --test tests/scout_connect_context.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readClaude, readCodex, observationsOf } from "../agent/scout-connect/collect.mjs";

const claudeMsg = (id, usage, ts) => JSON.stringify({ type: "assistant", timestamp: ts, sessionId: "s1",
  message: { id, model: "claude-opus-5-5", content: [{ type: "text", text: "ok" }], usage } });

test("Claude: max_context is the largest single request (new input + cache read + cache write)", () => {
  const lines = [
    claudeMsg("m1", { input_tokens: 10, output_tokens: 5, cache_read_input_tokens: 20_000, cache_creation_input_tokens: 2_000 }, "2026-12-01T10:00:00Z"),
    claudeMsg("m2", { input_tokens: 50, output_tokens: 9, cache_read_input_tokens: 90_000, cache_creation_input_tokens: 500 }, "2026-12-01T10:01:00Z"),
    // the same message id logged again repeats its usage: counted once
    claudeMsg("m2", { input_tokens: 50, output_tokens: 9, cache_read_input_tokens: 90_000, cache_creation_input_tokens: 500 }, "2026-12-01T10:01:01Z"),
  ];
  const t = observationsOf(readClaude(lines)).tokens;
  assert.equal(t.max_context, 90_550);
  assert.equal(t.input, 60);                       // session totals are unchanged
  assert.equal(t.cache_read, 110_000);
});

test("Codex: max_context comes from last_token_usage (one call), not the running total", () => {
  const ev = (last, total) => JSON.stringify({ type: "event_msg", timestamp: "2026-12-01T10:00:00Z", payload: { type: "token_count",
    info: { last_token_usage: { input_tokens: last }, total_token_usage: { input_tokens: total, cached_input_tokens: 0, output_tokens: 10, total_tokens: total + 10 } } } });
  const t = observationsOf(readCodex([ev(40_000, 40_000), ev(65_000, 105_000), ev(30_000, 135_000)])).tokens;
  assert.equal(t.max_context, 65_000);
  assert.equal(t.input, 135_000);
});

test("no per-call usage: no max_context key", () => {
  const ev = JSON.stringify({ type: "event_msg", timestamp: "2026-12-01T10:00:00Z", payload: { type: "token_count",
    info: { total_token_usage: { input_tokens: 500, cached_input_tokens: 0, output_tokens: 10, total_tokens: 510 } } } });
  assert.equal("max_context" in observationsOf(readCodex([ev])).tokens, false);
});
