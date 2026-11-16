import type { AnnotationCategory } from "./contracts";
import { ServiceError, type ProductClient } from "./client";

export type KnowledgeView =
  | "proposals"
  | "personal"
  | "personal_history"
  | "certified"
  | "review"
  | "historical";
export interface KnowledgePolicy {
  consult?: string[];
  exploit?: string[];
  [key: string]: unknown;
}
export interface KnowledgeItem {
  id: string;
  kind: "annotation" | "relation";
  version_id: string;
  revision: number | string;
  state_revision: number;
  policy_revision: number;
  status: string;
  category?: AnnotationCategory;
  title?: string;
  summary?: string;
  content: string | { text?: string; [key: string]: unknown };
  scope: Record<string, unknown> | string;
  sources: string[];
  requester_id: string;
  requester_name?: string;
  certification_status: string;
  legacy_review_required?: boolean;
  policy?: KnowledgePolicy;
  session_id?: string;
  source_session_available?: boolean;
  provenance?: unknown;
  heads?: unknown;
  verification?: {
    operation_id: string;
    session_id: string;
    status: string;
    available?: boolean;
    relaunch_required?: boolean;
  };
  created_at?: number;
  capabilities: {
    can_accept?: boolean;
    can_refuse?: boolean;
    can_verify?: boolean;
    can_certify?: boolean;
    can_change_policy?: boolean;
    can_edit_policy?: boolean;
    can_review?: boolean;
    can_exploit?: boolean;
    can_revise?: boolean;
    can_request_correction?: boolean;
    can_withdraw?: boolean;
    can_archive?: boolean;
  };
}
export interface KnowledgePageResult {
  items: KnowledgeItem[];
  next_cursor: string | null;
  total: number;
}
export interface KnowledgeInbox {
  workspace_id: string;
  pending_count: number;
  items: KnowledgeItem[];
  notifications: {
    id: string;
    workspace_id: string;
    object_id: string;
    version_id: string;
    change: string;
  }[];
}
/** Inbox snapshots repeat durable notifications; each identity sees an ID once. */
export function newKnowledgeNotifications(
  inbox: KnowledgeInbox,
  actorId: string,
  presented: Map<string, Set<string>>,
): KnowledgeInbox["notifications"] {
  if (!actorId) return [];
  const scope = JSON.stringify([actorId, inbox.workspace_id]);
  const seen = presented.get(scope) ?? new Set<string>();
  const fresh = inbox.notifications.filter((notification) => {
    if (
      notification.workspace_id !== inbox.workspace_id ||
      seen.has(notification.id)
    )
      return false;
    seen.add(notification.id);
    return true;
  });
  presented.set(scope, seen);
  return fresh;
}
export interface KnowledgeFilters {
  view: KnowledgeView;
  kind?: string;
  status?: string;
  q?: string;
  cursor?: string;
  limit?: number;
  session_id?: string;
  category?: string;
  source?: string;
  requester_id?: string;
  steward_id?: string;
  created_after?: string;
  created_before?: string;
  scope?: string;
  sort?: string;
}
export const knowledgeBase = (workspace: string) =>
  `/api/v1/workspaces/${encodeURIComponent(workspace)}/knowledge`;
export function knowledgeQuery(filters: KnowledgeFilters): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined && value !== "") {
      const dateOnly =
        typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value);
      const boundary =
        dateOnly && ["created_after", "created_before"].includes(key)
          ? new Date(
              `${value}T${key === "created_before" ? "23:59:59.999" : "00:00:00.000"}`,
            ).toISOString()
          : String(value);
      query.set(key, boundary);
    }
  }
  return `?${query}`;
}
export function knowledgeTitle(item: KnowledgeItem): string {
  const candidates =
    typeof item.content === "string"
      ? [item.title, item.content]
      : [
          item.title,
          item.content.title,
          item.content.text,
          item.content.description,
          item.content.name,
        ];
  return (
    candidates.find(
      (value): value is string => typeof value === "string" && !!value.trim(),
    ) ?? (item.kind === "annotation" ? "Annotation" : "Jointure")
  );
}
export function knowledgeSummaryExcerpt(item: KnowledgeItem): string {
  if (!item.summary || item.summary.trim() === knowledgeTitle(item).trim())
    return "";
  return knowledgeExcerpt(
    { ...item, title: undefined, content: item.summary },
    160,
  );
}
/** A list excerpt only; the saved statement and the detail remain complete. */
export function knowledgeExcerpt(item: KnowledgeItem, limit = 110): string {
  const title = knowledgeTitle(item).replace(/\s+/g, " ").trim();
  if (title.length <= limit) return title;
  const head = title.slice(0, Math.max(1, limit - 1));
  const boundary = head.lastIndexOf(" ");
  return `${boundary > limit * 0.6 ? head.slice(0, boundary) : head}…`;
}
const internalProofKey =
  /^(?:_.*|(?:session|task|version|object|operation|evidence|binding|call|run|requester)_id|(?:session|task|version|object|evidence)_ids|schema_version|state_revision|policy_revision|hash|checksum|sha\d+|fingerprint|score|confidence|votes?|created_by)$/i;
