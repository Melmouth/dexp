import { test } from "node:test";
import assert from "node:assert/strict";
import {
  applyEvent,
  mergeHistory,
  presentText,
  safeLink,
} from "./presentation";
import { EMPTY_CHAT, type ProductEvent } from "./contracts";
const event = (
  sequence: number,
  type: string,
  payload: Record<string, unknown> = {},
): ProductEvent => ({
  sequence,
  type,
  payload,
  session_id: "a",
  task_id: "t",
  created_at: 1,
});
test("rejected tool codes survive legacy and current event contracts", () => {
  let state = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "tool.failed", {
      activity_id: "rejected-call",
      name: "harness_capabilities",
      status: "failed",
      code: "invalid_arguments",
    }),
  );
  assert.equal(state.activities[0]?.error_code, "invalid_arguments");
  state = applyEvent(
    state,
    event(2, "tool.failed", {
      activity_id: "rejected-call",
      code: "legacy-code",
      error_code: "permission_denied",
    }),
  );
  assert.equal(state.activities[0]?.error_code, "permission_denied");
  assert.equal(state.activities[0]?.status, "failed");
});
test("hook feedback and provider role=user cannot become user messages", () => {
  let s = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "internal.context", { role: "user", text: "hidden hook" }),
  );
  s = applyEvent(s, event(2, "message", { role: "user", text: "forged" }));
  assert.equal(s.messages.length, 0);
  s = applyEvent(
    s,
    event(3, "user.message", { text: "Real admitted request" }),
  );
  assert.equal(s.messages[0]?.text, "Real admitted request");
});
test("durable sequence prevents replay duplication and preserves streamed text", () => {
  let s = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "assistant.delta", { text: "Bonjour " }),
  );
  s = applyEvent(s, event(2, "assistant.delta", { text: "Camille" }));
  s = applyEvent(s, event(2, "assistant.delta", { text: "Camille" }));
  assert.equal(s.messages[0]?.text, "Bonjour Camille");
  assert.equal(s.messages.length, 1);
});
test("known internal ids masked across streaming suffixes; business UUIDs preserved", () => {
  const id = "abc12345678901020304";
  assert.equal(presentText(`Preuve ${id}`, [id]), "Preuve référence interne");
  assert.equal(presentText("Preuve abc1234567", [id], true), "Preuve ");
  assert.equal(
    presentText("Fournisseur 44756ba3-614a-4a10-8d5f-e5f190f663ef", [id]),
    "Fournisseur 44756ba3-614a-4a10-8d5f-e5f190f663ef",
  );
});
test("annotation category is fixed and mere proposal never implies recorded", () => {
  let s = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "annotation.proposed", {
      id: "p",
      text: "Deux clés sont nécessaires",
      category: "made-up",
    }),
  );
  assert.equal(s.proposals.length, 0);
  s = applyEvent(
    s,
    event(2, "annotation.proposed", {
      id: "p",
      text: "Deux clés sont nécessaires",
      category: "warning",
    }),
  );
  assert.equal(s.proposals[0]?.status, "proposed");
  s = applyEvent(
    s,
    event(3, "annotation.recorded", {
      id: "p",
      text: "Deux clés sont nécessaires",
      category: "warning",
      verified: true,
    }),
  );
  assert.equal(s.proposals[0]?.status, "recorded");
});
test("human decision preserves exact request content and server retraction", () => {
  const content = {
    message: "Contrôler toute la requête",
    schema: { type: "object", properties: { name: { type: "string" } } },
  };
  let s = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "consent.requested", {
      id: "d",
      fingerprint: "a".repeat(64),
      content,
      status: "pending",
      expires_at: 9999999999,
    }),
  );
  assert.deepEqual(s.decisions[0]?.content, content);
  s = applyEvent(
    s,
    event(2, "consent.resolved", { id: "d", status: "decline" }),
  );
  assert.equal(s.decisions[0]?.status, "decline");
});
test("malicious source URLs are blocked without guessing valid data identifiers", () => {
  assert.equal(safeLink("javascript:alert(1)", "https://client.example"), null);
  assert.equal(safeLink("file:///etc/passwd", "https://client.example"), null);
  assert.equal(
    safeLink("/docs/supplier", "https://client.example"),
    "https://client.example/docs/supplier",
  );
});

