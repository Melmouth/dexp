import { test } from "node:test";
import assert from "node:assert/strict";
import { EMPTY_CHAT, type ChatState, type HistoryPage } from "./contracts";
import { applyEvent, mergeHistory } from "./presentation";
import { timelineRows } from "./timeline";

function stream() {
  let state: ChatState = { ...EMPTY_CHAT };
  let sequence = 0;
  return {
    get: () => state,
    push(type: string, payload: Record<string, unknown>, task = "t") {
      state = applyEvent(state, {
        sequence: ++sequence,
        type,
        payload,
        task_id: task,
        session_id: "s",
        created_at: sequence,
      });
      return state;
    },
  };
}
const admitted = { publication_ready: true, answer_id: "answer:t" };
const snapshot = (payload: Record<string, unknown>): HistoryPage => ({
  presentation_version: 2,
  snapshot_sequence: 4,
  has_more: false,
  next_cursor: null,
  items: [
    {
      kind: "event",
      id: "candidate-task:t",
      task_id: "t",
      first_sequence: 3,
      last_sequence: 4,
      type: "assistant.candidate.message",
      payload,
    },
  ],
});

test("unreviewed provider candidates never appear as drafts, including repeated rewrites", () => {
  const s = stream();
  s.push("user.message", { message_id: "user", text: "Question" });
  s.push("assistant.message", {
    message_id: "welcome",
    channel: "commentary",
    text: "Bonjour",
  });
  for (let attempt = 0; attempt < 6; attempt++) {
    const id = `candidate:t:${attempt}`;
    s.push("assistant.candidate.delta", {
      message_id: id,
      channel: "final",
      text: "Réponse ",
    });
    s.push("assistant.candidate.message", {
      message_id: id,
      channel: "final",
      text: `Réponse ${attempt}`,
    });
    assert.deepEqual(s.get().candidates, {});
    assert.deepEqual(
      timelineRows(s.get()).map((row) => row.id),
      ["user", "welcome"],
    );
    s.push("assistant.candidate.discarded", { message_id: id });
  }
  s.push("assistant.final", {
    message_id: "message:t:5",
    channel: "final",
    text: "Conclusion vérifiée",
  });
  assert.equal(s.get().messages.length, 3);
});

test("readiness requires an explicit server flag and a task-bound answer identity", () => {
  const s = stream();
  for (const admission of [
    {},
    { publication_ready: true },
    { answer_id: "answer:t" },
    { publication_ready: "true", answer_id: "answer:t" },
    { publication_ready: true, answer_id: "answer:other" },
  ]) {
    s.push("assistant.candidate.delta", {
      ...admission,
      message_id: "candidate",
      text: "Invisible",
    });
    assert.deepEqual(s.get().candidates, {});
  }
  s.push("assistant.candidate.delta", {
    ...admitted,
    message_id: "candidate",
    text: "Texte prêt",
  });
  assert.equal(s.get().candidates?.t?.text, "Texte prêt");
  assert.equal(s.get().candidates?.t?.provisionalState, "streaming");
});

test("the one admitted answer streams immediately and keeps its row identity through publication", () => {
  const s = stream();
  s.push("user.message", { message_id: "user", text: "Question" });
  s.push("tool.started", {
    activity_id: "one",
    group_id: "g",
    name: "describe_schema",
  });
  s.push("assistant.candidate.delta", {
    message_id: "early",
    text: "Provisoire",
  });
  s.push("tool.started", {
    activity_id: "two",
    group_id: "g",
    name: "validate_join",
  });
  let rows = timelineRows(s.get());
  assert.deepEqual(
    rows.map((row) => row.kind),
    ["message", "work"],
  );
  assert.equal(rows[1]?.kind === "work" && rows[1].activities.length, 2);
  s.push("assistant.message", {
    message_id: "progress",
    channel: "commentary",
    text: "Premier contrôle effectué.",
  });
  s.push("tool.started", {
    activity_id: "three",
    group_id: "g",
    name: "km_add",
  });
  s.push("assistant.candidate.delta", {
    ...admitted,
    message_id: "candidate",
    text: "Une réponse",
  });
  rows = timelineRows(s.get());
  assert.deepEqual(
    rows.map((row) => row.kind),
    ["message", "work", "message", "work", "message"],
  );
  assert.equal(rows.at(-1)?.id, "answer:t");
  s.push("assistant.candidate.delta", {
    ...admitted,
    message_id: "candidate",
    text: " complète.",
  });
  assert.equal(s.get().candidates?.t?.text, "Une réponse complète.");
  s.push("assistant.final", {
    message_id: "final",
    channel: "final",
    text: "Une réponse complète.",
  });
  assert.equal(timelineRows(s.get()).at(-1)?.id, "answer:t");
  assert.deepEqual(s.get().candidates, {});
  assert.equal(s.get().messages.at(-1)?.provisional, undefined);
});

test("a second admitted draft cannot replace the visible composition or duplicate the final", () => {
  const s = stream();
  s.push("assistant.candidate.delta", {
    ...admitted,
    message_id: "first",
    text: "Résultat",
  });
  s.push("assistant.candidate.delta", {
    ...admitted,
    message_id: "second",
    text: "Réécriture",
  });
  assert.equal(s.get().candidates?.t?.text, "Résultat");
  s.push("assistant.final", {
    message_id: "final",
    channel: "final",
    text: "Résultat.",
  });
  s.push("assistant.candidate.delta", {
    ...admitted,
    message_id: "late",
    text: "Retour tardif",
  });
  s.push("assistant.final", {
    message_id: "duplicate",
    channel: "final",
    text: "Résultat dupliqué.",
  });
  assert.deepEqual(s.get().candidates, {});
  assert.deepEqual(
    s.get().messages.map((message) => message.text),
    ["Résultat."],
  );
});

