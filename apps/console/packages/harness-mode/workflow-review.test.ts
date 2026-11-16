import { test } from "node:test";
import assert from "node:assert/strict";
import { EMPTY_CHAT, type ProductEvent } from "./contracts";
import { applyEvent } from "./presentation";
import { timelineRows } from "./timeline";
import { responseStatus } from "./stream-recovery";

const event = (
  sequence: number,
  type: string,
  payload: Record<string, unknown> = {},
  task_id = "t",
): ProductEvent => ({
  sequence,
  type,
  payload,
  task_id,
  session_id: "s",
  created_at: 1,
});
test("review status stays outside business calls and preserves commentary boundaries", () => {
  let state = applyEvent({ ...EMPTY_CHAT }, event(1, "task.started"));
  state = applyEvent(
    state,
    event(2, "tool.completed", {
      activity_id: "first",
      name: "describe_schema",
      status: "completed",
      group_id: "g",
    }),
  );
  state = applyEvent(
    state,
    event(3, "assistant.message", {
      message_id: "comment",
      channel: "commentary",
      text: "Premier constat.",
    }),
  );
  state = applyEvent(
    state,
    event(4, "workflow.review", {
      stage: "review",
      status: "running",
      pending_count: 1,
      label: "Vérification des conclusions",
      counts_as_operation: false,
    }),
  );
  assert.equal(responseStatus(state, 30000), "Vérification des conclusions");
  assert.equal(state.activities.length, 1);
  state = applyEvent(
    state,
    event(5, "assistant.review_candidate", {
      message_id: "hidden",
      channel: "final",
      text: "PRIVATE CANDIDATE",
    }),
  );
  assert.equal(state.messages.length, 1);
  state = applyEvent(
    state,
    event(6, "tool.completed", {
      activity_id: "second",
      name: "validate_join",
      status: "completed",
      group_id: "g",
    }),
  );
  state = applyEvent(
    state,
    event(7, "workflow.review", {
      stage: "finalize",
      status: "completed",
      pending_count: 0,
      label: "Vérifications terminées",
      counts_as_operation: false,
    }),
  );
  state = applyEvent(
    state,
    event(8, "assistant.final", {
      message_id: "final",
      channel: "final",
      text: "Résultat étayé.",
    }),
  );
  assert.deepEqual(
    timelineRows(state).map((row) => row.kind),
    ["work", "message", "work", "message"],
  );
  assert.equal(state.activities.length, 2);
  assert.ok(
    !state.messages.some((message) => message.text.includes("PRIVATE")),
  );
});
test("malformed or other task review states cannot replace the current status", () => {
  let state = applyEvent({ ...EMPTY_CHAT }, event(1, "task.started"));
  for (const [i, payload] of [
    {
      stage: "unknown",
      status: "running",
      pending_count: 1,
      label: "Invalid",
      counts_as_operation: false,
    },
    {
      stage: "review",
      status: "running",
      pending_count: -1,
      label: "Invalid",
      counts_as_operation: false,
    },
    {
      stage: "review",
      status: "running",
      pending_count: 1,
      label: "Invalid",
      counts_as_operation: true,
    },
  ].entries())
    state = applyEvent(state, event(i + 2, "workflow.review", payload));
  state = applyEvent(
    state,
    event(
      6,
      "workflow.review",
      {
        stage: "review",
        status: "running",
        pending_count: 1,
        label: "Old task",
        counts_as_operation: false,
      },
      "old",
    ),
  );
  assert.equal(state.workflowReview, null);
  assert.equal(state.activities.length, 0);
});
