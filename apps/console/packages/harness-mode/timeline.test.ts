import { test } from "node:test";
import assert from "node:assert/strict";
import {
  EMPTY_CHAT,
  type ChatState,
  type ProductEvent,
  type HistoryItem,
} from "./contracts";
import { applyEvent, mergeHistory } from "./presentation";
import { timelineRows } from "./timeline";

function project(state: ChatState) {
  return timelineRows(state).map((row) =>
    row.kind === "message"
      ? { kind: row.kind, id: row.message.id, text: row.message.text }
      : row.kind === "incident"
        ? { kind: row.kind, ids: [row.activity.id] }
        : { kind: row.kind, ids: row.activities.map((a) => a.id) },
  );
}
function stream() {
  let state: ChatState = { ...EMPTY_CHAT };
  const push = (
    sequence: number,
    type: string,
    payload: Record<string, unknown>,
    task = "task-a",
  ) => {
    const event: ProductEvent = {
      sequence,
      type,
      payload,
      task_id: task,
      session_id: "session-a",
      created_at: sequence,
    };
    state = applyEvent(state, event);
    return state;
  };
  return { push, get: () => state };
}

test("server greeting is visible immediately and survives native streaming and replay", () => {
  const s = stream();
  s.push(1, "user.message", { message_id: "user", text: "Question" });
  const greeting = {
    message_id: "welcome:session-a",
    channel: "commentary",
    source: "harness",
    complete: true,
    text: "🔧 **Data Explorer v0.8.0 — Bonjour !**",
  };
  s.push(2, "assistant.message", greeting);
  assert.equal(project(s.get())[1]?.text, greeting.text);
  assert.equal(s.get().messages[1]?.complete, true);
  s.push(3, "assistant.delta", {
    message_id: "native-first-message",
    channel: "commentary",
    text: "Je consulte",
  });
  assert.equal(s.get().messages[2]?.complete, false);
  assert.equal(s.get().messages[2]?.text, "Je consulte");
  s.push(2, "assistant.message", greeting);
  s.push(4, "assistant.delta", {
    message_id: "native-first-message",
    channel: "commentary",
    text: " les sources.",
  });
  assert.deepEqual(project(s.get()), [
    { kind: "message", id: "user", text: "Question" },
    { kind: "message", id: greeting.message_id, text: greeting.text },
    {
      kind: "message",
      id: "native-first-message",
      text: "Je consulte les sources.",
    },
  ]);
});

test("commentary is visible live and freezes local call counts across message boundaries", () => {
  const s = stream();
  s.push(1, "user.message", { message_id: "user", text: "Question" });
  s.push(2, "assistant.delta", {
    message_id: "welcome",
    channel: "commentary",
    text: "🔧 Data Explorer — Bonjour !",
  });
  assert.equal(project(s.get())[1]?.text, "🔧 Data Explorer — Bonjour !");
  for (let n = 0; n < 2; n++)
    s.push(3 + n, "tool.started", {
      activity_id: `before-${n}`,
      group_id: "whole-turn",
      name: "lineage",
    });
  s.push(5, "assistant.delta", {
    message_id: "progress",
    channel: "commentary",
    text: "Bronze vérifié. ",
  });
  s.push(6, "assistant.delta", {
    message_id: "progress",
    channel: "commentary",
    text: "Je poursuis vers Gold.",
  });
  const before = timelineRows(s.get())[2]!;
  assert.equal(before.kind, "work");
  assert.deepEqual(
    before.kind === "work" && before.activities.map((a) => a.id),
    ["before-0", "before-1"],
  );
  for (let n = 0; n < 3; n++)
    s.push(7 + n, "tool.started", {
      activity_id: `after-${n}`,
      group_id: "whole-turn",
      name: "lineage",
    });
  s.push(10, "assistant.delta", {
    message_id: "final",
    channel: "final",
    text: "Résultat complet.",
  });
  // A completion received after the next group retains its original location.
  s.push(11, "tool.completed", {
    activity_id: "before-0",
    name: "lineage",
    status: "completed",
  });
  // Closing a commentary message later cannot move it below the tools it led.
  s.push(12, "assistant.message", {
    message_id: "welcome",
    channel: "commentary",
    text: "🔧 Data Explorer — Bonjour !",
    complete: true,
  });
  assert.deepEqual(project(s.get()), [
    { kind: "message", id: "user", text: "Question" },
    { kind: "message", id: "welcome", text: "🔧 Data Explorer — Bonjour !" },
    { kind: "work", ids: ["before-0", "before-1"] },
    {
      kind: "message",
      id: "progress",
      text: "Bronze vérifié. Je poursuis vers Gold.",
    },
    { kind: "work", ids: ["after-0", "after-1", "after-2"] },
    { kind: "message", id: "final", text: "Résultat complet." },
  ]);
  assert.equal(timelineRows(s.get())[2]?.id, before.id);
});