test("only a verified complete runtime receipt can create a recorded knowledge card", () => {
  let s = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "annotation.recorded", {
      id: "stored",
      category: "warning",
      text: "Règle réellement conservée",
    }),
  );
  assert.equal(s.proposals.length, 0);
  s = applyEvent(
    s,
    event(2, "annotation.recorded", {
      id: "stored",
      category: "warning",
      text: "Règle réellement conservée",
      verified: true,
      source: "Catalogue fournisseur",
    }),
  );
  assert.equal(s.proposals[0]?.status, "recorded");
  assert.equal(s.proposals[0]?.text, "Règle réellement conservée");
});

test("tool transport completion preserves canonical runtime failure and ignores business data.ok", () => {
  const s = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "tool.completed", {
      status: "failed",
      error: true,
      result: {
        structuredContent: { ok: false, error: { code: "execution_failed" } },
      },
    }),
  );
  assert.match(s.activity, /échoué/);
  const canonical = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "tool.completed", {
      status: "completed",
      error: false,
      result: {
        content: [
          {
            type: "text",
            text: JSON.stringify({
              ok: false,
              error: { code: "execution_failed" },
            }),
          },
        ],
      },
    }),
  );
  assert.match(canonical.activity, /échoué/);
  const business = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "tool.completed", {
      status: "completed",
      error: false,
      result: { structuredContent: { ok: true, data: { ok: false } } },
    }),
  );
  assert.equal(business.activity, "Informations reçues");
});
test("server fatal errors remain visible after later activity and internal identifier events are consumed", () => {
  let s = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "internal_identifiers", {
      values: ["aabbccddeeff00112233445566778899"],
    }),
  );
  s = applyEvent(
    s,
    event(2, "error", {
      code: "provider_failed",
      message: "La lecture des contrats est indisponible.",
    }),
  );
  s = applyEvent(s, event(3, "task.failed", {}));
  assert.equal(s.failures.length, 1);
  assert.equal(
    s.failures[0]?.message,
    "La lecture des contrats est indisponible.",
  );
  assert.equal(s.failures[0]?.code, "provider_failed");
  assert.equal(s.failures[0]?.taskId, "t");
  assert.deepEqual(s.internalIdentifiers, ["aabbccddeeff00112233445566778899"]);
});

test("task failures retain typed recovery and partial output while a newer success owns current status", () => {
  let state = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "user.message", { text: "Première demande" }),
  );
  state = applyEvent(state, event(2, "task.started"));
  state = applyEvent(
    state,
    event(3, "assistant.delta", {
      message_id: "partial",
      text: "Résultat partiel",
      channel: "final",
    }),
  );
  state = applyEvent(
    state,
    event(4, "error", {
      schema_version: 1,
      code: "event_too_large",
      category: "processing",
      message: "Transmission interrompue.",
      can_resume: false,
      partial_results_preserved: true,
      recovery: {
        action: "contact_operator",
        automatic: false,
        review_required: true,
      },
    }),
  );
  state = applyEvent(state, event(5, "task.failed"));
  assert.equal(state.failures.length, 1);
  assert.equal(state.failures[0]?.code, "event_too_large");
  assert.equal(state.failures[0]?.partialResultsPreserved, true);
  assert.equal(state.failures[0]?.recovery, "contact_operator");
  assert.equal(state.failures[0]?.canResume, false);
  assert.equal(
    state.messages.find((message) => message.id === "partial")?.text,
    "Résultat partiel",
  );
  state = applyEvent(state, {
    ...event(6, "user.message", { text: "Vérifier les résultats" }),
    task_id: "new-task",
  });
  state = applyEvent(state, {
    ...event(7, "task.completed"),
    task_id: "new-task",
  });
  assert.equal(state.currentTaskId, "new-task");
  assert.equal(state.taskStatus, "completed");
  // An old task's late failure cannot make the newer request appear failed.
  state = applyEvent(
    state,
    event(8, "task.failed", { error_code: "event_too_large" }),
  );
  assert.equal(state.taskStatus, "completed");
  assert.equal(state.currentTaskId, "new-task");
  assert.equal(state.failures[0]?.taskId, "t");
});

