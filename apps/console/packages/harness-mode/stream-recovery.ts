import type { ChatState, ProductEvent } from "./contracts";
export const taskIsActive = (state: ChatState) =>
  ["queued", "running", "started", "waiting", "finalizing"].includes(
    state.taskStatus,
  );
export const isProgressEvent = (event: ProductEvent) =>
  event.type !== "assistant.review_candidate" &&
  /^(assistant\.|tool\.|task\.|consent\.|workflow\.review$)/.test(event.type);

export function identityRenewalDelay(expiresAt: number, now = Date.now()) {
  const remaining = expiresAt * 1000 - now;
  const lead = Math.min(60_000, remaining / 4);
  return Math.max(0, remaining - lead);
}
export function responseStatus(state: ChatState, quietFor: number): string {
  if (!taskIsActive(state)) return state.activity;
  if (
    state.decisions.some(
      (d) => d.status === "pending" && d.expires_at * 1000 > Date.now(),
    )
  )
    return "Votre accord est nécessaire";
  const review = state.workflowReview;
  if (
    review &&
    review.task_id === state.currentTaskId &&
    review.status === "running"
  )
    return review.label;
  if (state.activities.some((a) => a.status === "running"))
    return state.activity;
  if (quietFor >= 15000)
    return "En attente de la suite de la réponse du modèle… Vous pouvez interrompre l’analyse.";
  return state.activity;
}