/** Proof identifiers stay in the DTO for commands; the reader sees the evidence. */
export function readableKnowledgeProof(value: unknown): unknown {
  if (Array.isArray(value)) {
    const entries = value
      .map(readableKnowledgeProof)
      .filter((entry) => entry !== undefined);
    return entries.length ? entries : undefined;
  }
  if (value && typeof value === "object") {
    const entries = Object.entries(value)
      .filter(([key]) => !internalProofKey.test(key))
      .map(([key, entry]) => [key, readableKnowledgeProof(entry)] as const)
      .filter(([, entry]) => entry !== undefined);
    return entries.length ? Object.fromEntries(entries) : undefined;
  }
  if (
    typeof value === "string" &&
    /^(?:[a-f\d]{32,64}|[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})$/i.test(value)
  )
    return undefined;
  return value === null || value === undefined || value === ""
    ? undefined
    : value;
}
export function knowledgeBusinessContent(item: KnowledgeItem): unknown {
  if (typeof item.content === "string") return item.content;
  return Object.fromEntries(
    Object.entries(item.content).filter(
      ([key]) =>
        !internalProofKey.test(key) &&
        !["provenance", "evidence"].includes(key),
    ),
  );
}
export function knowledgeProofs(item: KnowledgeItem): unknown {
  const content = typeof item.content === "object" ? item.content : {};
  return readableKnowledgeProof({
    provenance: item.provenance,
    definition_provenance: content.provenance,
    evidence: content.evidence,
  });
}
export function knowledgeScope(item: KnowledgeItem): string {
  if (typeof item.scope === "string") return item.scope;
  return Object.entries(item.scope)
    .filter(([, value]) => typeof value === "string" && value)
    .map(([, value]) => value)
    .join(" · ");
}
export const statusLabel = (status: string) =>
  ({
    proposed: "À accepter",
    accepted: "Personnelle",
    personal: "Personnelle",
    historical: "Historique",
    refused: "Refusée",
    rejected: "Refusée",
    certified: "Certifiée",
    pending: "À certifier",
    withdrawn: "Certification retirée",
    superseded: "Remplacée",
    archived: "Archivée",
    unreviewed: "Non certifiée",
    not_certified: "Non certifiée",
    none: "Non certifiée",
  })[status] ?? status;
export const knowledgeStatusLabel = (
  item: Pick<KnowledgeItem, "status" | "legacy_review_required">,
) => (item.legacy_review_required ? "À réexaminer" : statusLabel(item.status));
export class KnowledgeClient {
  constructor(
    private api: ProductClient,
    private workspace: string,
  ) {}
  inbox(signal?: AbortSignal) {
    return this.api.request<KnowledgeInbox>(
      `${knowledgeBase(this.workspace)}/inbox`,
      { signal },
    );
  }
  list(filters: KnowledgeFilters, signal?: AbortSignal) {
    return this.api.request<KnowledgePageResult>(
      knowledgeBase(this.workspace) + knowledgeQuery(filters),
      { signal },
    );
  }
  private async item(path: string, init: RequestInit): Promise<KnowledgeItem> {
    const result = await this.api.request<{ item: KnowledgeItem }>(path, init);
    if (!result.item || typeof result.item.id !== "string")
      throw new ServiceError(
        409,
        "knowledge_contract_incompatible",
        "Le contrat de connaissance est incompatible. Actualisez le client et le serveur.",
      );
    return result.item;
  }
  get(id: string, signal?: AbortSignal) {
    return this.item(
      `${knowledgeBase(this.workspace)}/${encodeURIComponent(id)}`,
      { signal },
    );
  }
  history(id: string, signal?: AbortSignal) {
    return this.api.request<{
      items: KnowledgeItem[];
      events: {
        id: string;
        actor_id: string;
        operation: string;
        state_revision: number;
        version_id: string;
        created_at: number | string;
        reason?: string;
      }[];
    }>(`${knowledgeBase(this.workspace)}/${encodeURIComponent(id)}/history`, {
      signal,
    });
  }
  members(signal?: AbortSignal) {
    return this.api.request<{
      members: { user_id: string; display_name?: string; status: string }[];
    }>(`/api/v1/workspaces/${encodeURIComponent(this.workspace)}/directory`, {
      signal,
    });
  }
  correction(item: KnowledgeItem, reason: string, key: string) {
    return this.item(
      `${knowledgeBase(this.workspace)}/${encodeURIComponent(item.id)}/correction`,
      {
        method: "POST",
        body: JSON.stringify({
          reason,
          version_id: item.version_id,
          expected_revision: item.state_revision,
          idempotency_key: key,
        }),
      },
    );
  }
  mutate(item: KnowledgeItem, action: string, key: string, reason?: string) {
    const certification = ["certify", "reject", "withdraw"].includes(action);
    return this.item(
      `${knowledgeBase(this.workspace)}/${encodeURIComponent(item.id)}/${certification ? "certification" : "decisions"}`,
      {
        method: "POST",
        body: JSON.stringify({
          action,
          version_id: item.version_id,
          expected_revision: item.state_revision,
          idempotency_key: key,
          ...(reason ? { reason } : {}),
        }),
      },
    );
  }
  verify(item: KnowledgeItem, key: string) {
    return this.api.request<{
      operation_id: string;
      session_id: string;
      status: string;
    }>(
      `${knowledgeBase(this.workspace)}/${encodeURIComponent(item.id)}/verify`,
      {
        method: "POST",
        body: JSON.stringify({
          version_id: item.version_id,
          expected_revision: item.state_revision,
          idempotency_key: key,
        }),
      },
    );
  }
  policy(item: KnowledgeItem, policy: KnowledgePolicy, key: string) {
    return this.item(
      `${knowledgeBase(this.workspace)}/${encodeURIComponent(item.id)}/policy`,
      {
        method: "PUT",
        body: JSON.stringify({
          policy,
          expected_revision: item.state_revision,
          idempotency_key: key,
        }),
      },
    );
  }
}