test("provider text explicitly promoted to genuine commentary remains visible", () => {
  const s = stream();
  s.push("assistant.candidate.delta", {
    message_id: "candidate:t:a",
    text: "Je vérifie",
  });
  s.push("assistant.candidate.promoted", {
    message_id: "message:t:a",
    candidate_id: "candidate:t:a",
    channel: "commentary",
    text: "Je vérifie les sources.",
  });
  assert.deepEqual(s.get().candidates, {});
  assert.deepEqual(
    s.get().messages.map((message) => [message.text, message.channel]),
    [["Je vérifie les sources.", "commentary"]],
  );
});

test("interrupting a visible answer retains a clearly incomplete fragment without accepting it", () => {
  for (const terminal of [
    "task.failed",
    "task.interrupted",
    "task.cancelled",
    "task.completed",
  ]) {
    const s = stream();
    s.push("assistant.candidate.delta", {
      ...admitted,
      message_id: "candidate",
      text: "Fragment reçu",
    });
    s.push(terminal, {});
    assert.equal(s.get().candidates?.t?.text, "Fragment reçu");
    assert.equal(s.get().candidates?.t?.provisionalState, "interrupted");
    assert.equal(s.get().candidates?.t?.complete, false);
    s.push("assistant.candidate.delta", {
      ...admitted,
      message_id: "late",
      text: "Tardif",
    });
    assert.equal(s.get().candidates?.t?.text, "Fragment reçu");
    assert.equal(s.get().messages.length, 0);
  }
});

test("an explicit server withdrawal removes a fragment, including revoked source access", () => {
  const s = stream();
  s.push("assistant.candidate.delta", {
    ...admitted,
    message_id: "candidate",
    text: "Confidentiel",
  });
  s.push("assistant.candidate.discarded", {
    message_id: "candidate",
    reason: "permission_revoked",
  });
  s.push("assistant.candidate.delta", {
    ...admitted,
    message_id: "candidate",
    text: "Événement en retard",
  });
  assert.deepEqual(s.get().candidates, {});
});

test("terminal tasks and committed history never resurrect older previews", () => {
  const s = stream();
  s.push("assistant.candidate.delta", {
    message_id: "early",
    text: "Provisoire",
  });
  s.push("task.interrupted", {});
  s.push("assistant.candidate.delta", {
    ...admitted,
    message_id: "late",
    text: "Tardif",
  });
  assert.deepEqual(s.get().candidates, {});
  const page = snapshot({
    ...admitted,
    message_id: "candidate",
    text: "Provisoire",
  });
  assert.deepEqual(mergeHistory(s.get(), page).candidates, {});
  const finalPage: HistoryPage = {
    ...page,
    snapshot_sequence: 5,
    items: [
      {
        kind: "message",
        id: "final",
        task_id: "t",
        role: "assistant",
        channel: "final",
        text: "Confirmé",
        complete: true,
        first_sequence: 5,
        last_sequence: 5,
        answer_id: "answer:t",
      },
    ],
  };
  const committed = mergeHistory({ ...EMPTY_CHAT }, finalPage);
  assert.deepEqual(mergeHistory(committed, page).candidates, {});
  assert.equal(timelineRows(committed).at(-1)?.id, "answer:t");
});

test("reconnect restores only a server-admitted composition and keeps historical drafts private", () => {
  const s = stream();
  s.push("assistant.message", {
    message_id: "welcome",
    channel: "commentary",
    text: "Bonjour",
  });
  s.push("assistant.message", {
    message_id: "old-rejected",
    channel: "commentary",
    text: "Ancien brouillon",
  });
  s.push("assistant.candidates.reclassified", {
    message_ids: ["old-rejected"],
    status: "unreviewed",
  });
  const hidden = mergeHistory(
    s.get(),
    snapshot({ message_id: "candidate", text: "Ancien brouillon" }),
  );
  assert.deepEqual(hidden.candidates, {});
  const restored = mergeHistory(
    s.get(),
    snapshot({
      ...admitted,
      message_id: "candidate",
      text: "Réponse en rédaction",
    }),
  );
  assert.deepEqual(
    restored.messages.map((message) => message.id),
    ["welcome"],
  );
  assert.equal(restored.candidates?.t?.text, "Réponse en rédaction");
  assert.equal(timelineRows(restored).at(-1)?.id, "answer:t");
});

test("paginated history restores a server-preserved interrupted fragment after its terminal event", () => {
  const s = stream();
  s.push("task.started", {});
  for (let index = 0; index < 4; index++) s.push("tool.completed", {activity_id:`tool-${index}`,name:"profile_table"});
  s.push("task.interrupted", {});
  const page = snapshot({...admitted,message_id:"candidate",text:"Fragment conservé",interrupted:true});
  const restored = mergeHistory(s.get(),page);
  assert.equal(restored.candidates?.t?.provisionalState,"interrupted");
  assert.equal(restored.candidates?.t?.text,"Fragment conservé");
  assert.equal(restored.candidates?.t?.complete,false);
  assert.equal(restored.taskStatus,"interrupted");
  const revoked = applyEvent(restored,{sequence:7,type:"assistant.candidate.discarded",task_id:"t",session_id:"s",
    created_at:7,payload:{message_id:"candidate",reason:"permission_revoked"}});
  assert.deepEqual(revoked.candidates,{});
  assert.deepEqual(mergeHistory(revoked,page).candidates,{});
});