test("paginated and unordered history yields the same separated groups as the live stream", () => {
  const s = stream();
  s.push(1, "user.message", { message_id: "user", text: "Question" });
  s.push(2, "tool.started", { activity_id: "first", name: "schema" });
  s.push(3, "assistant.message", {
    message_id: "progress",
    channel: "commentary",
    text: "Premier contrôle terminé.",
  });
  s.push(4, "tool.started", { activity_id: "second", name: "lineage" });
  s.push(5, "assistant.final", {
    message_id: "final",
    channel: "final",
    text: "Résultat.",
  });
  const live = s.get();
  const items: HistoryItem[] = [
    ...live.messages.map((m) => ({
      ...m,
      kind: "message" as const,
      task_id: m.taskId,
    })),
    ...live.activities.map((a) => ({ ...a, kind: "activity" as const })),
  ];
  let history = mergeHistory(
    { ...EMPTY_CHAT },
    {
      presentation_version: 2,
      snapshot_sequence: 5,
      items: items.filter((i) => (i.first_sequence ?? 0) >= 3).reverse(),
      has_more: true,
      next_cursor: "older",
    },
  );
  history = mergeHistory(history, {
    presentation_version: 2,
    snapshot_sequence: 5,
    items: items.filter((i) => (i.first_sequence ?? 0) < 3).reverse(),
    has_more: false,
    next_cursor: null,
  });
  assert.deepEqual(project(history), project(live));
  assert.deepEqual(
    timelineRows(history).map((row) => row.kind),
    ["message", "work", "message", "work", "message"],
  );
});

test("groups cannot merge across tasks or other groups and input order is not mutated", () => {
  const s = stream();
  s.push(1, "tool.started", { activity_id: "one", group_id: "shared" });
  s.push(2, "tool.started", { activity_id: "two", group_id: "other" });
  s.push(3, "tool.started", { activity_id: "three", group_id: "shared" });
  s.push(
    4,
    "tool.started",
    { activity_id: "four", group_id: "shared" },
    "task-b",
  );
  const state = s.get();
  const before = JSON.stringify(state);
  assert.deepEqual(project(state), [
    { kind: "work", ids: ["one"] },
    { kind: "work", ids: ["two"] },
    { kind: "work", ids: ["three"] },
    { kind: "work", ids: ["four"] },
  ]);
  assert.equal(JSON.stringify(state), before);
});

test("unavailable or oversized messages remain boundaries and final replacement retains its place", () => {
  const s = stream();
  s.push(1, "tool.started", { activity_id: "before", group_id: "turn" });
  s.push(2, "assistant.delta", {
    message_id: "middle",
    channel: "commentary",
    text: "Lecture intermédiaire.",
  });
  s.push(3, "tool.started", { activity_id: "after", group_id: "turn" });
  for (const content_state of ["too_large", "unavailable"] as const) {
    const state = {
      ...s.get(),
      messages: s.get().messages.map((message) => ({
        ...message,
        text: "",
        content_state,
      })),
    };
    assert.deepEqual(
      timelineRows(state).map((row) => row.kind),
      ["work", "message", "work"],
    );
  }
  const before = timelineRows(s.get())[1]!;
  s.push(4, "assistant.final", {
    message_id: "middle",
    channel: "final",
    text: "Contenu définitif.",
  });
  const rows = timelineRows(s.get());
  assert.deepEqual(
    rows.map((row) => row.kind),
    ["work", "message", "work"],
  );
  assert.equal(rows[1]?.id, before.id);
  assert.equal(rows[1]?.sequence, 2);
  assert.equal(rows[1]?.kind === "message" && rows[1].message.channel, "final");
});

test("pre-admission refusals survive replay as incidents without inflating operation groups", () => {
  const s = stream();
  s.push(1, "user.message", {
    message_id: "user",
    text: "Vérifie cette relation",
  });
  s.push(2, "tool.started", {
    activity_id: "first",
    group_id: "turn",
    name: "schema",
  });
  s.push(3, "tool.completed", {
    activity_id: "refusal",
    group_id: "turn",
    name: "harness_capabilities",
    status: "failed",
    counts_as_operation: false,
    admission_refused: true,
    handler_executed: false,
    code: "context_result_budget_exceeded",
  });
  s.push(4, "tool.completed", {
    activity_id: "internal",
    group_id: "turn",
    status: "completed",
    counts_as_operation: false,
  });
  s.push(5, "tool.started", {
    activity_id: "second",
    group_id: "turn",
    name: "lineage",
  });
  s.push(6, "assistant.final", {
    message_id: "final",
    text: "Contrôle partiel.",
  });
  assert.deepEqual(project(s.get()), [
    { kind: "message", id: "user", text: "Vérifie cette relation" },
    { kind: "work", ids: ["first"] },
    { kind: "incident", ids: ["refusal"] },
    { kind: "work", ids: ["second"] },
    { kind: "message", id: "final", text: "Contrôle partiel." },
  ]);
  const history = mergeHistory(
    { ...EMPTY_CHAT },
    {
      presentation_version: 2,
      snapshot_sequence: 6,
      has_more: false,
      next_cursor: null,
      items: [
        ...s
          .get()
          .messages.map((m) => ({
            ...m,
            kind: "message" as const,
            task_id: m.taskId,
          })),
        ...s.get().activities.map((a) => ({ ...a, kind: "activity" as const })),
      ],
    },
  );
  assert.deepEqual(project(history), project(s.get()));
  assert.equal(
    timelineRows(history)
      .filter((row) => row.kind === "work")
      .reduce(
        (count, row) =>
          count + (row.kind === "work" ? row.activities.length : 0),
        0,
      ),
    2,
  );
});

test("failed non-executed admission events do not require a duplicated status field", () => {
  const s = stream();
  s.push(1, "tool.failed", {
    activity_id: "blocked",
    counts_as_operation: false,
    admission_refused: true,
    handler_executed: false,
  });
  assert.deepEqual(project(s.get()), [{ kind: "incident", ids: ["blocked"] }]);
});