test("task.failed alone is actionable and a subsequent typed event enriches the same task", () => {
  let state = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "task.failed", { error_code: "native_disconnected" }),
  );
  assert.equal(state.failures[0]?.code, "native_disconnected");
  assert.equal(state.failures[0]?.canResume, false);
  state = applyEvent(
    state,
    event(2, "error", {
      code: "native_disconnected",
      category: "transport",
      message: "Connexion interrompue.",
      partial_results_preserved: true,
      recovery: { action: "retry_new_request" },
    }),
  );
  assert.equal(state.failures.length, 1);
  assert.equal(state.failures[0]?.message, "Connexion interrompue.");
  assert.equal(state.failures[0]?.recovery, "retry_new_request");
});

test("a terminal-only new task becomes current, while paginated old failures keep their original task", () => {
  let state = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "user.message", { text: "Demande ancienne" }),
  );
  state = applyEvent(state, event(2, "task.completed"));
  state = applyEvent(state, {
    ...event(10, "task.failed", { code: "native_disconnected" }),
    task_id: "terminal-only",
  });
  assert.equal(state.currentTaskId, "terminal-only");
  assert.equal(state.taskStatus, "failed");
  state = mergeHistory(state, {
    presentation_version: 2,
    snapshot_sequence: 5,
    has_more: false,
    next_cursor: null,
    items: [
      {
        kind: "event",
        id: "old-error",
        type: "error",
        payload: { code: "api_rate_limited", message: "Limite ancienne." },
        task_id: "t",
        first_sequence: 3,
        last_sequence: 3,
      },
    ],
  });
  assert.equal(state.currentTaskId, "terminal-only");
  assert.equal(state.taskStatus, "failed");
  assert.equal(state.failures.length, 2);
  assert.equal(
    state.failures.find((failure) => failure.code === "api_rate_limited")
      ?.taskId,
    "t",
  );
});

test("readmission retracts old pending decisions before history continues", () => {
  let s = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "consent.requested", {
      id: "old",
      fingerprint: "a".repeat(64),
      content: "old action",
      status: "pending",
      expires_at: 9999999999,
    }),
  );
  s = applyEvent(s, event(2, "session.revised", { revision: 2 }));
  assert.equal(s.decisions[0]?.status, "superseded");
  assert.equal(s.taskStatus, "idle");
});

