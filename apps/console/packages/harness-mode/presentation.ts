import { contextFromEvent, preflightFromEvent } from "./context-meter";
import { messageDocuments } from "./documents";
import {
  ANNOTATION_CATEGORIES,
  type ChatState,
  type ProductEvent,
  type Decision,
  type Source,
  type Message,
  type Proposal,
  type HistoryPage,
  type ToolActivity,
  type TaskFailure,
} from "./contracts";
const categories: Record<string, string> = {
  alias: "Synonyme",
  correction: "Correction",
  deprecation: "Information obsolète",
  rule: "Règle métier",
  tip: "Conseil",
  warning: "Point de vigilance",
};
export const categoryLabel = (value: string) =>
  categories[value] ?? "Catégorie non reconnue";
const activities: Record<string, string> = {
  "task.queued": "Analyse en attente",
  "task.started": "Analyse en cours",
  "task.running": "Analyse en cours",
  "task.waiting": "Votre accord est nécessaire",
  "task.finalizing": "Vérification des résultats",
  "task.completed": "Analyse terminée",
  "task.failed": "L’analyse a rencontré une difficulté",
  "task.cancelled": "Analyse interrompue",
  "task.interrupted": "Analyse interrompue ; état à vérifier",
  "tool.started": "Consultation des informations",
  "tool.completed": "Informations reçues",
  "assistant.delta": "Rédaction de la réponse",
  "assistant.message": "Rédaction de la réponse",
  "tool.failed": "Une consultation a échoué",
  "assessment.ready": "Bilan des contrôles disponible",
  "consent.requested": "Votre accord est nécessaire",
};
/** Redact only server-identified internal values. Business UUIDs are not guessed. */
export function presentText(
  text: string,
  identifiers: string[],
  streaming = false,
): string {
  let result = text;
  for (const id of identifiers.filter((id) => id.length >= 8)) {
    result = result.split(id).join("référence interne");
    if (streaming)
      for (let length = id.length - 1; length >= 6; length--) {
        if (result.endsWith(id.slice(0, length))) {
          result = result.slice(0, -length);
          break;
        }
      }
  }
  return result;
}
function sourceList(value: unknown): Source[] {
  return Array.isArray(value)
    ? value
        .filter(
          (s): s is Source =>
            !!s &&
            typeof s === "object" &&
            typeof (s as Source).label === "string",
        )
        .slice(0, 1000)
    : [];
}
function toolFailed(payload: Record<string, unknown>): boolean {
  if (
    payload.status === "failed" ||
    payload.error === true ||
    (payload.error && typeof payload.error === "object")
  )
    return true;
  const value = payload.result;
  if (!value || typeof value !== "object") return false;
  const envelope = value as Record<string, unknown>;
  if (envelope.isError === true) return true;
  let result: unknown = envelope.structuredContent;
  if (!result && Array.isArray(envelope.content))
    for (const block of envelope.content) {
      if (
        block &&
        typeof block === "object" &&
        block.type === "text" &&
        typeof block.text === "string" &&
        block.text.length <= 8_000_000
      ) {
        try {
          result = JSON.parse(block.text);
          break;
        } catch {}
      }
    }
  if (!result) result = envelope;
  for (let depth = 0; depth < 4; depth++) {
    if (!result || typeof result !== "object" || Array.isArray(result))
      return false;
    const r = result as Record<string, unknown>;
    if (typeof r.ok === "boolean") return r.ok === false;
    if (Object.keys(r).length === 1 && "result" in r) result = r.result;
    else return false;
  }
  return false;
}
function taskFailure(event: ProductEvent, previous?: TaskFailure): TaskFailure {
  const payload = event.payload;
  const p =
    payload.error && typeof payload.error === "object"
      ? (payload.error as Record<string, unknown>)
      : payload;
  const recovery =
    p.recovery && typeof p.recovery === "object"
      ? (p.recovery as Record<string, unknown>)
      : {};
  const actions = [
    "review_partial_results",
    "reauthenticate",
    "retry_new_request",
    "contact_operator",
  ];
  const rawCode = p.code ?? p.error_code;
  return {
    taskId: event.task_id,
    sequence: event.sequence,
    code:
      typeof rawCode === "string" && /^[a-z][a-z0-9_]{0,127}$/.test(rawCode)
        ? rawCode
        : (previous?.code ?? "provider_unavailable"),
    category:
      typeof p.category === "string"
        ? p.category
        : (previous?.category ?? "unavailable"),
    message:
      typeof p.message === "string"
        ? p.message
        : (previous?.message ??
          "L’analyse n’a pas pu se terminer. Les éléments déjà affichés restent consultables."),
    canResume:
      typeof p.can_resume === "boolean"
        ? p.can_resume
        : (previous?.canResume ?? false),
    partialResultsPreserved:
      typeof p.partial_results_preserved === "boolean"
        ? p.partial_results_preserved
        : (previous?.partialResultsPreserved ?? false),
    recovery: actions.includes(String(recovery.action))
      ? (recovery.action as TaskFailure["recovery"])
      : (previous?.recovery ?? "review_partial_results"),
  };
}
export function applyEvent(state: ChatState, event: ProductEvent): ChatState {
  if (event.sequence <= state.sequence) return state;
  const p = event.payload;
  let next: ChatState = {
    ...state,
    sessionId: event.session_id,
    sequence: event.sequence,
  };
  if (event.type === "artifact.ready") next.artifactRevision = event.sequence;
  if (
    event.type === "assistant.candidates.reclassified" &&
    Array.isArray(p.message_ids)
  ) {
    const hidden = new Set(
      p.message_ids.filter((id): id is string => typeof id === "string"),
    );
    next.messages = state.messages.filter((message) => !hidden.has(message.id));
    next.versions = { ...state.versions };
    for (const id of hidden) next.versions["suppressed:" + id] = event.sequence;
  }
  if (
    event.type.startsWith("assistant.candidate.") &&
    event.type !== "assistant.candidate.promoted" &&
    event.task_id
  ) {
    const key = "candidate:" + event.task_id;
    const terminal = [
      "completed",
      "failed",
      "interrupted",
      "cancelled",
    ].includes(state.taskStates[event.task_id]?.status ?? "");
    const finalPublished = state.messages.some(
      (message) =>
        message.taskId === event.task_id &&
        message.role === "assistant" &&
        message.channel === "final" &&
        message.complete,
    );
    const previous = state.candidates?.[event.task_id];
    const recoverableFragment =
      (p.interrupted === true || p.candidate_state === "interrupted") &&
      p.publication_ready === true;
    const restoringFragment = recoverableFragment && terminal && !previous;
    if (
      ((state.versions[key] ?? 0) >= event.sequence && !restoringFragment) ||
      finalPublished ||
      (terminal &&
        !recoverableFragment &&
        event.type !== "assistant.candidate.discarded")
    )
      return next;
    const id = typeof p.message_id === "string" ? p.message_id : "";
    if (id && state.versions["candidate-withdrawn:" + id]) return next;
    if (p.late_after_final === true) return next;
    next.versions = {
      ...state.versions,
      [key]: Math.max(state.versions[key] ?? 0, event.sequence),
    };
    if (event.type === "assistant.candidate.discarded") {
      // Explicit withdrawal is authoritative (including a rights revocation).
      // Task interruption alone does not retract already delivered text.
      next.candidates = { ...state.candidates };
      if (id) next.versions["candidate-withdrawn:" + id] = event.sequence;
      if (!id || previous?.id === id) delete next.candidates[event.task_id];
    } else if (
      id &&
      typeof p.text === "string" &&
      p.publication_ready === true &&
      p.answer_id === "answer:" + event.task_id &&
      (!previous || previous.id === id)
    ) {
      // Early provider candidates are private work, not a visible draft. Only
      // the server may admit the one final composition after evidence review.
      next.candidates = { ...state.candidates };
      next.candidates[event.task_id] = {
        id,
        role: "assistant",
        taskId: event.task_id,
        text:
          event.type === "assistant.candidate.delta"
            ? (previous?.id === id ? previous.text : "") + p.text
            : p.text,
        sources: [],
        complete: false,
        channel: "final",
        provisional: true,
        answerId: p.answer_id,
        provisionalState: recoverableFragment ? "interrupted" : "streaming",
        first_sequence:
          previous?.id === id
            ? previous.first_sequence
            : typeof p.first_sequence === "number"
              ? p.first_sequence
              : event.sequence,
        last_sequence: event.sequence,
      };
      if (event.task_id === state.currentTaskId)
        next.activity = "Rédaction de la réponse";
    }
  }
  if (
    event.task_id &&
    ["user.message", "task.queued", "task.started"].includes(event.type) &&
    event.sequence >= (state.currentTaskSequence ?? 0)
  ) {
    next.currentTaskId = event.task_id;
    next.currentTaskSequence = event.sequence;
    next.taskStatus = state.taskStates?.[event.task_id]?.status ?? "queued";
  }
  if (event.type.startsWith("task.") && event.task_id) {
    const previous = state.taskStates?.[event.task_id];
    const knownTask =
      previous ||
      state.messages.some((message) => message.taskId === event.task_id);
    if (!previous || event.sequence > previous.sequence) {
      next.taskStates = {
        ...state.taskStates,
        [event.task_id]: {
          status: event.type.slice(5),
          sequence: event.sequence,
        },
      };
      if (
        !next.currentTaskId ||
        (!knownTask && event.sequence > next.currentTaskSequence)
      ) {
        next.currentTaskId = event.task_id;
        next.currentTaskSequence = event.sequence;
      }
      if (next.currentTaskId === event.task_id)
        next.taskStatus = event.type.slice(5);
    }
  }
  if (
    event.type === "workflow.review" &&
    event.task_id === next.currentTaskId &&
    ["review", "repair", "finalize", "compose"].includes(String(p.stage)) &&
    ["running", "completed", "failed"].includes(String(p.status)) &&
    Number.isInteger(p.pending_count) &&
    Number(p.pending_count) >= 0 &&
    typeof p.label === "string" &&
    p.label.length > 0 &&
    p.label.length <= 160 &&
    p.counts_as_operation === false
  ) {
    next.workflowReview = {
      stage: p.stage as "review" | "repair" | "finalize" | "compose",
      status: p.status as "running" | "completed" | "failed",
      pending_count: Number(p.pending_count),
      label: p.label,
      task_id: event.task_id,
      sequence: event.sequence,
    };
    next.activity = p.label;
  }
  const mutable =
    event.type.startsWith("consent.") || event.type.startsWith("annotation.");
  const entity =
    mutable && typeof p.id === "string"
      ? `${event.type.split(".")[0]}:${p.id}`
      : null;
  if (entity && (state.versions?.[entity] ?? 0) >= event.sequence) return next;
  if (entity) next.versions = { ...state.versions, [entity]: event.sequence };
  if (Array.isArray(p.internal_identifiers))
    next.internalIdentifiers = [
      ...new Set([
        ...state.internalIdentifiers,
        ...p.internal_identifiers.filter(
          (id): id is string => typeof id === "string",
        ),
      ]),
    ];
  if (event.type === "internal_identifiers" && Array.isArray(p.values))
    next.internalIdentifiers = [
      ...new Set([
        ...next.internalIdentifiers,
        ...p.values.filter(
          (value): value is string => typeof value === "string",
        ),
      ]),
    ];
  if (
    event.type.startsWith("tool.") &&
    p.counts_as_operation === false &&
    !(
      p.admission_refused === true &&
      p.handler_executed === false &&
      (event.type === "tool.failed" || toolFailed(p))
    )
  )
    return next;
  if (event.type === "context.usage" || event.type === "context.compaction") {
    const context = contextFromEvent(event);
    if (
      context &&
      event.sequence >
        Math.max(
          state.contextSequence ?? 0,
          state.contextPreflightSequence ?? 0,
        )
    ) {
      const preflight = state.contextUsage?.preflight;
      next.contextUsage = {
        ...context,
        ...(context.status === "reported" &&
        preflight &&
        context.model_id === preflight.model_id &&
        context.provider_instance_id === preflight.provider_instance_id
          ? { preflight }
          : {}),
      };
      next.contextSequence = event.sequence;
      if (context.status !== "reported")
        next.contextPreflightSequence = event.sequence;
    }
  }
  if (event.type === "context.preflight") {
    const preflight = preflightFromEvent(event);
    if (
      preflight &&
      event.sequence >
        Math.max(
          state.contextPreflightSequence ?? 0,
          state.contextSequence ?? 0,
        )
    ) {
      const observed = state.contextUsage;
      const sameModel =
        observed &&
        (!observed.model_id || observed.model_id === preflight.model_id) &&
        (!observed.provider_instance_id ||
          observed.provider_instance_id === preflight.provider_instance_id);
      next.contextUsage = {
        ...(sameModel
          ? observed
          : {
              status: "unavailable" as const,
              used_tokens: null,
              max_tokens: null,
              compact_at_tokens: null,
            }),
        preflight,
      };
      next.contextPreflightSequence = event.sequence;
    }
  }
  if (event.type === "model.selection" && event.task_id) {
    next.modelSelections = { ...state.modelSelections, [event.task_id]: p };
    const requested = p.requested as Record<string, unknown> | undefined;
    if (event.sequence > (state.contextSequence ?? 0)) {
      if (
        state.contextUsage &&
        requested &&
        (requested.model_id !==
          (state.contextUsage.model_id ??
            state.contextUsage.preflight?.model_id) ||
          requested.provider_instance_id !==
            (state.contextUsage.provider_instance_id ??
              state.contextUsage.preflight?.provider_instance_id))
      )
        next.contextUsage = null;
      next.contextSequence = event.sequence;
    }
    if (event.sequence > (state.contextPreflightSequence ?? 0))
      next.contextPreflightSequence = event.sequence;
  }
  const currentTaskEvent =
    !event.task_id ||
    !next.currentTaskId ||
    event.task_id === next.currentTaskId;
  if (activities[event.type] && currentTaskEvent)
    next.activity = activities[event.type]!;
  if (event.type.startsWith("tool.")) {
    const canonical = typeof p.activity_id === "string";
    const id = canonical
      ? String(p.activity_id)
      : `legacy-activity:${event.sequence}`;
    const previous = state.activities?.find((a) => a.id === id);
    const requestedStatus = p.status;
    const late =
      event.type !== "tool.started" &&
      (p.late_result === true ||
        previous?.status === "interrupted" ||
        previous?.status === "incomplete");
    const status: ToolActivity["status"] = late
      ? previous?.status === "interrupted" ||
        p.status === "interrupted" ||
        p.task_status === "interrupted" ||
        p.task_status === "cancelled"
        ? "interrupted"
        : "incomplete"
      : event.type === "tool.failed" || toolFailed(p)
        ? "failed"
        : ["running", "completed", "interrupted", "incomplete"].includes(
              String(requestedStatus),
            )
          ? (requestedStatus as ToolActivity["status"])
          : event.type === "tool.started"
            ? "running"
            : canonical
              ? "completed"
              : "incomplete";
    const activity: ToolActivity = {
      id,
      activity_id: id,
      task_id: previous?.task_id ?? event.task_id,
      group_id:
        previous?.group_id ??
        (typeof p.group_id === "string" ? p.group_id : event.task_id),
      parent_id: typeof p.parent_id === "string" ? p.parent_id : undefined,
      name: String(
        p.name ??
          p.tool_name ??
          p.capability ??
          previous?.name ??
          "Outil non précisé",
      ),
      label: String(
        p.label ?? previous?.label ?? "Consultation des informations",
      ),
      status,
      counts_as_operation: p.counts_as_operation === false ? false : undefined,
      admission_refused:
        p.admission_refused === true && p.handler_executed === false,
      handler_executed:
        typeof p.handler_executed === "boolean"
          ? p.handler_executed
          : undefined,
      late_result: late,
      observed_status: late
        ? String(p.observed_status ?? requestedStatus ?? "unknown")
        : undefined,
      details: p.details ?? p.result ?? previous?.details,
      error_code:
        typeof p.error_code === "string"
          ? p.error_code
          : typeof p.code === "string"
            ? p.code
            : previous?.error_code,
      first_sequence: previous?.first_sequence ?? event.sequence,
      last_sequence: event.sequence,
    };
    next.activities = previous
      ? state.activities.map((a) => (a.id === id ? activity : a))
      : [...(state.activities ?? []), activity];
  }
  if (event.type === "tool.completed" && toolFailed(p) && currentTaskEvent)
    next.activity =
      p.counts_as_operation === false
        ? "Un appel n’a pas pu être exécuté"
        : "Une consultation a échoué ; ses limites doivent être prises en compte";
  if (event.type === "error" || event.type === "task.failed") {
    const previous = state.failures.find(
      (failure) => failure.taskId === event.task_id,
    );
    if (!previous || event.sequence > previous.sequence) {
      const failure = taskFailure(event, previous);
      next.failures = [
        ...state.failures.filter((item) => item.taskId !== event.task_id),
        failure,
      ].slice(-20);
      if (!next.currentTaskId || event.task_id === next.currentTaskId)
        next.activity = failure.message;
    }
  }
  if (event.type === "session.revised") {
    if (event.sequence > (state.contextSequence ?? 0)) {
      next.contextUsage = null;
      next.contextSequence = event.sequence;
    }
    if (event.sequence > (state.contextPreflightSequence ?? 0))
      next.contextPreflightSequence = event.sequence;
    next.decisions = state.decisions.map((d) =>
      d.status === "pending" ? { ...d, status: "superseded" } : d,
    );
    next.taskStatus = "idle";
    next.activity = "Le contexte de cette conversation a été actualisé.";
  }
  // Hook contexts and unknown role=user events NEVER become admitted user messages.
  if (event.type === "user.message") {
    if (typeof p.text !== "string") return next;
    next.messages = [
      ...state.messages,
      {
        id:
          typeof p.message_id === "string"
            ? p.message_id
            : `user:${event.task_id ?? event.sequence}`,
        role: "user",
        text: p.text,
        taskId: event.task_id,
        sources: [],
        documents: messageDocuments(p.documents),
        complete: true,
        channel: "user",
        first_sequence: event.sequence,
        last_sequence: event.sequence,
      },
    ];
  }
  if (
    [
      "assistant.delta",
      "assistant.message",
      "assistant.final",
      "assistant.text",
      "assistant.candidate.promoted",
    ].includes(event.type)
  ) {
    const text =
      typeof p.text === "string"
        ? p.text
        : typeof p.delta === "string"
          ? p.delta
          : "";
    const id =
      typeof p.message_id === "string"
        ? p.message_id
        : `assistant:${event.task_id ?? "current"}`;
    const existing = state.messages.find((m) => m.id === id);
    const finalAnswer =
      event.type === "assistant.final" ||
      (event.type === "assistant.message" &&
        p.channel === "final" &&
        p.complete !== false);
    const acceptedAnswer =
      finalAnswer && event.task_id
        ? state.messages.find(
            (message) =>
              message.taskId === event.task_id &&
              message.role === "assistant" &&
              message.channel === "final" &&
              message.complete,
          )
        : undefined;
    // Replayed completion events must not publish a second answer with a new
    // provider message ID. An update to the same canonical message is allowed.
    if (acceptedAnswer && acceptedAnswer.id !== id) return next;
    if (state.versions["suppressed:" + id]) return next;
    if (
      event.type === "assistant.delta" &&
      (p.late_after_final === true || existing?.complete)
    )
      return next;
    const message: Message = {
      id,
      role: "assistant",
      taskId: event.task_id,
      text:
        event.type === "assistant.delta"
          ? (existing?.text ?? "") + text
          : typeof p.text === "string" || typeof p.delta === "string"
            ? text
            : (existing?.text ?? ""),
      sources: Array.isArray(p.sources)
        ? sourceList(p.sources)
        : (existing?.sources ?? []),
      complete:
        typeof p.complete === "boolean"
          ? p.complete
          : event.type !== "assistant.delta",
      channel:
        event.type === "assistant.final"
          ? "final"
          : typeof p.channel === "string"
            ? p.channel
            : "legacy",
      answerId:
        event.task_id && p.answer_id === "answer:" + event.task_id
          ? p.answer_id
          : finalAnswer && event.task_id
            ? state.candidates?.[event.task_id]?.answerId
            : existing?.answerId,
      first_sequence: existing?.first_sequence ?? event.sequence,
      last_sequence: event.sequence,
      legacy: p.legacy === true || !p.message_id,
    };
    next.messages = existing
      ? state.messages.map((m) => (m.id === id ? message : m))
      : [...state.messages, message];
    if (
      event.task_id &&
      (event.type === "assistant.final" ||
        event.type === "assistant.candidate.promoted" ||
        (event.type === "assistant.message" && p.channel === "final"))
    ) {
      next.candidates = { ...state.candidates };
      if (
        event.type !== "assistant.candidate.promoted" ||
        next.candidates[event.task_id]?.id === p.candidate_id
      )
        delete next.candidates[event.task_id];
      next.versions = {
        ...state.versions,
        ["candidate:" + event.task_id]: event.sequence,
      };
    }
  }
  if (event.type === "consent.requested") {
    if (currentTaskEvent) next.taskStatus = "waiting";
    const d = p as unknown as Decision;
    if (
      typeof d.id === "string" &&
      typeof d.fingerprint === "string" &&
      d.content !== undefined
    )
      next.decisions = [
        ...state.decisions.filter((x) => x.id !== d.id),
        {
          ...d,
          session_id: event.session_id,
          task_id: event.task_id ?? d.task_id,
          first_sequence: event.sequence,
        },
      ];
  }
  if (
    [
      "consent.resolved",
      "consent.expired",
      "consent.revoked",
      "consent.superseded",
    ].includes(event.type)
  ) {
    next.decisions = state.decisions.map((d) =>
      d.id === p.id
        ? {
            ...d,
            status:
              typeof p.status === "string"
                ? p.status
                : event.type.split(".")[1]!,
          }
        : d,
    );
    if (currentTaskEvent)
      next.activity = next.decisions.some(
        (d) => d.status === "pending" && d.task_id === next.currentTaskId,
      )
        ? "Votre accord est nécessaire"
        : "Reprise de l’analyse";
  }
  if (
    event.type === "annotation.proposed" &&
    typeof p.text === "string" &&
    ANNOTATION_CATEGORIES.includes(p.category as never)
  ) {
    const proposal: Proposal = {
      id: typeof p.id === "string" ? p.id : `proposal:${event.sequence}`,
      category: p.category as Proposal["category"],
      text: p.text,
      status: "proposed",
      source: typeof p.source === "string" ? p.source : undefined,
      first_sequence: event.sequence,
    };
    next.proposals = [
      ...state.proposals.filter((x) => x.id !== proposal.id),
      proposal,
    ];
  }
  if (
    event.type === "annotation.recorded" &&
    p.verified === true &&
    typeof p.id === "string" &&
    typeof p.text === "string" &&
    ANNOTATION_CATEGORIES.includes(p.category as never)
  ) {
    const recorded: Proposal = {
      id: p.id,
      text: p.text,
      category: p.category as Proposal["category"],
      status: "recorded",
      source: typeof p.source === "string" ? p.source : undefined,
      first_sequence: event.sequence,
    };
    const matching = state.proposals.find(
      (x) =>
        (x.id === p.id || x.id === p.proposal_id) &&
        x.text === p.text &&
        x.category === p.category,
    );
    next.proposals = matching
      ? state.proposals.map((x) => (x.id === matching.id ? recorded : x))
      : [...state.proposals.filter((x) => x.id !== p.id), recorded];
  }
  if (
    [
      "task.completed",
      "task.failed",
      "task.interrupted",
      "task.cancelled",
    ].includes(event.type)
  )
    next.activities = next.activities.map((activity) =>
      activity.task_id === event.task_id && activity.status === "running"
        ? {
            ...activity,
            status:
              event.type === "task.interrupted" ||
              event.type === "task.cancelled"
                ? "interrupted"
                : "incomplete",
            last_sequence: event.sequence,
          }
        : activity,
    );
  if (event.type === "task.completed")
    next.messages = next.messages.map((m) =>
      m.taskId === event.task_id ? { ...m, complete: true } : m,
    );
  if (
    event.task_id &&
    [
      "task.completed",
      "task.failed",
      "task.interrupted",
      "task.cancelled",
    ].includes(event.type)
  ) {
    next.candidates = { ...next.candidates };
    const fragment = next.candidates[event.task_id];
    if (
      fragment?.text &&
      !next.messages.some(
        (message) =>
          message.taskId === event.task_id &&
          message.role === "assistant" &&
          message.channel === "final" &&
          message.complete,
      )
    ) {
      next.candidates[event.task_id] = {
        ...fragment,
        provisionalState: "interrupted",
      };
    } else delete next.candidates[event.task_id];
    next.versions = {
      ...next.versions,
      ["candidate:" + event.task_id]: event.sequence,
    };
  }
  return next;
}
/** Logical history pages merge by canonical identity without replaying work. */
export function mergeHistory(state: ChatState, page: HistoryPage): ChatState {
  let next = {
    ...state,
    historyReady: true,
    internalIdentifiers: [
      ...new Set([
        ...state.internalIdentifiers,
        ...(page.internal_identifiers ?? []).filter(
          (v): v is string => typeof v === "string",
        ),
      ]),
    ],
  };
  for (const item of page.items) {
    if (item.kind === "message") {
      if (next.versions["suppressed:" + item.id]) continue;
      const previous = next.messages.find((m) => m.id === item.id);
      if (previous && (previous.last_sequence ?? 0) > (item.last_sequence ?? 0))
        continue;
      const message: Message = {
        ...item,
        text: typeof item.text === "string" ? item.text : "",
        role: item.role ?? "assistant",
        taskId: item.task_id,
        sources: sourceList(item.sources),
        documents:
          item.role === "user" ? messageDocuments(item.documents) : undefined,
        answerId:
          item.task_id && item.answer_id === "answer:" + item.task_id
            ? item.answer_id
            : item.role === "assistant" &&
                item.channel === "final" &&
                item.task_id
              ? next.candidates?.[item.task_id]?.answerId
              : previous?.answerId,
      };
      next.messages = previous
        ? next.messages.map((m) => (m.id === item.id ? message : m))
        : [...next.messages, message];
      if (
        message.role === "assistant" &&
        message.channel === "final" &&
        message.complete &&
        message.taskId
      ) {
        next.candidates = { ...next.candidates };
        delete next.candidates[message.taskId];
        next.versions = {
          ...next.versions,
          ["candidate:" + message.taskId]: Math.max(
            next.versions["candidate:" + message.taskId] ?? 0,
            message.last_sequence ?? 0,
          ),
        };
      }
      if (
        message.role === "user" &&
        message.taskId &&
        (message.first_sequence ?? 0) >= next.currentTaskSequence
      ) {
        next.currentTaskId = message.taskId;
        next.currentTaskSequence = message.first_sequence ?? 0;
        next.taskStatus = next.taskStates[message.taskId]?.status ?? "idle";
      }
    } else if (item.kind === "activity") {
      if (
        item.counts_as_operation === false &&
        !(
          item.admission_refused === true &&
          item.handler_executed === false &&
          item.status === "failed"
        )
      ) {
        next.activities = next.activities.filter(
          (activity) => activity.id !== item.id,
        );
        continue;
      }
      const previous = next.activities.find((a) => a.id === item.id);
      if (previous && previous.last_sequence > item.last_sequence) continue;
      next.activities = previous
        ? next.activities.map((a) => (a.id === item.id ? item : a))
        : [...next.activities, item];
    } else {
      const last = next.sequence;
      next = applyEvent(
        { ...next, sequence: 0 },
        {
          sequence: item.last_sequence,
          session_id: state.sessionId ?? "history",
          task_id: item.task_id,
          type: item.type,
          payload: item.payload,
          created_at: 0,
        },
      );
      next.sequence = Math.max(last, next.sequence);
    }
  }
  next.messages = [...next.messages].sort(
    (a, b) =>
      (a.first_sequence ?? 0) - (b.first_sequence ?? 0) ||
      a.id.localeCompare(b.id),
  );
  next.activities = [...next.activities].sort(
    (a, b) => a.first_sequence - b.first_sequence || a.id.localeCompare(b.id),
  );
  next.sequence = Math.max(next.sequence, page.snapshot_sequence);
  return next;
}
export function safeLink(value: string, base: string): string | null {
  try {
    const u = new URL(value, base);
    if (u.username || u.password) return null;
    return u.protocol === "https:" ||
      (u.protocol === "http:" &&
        ["localhost", "127.0.0.1", "[::1]"].includes(u.hostname))
      ? u.href
      : null;
  } catch {
    return null;
  }
}
