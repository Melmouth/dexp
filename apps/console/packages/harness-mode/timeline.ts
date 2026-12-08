import type { ChatState, Message, ToolActivity } from "./contracts";

export type TimelineRow =
  | { id: string; sequence: number; kind: "message"; message: Message }
  | { id: string; sequence: number; kind: "incident"; activity: ToolActivity }
  | { id: string; sequence: number; kind: "work"; activities: ToolActivity[] };

/** Visible messages are chronological boundaries, including streamed commentary. */
export function timelineRows(
  state: Pick<ChatState, "messages" | "activities" | "candidates">,
): TimelineRow[] {
  const entries: TimelineRow[] = [
    ...state.messages.map((message): TimelineRow => ({
      id: message.answerId ?? message.id,
      kind: "message",
      sequence: message.first_sequence ?? 0,
      message,
    })),
    ...state.activities
      .filter(
        (activity) =>
          activity.counts_as_operation !== false ||
          (activity.admission_refused === true &&
            activity.handler_executed === false &&
            activity.status === "failed"),
      )
      .map((activity): TimelineRow =>
        activity.counts_as_operation === false
          ? {
              id: `activity:${activity.id}`,
              kind: "incident",
              sequence: activity.first_sequence,
              activity,
            }
          : {
              id: `activity:${activity.id}`,
              kind: "work",
              sequence: activity.first_sequence,
              activities: [activity],
            },
      ),
  ];
  entries.sort((a, b) => a.sequence - b.sequence || a.id.localeCompare(b.id));
  const rows: TimelineRow[] = [];
  for (const entry of entries) {
    const previous = rows.at(-1);
    if (entry.kind === "work" && previous?.kind === "work") {
      const current = entry.activities[0]!;
      const before = previous.activities[0]!;
      // A provider can reuse one group for an entire turn. Only adjacent calls
      // belong together visually; later calls cannot move across a message.
      if (
        current.group_id &&
        current.group_id === before.group_id &&
        current.task_id === before.task_id
      ) {
        previous.activities.push(current);
        continue;
      }
    }
    rows.push(entry);
  }
  // The server-admitted final composition keeps the same row identity when
  // committed. Early provider candidates never enter this presentation state.
  for (const message of Object.values(state.candidates ?? {})) {
    if (!message.text) continue;
    let index = -1;
    for (let position = 0; position < rows.length; position++) {
      const row = rows[position]!;
      if (
        (row.kind === "message"
          ? row.message.taskId
          : row.kind === "incident"
            ? row.activity.task_id
            : row.activities[0]?.task_id) === message.taskId
      )
        index = position;
    }
    const sequence =
      (rows[index]?.sequence ?? message.last_sequence ?? 0) + 0.5;
    rows.splice(index + 1, 0, {
      id: message.answerId ?? "preview:" + message.taskId,
      sequence,
      kind: "message",
      message,
    });
  }
  return rows;
}