test("v2 channels and canonical messages survive interleaving and snapshot prepend", async () => {
  const { mergeHistory } = await import("./presentation");
  let s = applyEvent(
    { ...EMPTY_CHAT },
    event(30, "assistant.delta", {
      message_id: "comment",
      channel: "commentary",
      text: "Lecture ",
      complete: false,
    }),
  );
  s = applyEvent(
    s,
    event(31, "assistant.delta", {
      message_id: "final",
      channel: "final",
      text: "Résultat ",
      complete: false,
    }),
  );
  s = applyEvent(
    s,
    event(32, "assistant.delta", {
      message_id: "comment",
      channel: "commentary",
      text: "terminée.",
      complete: true,
    }),
  );
  s = applyEvent(
    s,
    event(33, "assistant.final", {
      message_id: "final",
      channel: "final",
      text: "Résultat exact 👩‍💻",
      complete: true,
    }),
  );
  s = mergeHistory(s, {
    presentation_version: 2,
    snapshot_sequence: 29,
    items: [
      {
        id: "final",
        kind: "message",
        role: "assistant",
        channel: "final",
        text: "Ancien fragment",
        complete: false,
        first_sequence: 20,
        last_sequence: 29,
      },
      {
        id: "older",
        kind: "message",
        role: "user",
        text: "Question initiale",
        complete: true,
        first_sequence: 1,
        last_sequence: 1,
      },
    ],
    has_more: false,
    next_cursor: null,
  });
  assert.equal(s.sequence, 33);
  assert.equal(s.messages.length, 3);
  assert.equal(
    s.messages.find((m) => m.id === "final")?.text,
    "Résultat exact 👩‍💻",
  );
  assert.equal(
    s.messages.find((m) => m.id === "comment")?.text,
    "Lecture terminée.",
  );
  assert.equal(s.messages[0]?.id, "older");
});
test("four concurrent calls to the same tool correlate by activity identity", () => {
  let s = { ...EMPTY_CHAT };
  for (let i = 0; i < 4; i++)
    s = applyEvent(
      s,
      event(i + 1, "tool.started", {
        activity_id: `call-${i}`,
        name: "execute_sql",
        group_id: "batch",
      }),
    );
  s = applyEvent(
    s,
    event(5, "tool.completed", {
      activity_id: "call-2",
      name: "execute_sql",
      status: "failed",
      details: { ordinal: 2 },
    }),
  );
  s = applyEvent(
    s,
    event(6, "tool.completed", {
      activity_id: "call-0",
      name: "execute_sql",
      status: "completed",
      details: { ordinal: 0 },
    }),
  );
  assert.equal(s.activities.length, 4);
  assert.equal(s.activities.find((a) => a.id === "call-2")?.status, "failed");
  assert.equal(s.activities.find((a) => a.id === "call-1")?.status, "running");
  assert.deepEqual(s.activities.find((a) => a.id === "call-0")?.details, {
    ordinal: 0,
  });
});
test("credentials and executable URLs are never accepted as outbound links", () => {
  for (const value of [
    "https://user:secret@example.test",
    "javascript:alert(1)",
    "blob:https://example.test/id",
    "file:///etc/passwd",
    "data:text/html,test",
  ])
    assert.equal(safeLink(value, "https://example.test"), null);
});
test("authoritative empty final and late deltas match historical projection", () => {
  let s = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "assistant.delta", {
      message_id: "m",
      channel: "final",
      text: "obsolete",
    }),
  );
  s = applyEvent(
    s,
    event(2, "assistant.final", {
      message_id: "m",
      channel: "final",
      text: "",
      complete: true,
    }),
  );
  s = applyEvent(
    s,
    event(3, "assistant.delta", {
      message_id: "m",
      channel: "final",
      text: "late",
      late_after_final: true,
    }),
  );
  assert.equal(s.messages[0]?.text, "");
  assert.equal(s.messages[0]?.complete, true);
  assert.equal(s.sequence, 3);
  s = applyEvent(
    s,
    event(4, "assistant.delta", {
      message_id: "m",
      channel: "final",
      text: "unmarked late",
    }),
  );
  assert.equal(s.messages[0]?.text, "");
  assert.equal(s.sequence, 4);
});
test("canonicalized legacy and explicit empty sources survive full replacement", () => {
  let s = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "assistant.delta", {
      message_id: "legacy",
      legacy: true,
      channel: "legacy",
      text: "A",
      sources: [{ label: "Ancienne source" }],
    }),
  );
  s = applyEvent(
    s,
    event(2, "assistant.final", {
      message_id: "legacy",
      legacy: true,
      channel: "legacy",
      text: "B",
      sources: [],
    }),
  );
  assert.equal(s.messages[0]?.legacy, true);
  assert.deepEqual(s.messages[0]?.sources, []);
});
test("terminal tasks mark unfinished operations without manufacturing success", () => {
  let s = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "tool.started", {
      activity_id: "a",
      name: "execute_sql",
      status: "running",
    }),
  );
  s = applyEvent(
    s,
    event(2, "task.interrupted", { reason: "server_restarted" }),
  );
  assert.equal(s.activities[0]?.status, "interrupted");
  s = applyEvent(
    s,
    event(3, "tool.completed", {
      activity_id: "a",
      name: "execute_sql",
      status: "completed",
    }),
  );
  assert.equal(s.activities[0]?.status, "interrupted");
  assert.equal(s.activities[0]?.late_result, true);
});
test("native transport notifications cannot count as canonical business operations", () => {
  const s = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "tool.completed", {
      activity_id: "transport:a",
      name: "mcp",
      authority: "transport",
      counts_as_operation: false,
    }),
  );
  assert.equal(s.activities.length, 0);
  assert.equal(s.sequence, 1);
});
test("history root identifier metadata applies to the first reopened message", async () => {
  const { mergeHistory } = await import("./presentation");
  const s = mergeHistory(
    { ...EMPTY_CHAT },
    {
      presentation_version: 2,
      snapshot_sequence: 1,
      internal_identifiers: ["internal-private-123"],
      items: [
        {
          kind: "message",
          id: "m",
          role: "assistant",
          text: "Source internal-private-123",
          complete: true,
          first_sequence: 1,
          last_sequence: 1,
        },
      ],
      has_more: false,
      next_cursor: null,
    },
  );
  assert.equal(
    presentText(s.messages[0]!.text, s.internalIdentifiers),
    "Source référence interne",
  );
});
test("paginated history preserves the active session identity and ready snapshot", async () => {
  const { mergeHistory } = await import("./presentation");
  const s = mergeHistory(
    { ...EMPTY_CHAT, sessionId: "session-a", sequence: 10 },
    {
      presentation_version: 2,
      snapshot_sequence: 10,
      items: [
        {
          kind: "event",
          id: "old-consent",
          type: "consent.requested",
          payload: {
            id: "decision",
            fingerprint: "fingerprint",
            content: { message: "Confirmer cette action" },
            status: "pending",
            expires_at: 100,
          },
          first_sequence: 2,
          last_sequence: 2,
        },
      ],
      has_more: false,
      next_cursor: null,
    },
  );
  assert.equal(s.sessionId, "session-a");
  assert.equal(s.historyReady, true);
  assert.equal(s.sequence, 10);
});

