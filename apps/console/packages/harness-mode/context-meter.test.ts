import { test } from "node:test";
import assert from "node:assert/strict";
import {
  contextFromEvent,
  contextRemaining,
  preflightFromEvent,
} from "./context-meter";
import { applyEvent, mergeHistory } from "./presentation";
import { EMPTY_CHAT, type ProductEvent } from "./contracts";
const event = (
  sequence: number,
  type = "context.usage",
  values: Record<string, unknown> = {},
): ProductEvent => ({
  sequence,
  type,
  session_id: "session",
  task_id: "task",
  created_at: 10,
  payload: {
    source: "codex.native.last",
    status: "reported",
    used_tokens: 100,
    max_tokens: 1000,
    model_id: "a",
    provider_instance_id: "native",
    ...values,
  },
});
test("window capacity does not invent a compaction threshold or remaining budget", () => {
  const value = contextFromEvent(event(1))!;
  assert.equal(value.used_tokens, 100);
  assert.equal(value.max_tokens, 1000);
  assert.equal(contextRemaining(value), null);
  assert.equal(
    contextFromEvent(event(2, "context.usage", { used_tokens: 0 }))!
      .used_tokens,
    0,
  );
  assert.equal(
    contextFromEvent(event(2, "context.usage", { used_tokens: true }))!
      .used_tokens,
    null,
  );
  assert.equal(contextRemaining({ ...value, compact_at_tokens: 800 }), 700);
  assert.equal(
    contextFromEvent(
      event(3, "context.usage", {
        compact_at_tokens: 800,
        threshold_source: "guessed",
      }),
    )!.compact_at_tokens,
    null,
  );
});
test("new measurement replaces instead of adding and compaction clears stale values", () => {
  let state = applyEvent({ ...EMPTY_CHAT }, event(1));
  state = applyEvent(state, event(2, "context.usage", { used_tokens: 30 }));
  assert.equal(state.contextUsage?.used_tokens, 30);
  state = applyEvent(
    state,
    event(3, "context.compaction", { status: "compacting" }),
  );
  assert.equal(state.contextUsage?.used_tokens, null);
  assert.equal(state.contextUsage?.status, "compacting");
});
test("model change and old paginated observations cannot resurrect the previous context", () => {
  let state = applyEvent({ ...EMPTY_CHAT }, event(10));
  state = applyEvent(
    state,
    event(11, "model.selection", {
      requested: { model_id: "b", provider_instance_id: "native" },
    }),
  );
  assert.equal(state.contextUsage, null);
  state = mergeHistory(state, {
    presentation_version: 2,
    snapshot_sequence: 10,
    items: [
      {
        kind: "event",
        id: "old",
        first_sequence: 10,
        last_sequence: 10,
        type: "context.usage",
        payload: event(10).payload,
      },
    ],
    has_more: false,
    next_cursor: null,
  });
  assert.equal(state.contextUsage, null);
  state = applyEvent(
    state,
    event(12, "context.usage", { model_id: "b", used_tokens: 50 }),
  );
  assert.equal(state.contextUsage?.used_tokens, 50);
});
test("readmission invalidates last measurement without overwriting a newer live observation", () => {
  let state = applyEvent({ ...EMPTY_CHAT }, event(10));
  state = applyEvent(state, event(11, "session.revised"));
  assert.equal(state.contextUsage, null);
  state = applyEvent(state, event(12));
  state = mergeHistory(state, {
    presentation_version: 2,
    snapshot_sequence: 11,
    items: [
      {
        kind: "event",
        id: "old",
        first_sequence: 11,
        last_sequence: 11,
        type: "session.revised",
        payload: {},
      },
    ],
    has_more: false,
    next_cursor: null,
  });
  assert.equal(state.contextUsage?.used_tokens, 100);
});

const preflight = (sequence: number, values: Record<string, unknown> = {}) =>
  event(sequence, "context.preflight", {
    source: "api.preflight",
    status: "estimated",
    estimated_input_tokens: 400,
    estimate_method: "utf8-conservative-estimate:no-qualified-tokenizer",
    estimate_exact: false,
    input_limit: 800,
    removed_units: 2,
    total_units: 5,
    ...values,
  });

test("request estimates do not fabricate measured context or an automatic compaction threshold", () => {
  const value = preflightFromEvent(preflight(1))!;
  assert.equal(value.estimated_input_tokens, 400);
  assert.equal(value.estimate_exact, false);
  assert.equal(value.input_limit, 800);
  const state = applyEvent({ ...EMPTY_CHAT }, preflight(1));
  assert.equal(state.contextUsage?.status, "unavailable");
  assert.equal(state.contextUsage?.used_tokens, null);
  assert.equal(state.contextUsage?.max_tokens, null);
  assert.equal(state.contextUsage?.compact_at_tokens, null);
  assert.equal(state.contextUsage?.preflight?.max_tokens, 1000);
  assert.equal(contextRemaining(state.contextUsage), null);
});

test("a prepared request remains separate from the last provider measurement", () => {
  let state = applyEvent({ ...EMPTY_CHAT }, event(1));
  state = applyEvent(state, preflight(2));
  assert.equal(state.contextUsage?.used_tokens, 100);
  assert.equal(state.contextUsage?.preflight?.estimated_input_tokens, 400);
  state = applyEvent(state, event(3, "context.usage", { used_tokens: 450 }));
  assert.equal(state.contextUsage?.used_tokens, 450);
  assert.equal(state.contextUsage?.preflight?.estimated_input_tokens, 400);
  assert.equal(state.contextUsage?.preflight?.sequence, 2);
});

test("compaction invalidates the prior request estimate and late history cannot restore it", () => {
  let state = applyEvent({ ...EMPTY_CHAT }, preflight(5));
  state = applyEvent(
    state,
    event(6, "context.compaction", { status: "compacting" }),
  );
  assert.equal(state.contextUsage?.preflight, undefined);
  state = applyEvent(state, preflight(5));
  assert.equal(state.contextUsage?.preflight, undefined);
  state = applyEvent(state, preflight(7, { estimated_input_tokens: 90 }));
  assert.equal(state.contextUsage?.preflight?.estimated_input_tokens, 90);
});

test("model selection invalidates estimates even before a measured context exists", () => {
  let state = applyEvent({ ...EMPTY_CHAT }, preflight(5));
  state = applyEvent(
    state,
    event(6, "model.selection", {
      requested: { model_id: "b", provider_instance_id: "native" },
    }),
  );
  assert.equal(state.contextUsage, null);
  state = applyEvent(state, preflight(5));
  assert.equal(state.contextUsage, null);
  state = applyEvent(
    state,
    preflight(7, { model_id: "b", max_tokens: null, input_limit: null }),
  );
  assert.equal(state.contextUsage?.preflight?.model_id, "b");
  assert.equal(state.contextUsage?.preflight?.max_tokens, null);
});

test("invalid estimates and injected fields cannot become displayed observations", () => {
  for (const fields of [
    { source: "provider" },
    { status: "reported" },
    { estimated_input_tokens: true },
    { estimated_input_tokens: -1 },
    { estimate_exact: "true" },
    { estimate_method: "" },
    { input_limit: 1001 },
    { removed_units: 6 },
  ])
    assert.equal(preflightFromEvent(preflight(1, fields)), null);
  const value = preflightFromEvent(preflight(1, { secret: "PRIVATE" }))!;
  assert.equal(Object.hasOwn(value, "secret"), false);
  assert.equal(Object.hasOwn(value, "used_tokens"), false);
});