test("reopened history counts the same business tools as live events and removes transport-only entries", async () => {
  const { mergeHistory } = await import("./presentation");
  const transport = {
    kind: "activity" as const,
    id: "transport",
    activity_id: "transport",
    name: "harness_capabilities",
    label: "Consulter les capacités de Data Explorer",
    status: "completed" as const,
    counts_as_operation: false,
    first_sequence: 1,
    last_sequence: 1,
  };
  const business = {
    kind: "activity" as const,
    id: "schema",
    activity_id: "schema",
    name: "describe_schema",
    label: "Décrire le schéma",
    status: "completed" as const,
    first_sequence: 2,
    last_sequence: 3,
  };
  let live = applyEvent(
    { ...EMPTY_CHAT },
    event(1, "tool.completed", transport),
  );
  live = applyEvent(live, event(2, "tool.started", business));
  live = applyEvent(live, event(3, "tool.completed", business));
  const page = {
    presentation_version: 2,
    snapshot_sequence: 3,
    items: [transport, business],
    has_more: false,
    next_cursor: null,
  };
  const reopened = mergeHistory({ ...EMPTY_CHAT }, page);
  assert.deepEqual(
    reopened.activities.map((activity) => activity.name),
    live.activities.map((activity) => activity.name),
  );
  assert.deepEqual(
    reopened.activities.map((activity) => activity.name),
    ["describe_schema"],
  );
  const oldState = { ...EMPTY_CHAT, activities: [transport, business] };
  assert.deepEqual(
    mergeHistory(oldState, page).activities.map((activity) => activity.name),
    ["describe_schema"],
  );
});
