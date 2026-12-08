/** Versioned presentation contracts; this module has no platform or model authority. */
export const SCHEMA_VERSION = 1;
export const ANNOTATION_CATEGORIES = [
  "alias",
  "correction",
  "deprecation",
  "rule",
  "tip",
  "warning",
] as const;
export type AnnotationCategory = (typeof ANNOTATION_CATEGORIES)[number];
export type ProviderId = string;
export interface ProviderStatus {
  id: ProviderId;
  status: string;
  label?: string;
  reason?: string;
  accounts?: Account[];
}
export interface Account {
  account_id: string;
  provider: ProviderId;
  label?: string;
  status?: string;
  provider_instance_id?: string;
}
export interface Workspace {
  permissions?: string[];
  id: string;
  label?: string;
  capabilities?: string[];
  managed?: boolean;
  role?: "viewer" | "analyst" | "curator" | "owner";
}
export interface Identity {
  permissions?: string[];
  can_admin?: boolean;
  user_id: string;
  tenant_id?: string;
  username?: string;
  authentication_method?: string;
  password_change_required?: boolean;
  credential_admin?: boolean;
  status?: string;
  revision?: number;
  expires_at?: number;
  name?: string;
  display_name?: string;
  workspaces: (Workspace | string)[];
  accounts?: Account[];
}
export interface ServiceStatus {
  schema_version: number;
  version: string;
  status: string;
  deployment_mode?: string;
  authentication: { mode: string; login_url: string; configured: boolean };
  providers: ProviderStatus[];
  presentation_version?: number;
}
export interface Session {
  busy?: boolean;
  active_task_count?: number;
  id: string;
  binding_id: string;
  title: string;
  workspace_id: string;
  provider: ProviderId;
  account_id: string;
  connection_id?: string;
  user_id?: string;
  access?: {
    access: "owner" | "reader" | "contributor";
    effective_sources: string[];
    requires_own_binding: boolean;
    membership_revision: number;
    participant_revision?: number;
    workspace_role?: "viewer" | "analyst" | "curator" | "owner";
    can_execute?: boolean;
    can_publish_knowledge?: boolean;
  };
  status: string;
  created_at: number;
  title_source?: "auto" | "manual" | "legacy";
  title_status?: "placeholder" | "ready";
  title_revision?: number;
  selection?: ModelSelection;
  context_continuity?: {
    status: string;
    requires_new_conversation: boolean;
    reason?: string;
  };
}
export interface ProductEvent {
  sequence: number;
  type: string;
  session_id: string;
  task_id?: string;
  payload: Record<string, unknown>;
  created_at: number;
}
export interface Decision {
  id: string;
  session_id: string;
  task_id: string;
  fingerprint: string;
  status: string;
  content: unknown;
  expires_at: number;
  first_sequence?: number;
  actor_user_id?: string;
}
export interface Proposal {
  id: string;
  category: AnnotationCategory;
  text: string;
  source?: string;
  status: string;
  first_sequence?: number;
}
export interface Source {
  label: string;
  detail?: string;
  url?: string;
  resource?: string;
  reference_id?: string;
  object_id?: string;
}
export interface ContentReference {
  content_state?: "ready" | "too_large" | "unavailable";
  content_url?: string;
  history_notice?: string;
  content_error?: string;
}
export interface Message extends ContentReference {
  id: string;
  role: "user" | "assistant";
  text: string;
  taskId?: string;
  sources: Source[];
  documents?: import("./documents").MessageDocument[];
  complete: boolean;
  channel?: string;
  first_sequence?: number;
  last_sequence?: number;
  legacy?: boolean;
  provisional?: boolean;
  /** Server-issued identity of the single answer, never supplied by a model. */
  answerId?: string;
  provisionalState?: "streaming" | "interrupted";
  selection?: ModelSelection | null;
  selection_effective?: TaskSelection | null;
}
/** Locally counted request preparation, separate from provider observations. */
export interface ContextPreflight {
  status: "estimated";
  scope: "request";
  source: "api.preflight";
  estimated_input_tokens: number;
  estimate_method: string;
  estimate_exact: boolean;
  max_tokens: number | null;
  input_limit: number | null;
  removed_units?: number;
  total_units?: number;
  model_id?: string;
  provider_instance_id?: string;
  observed_at?: number | null;
  sequence?: number;
}
/** Last measured context size, never cumulative token consumption. */
export interface ContextUsage {
  status:
    "reported" | "compacting" | "awaiting_update" | "unavailable" | "stale";
  scope?: "conversation";
  used_tokens: number | null;
  max_tokens: number | null;
  compact_at_tokens: number | null;
  threshold_source?: string | null;
  source?: string | null;
  model_id?: string;
  provider_instance_id?: string;
  observed_at?: number | null;
  sequence?: number;
  preflight?: ContextPreflight | null;
}
export interface WorkflowReview {
  stage: "review" | "repair" | "finalize" | "compose";
  status: "running" | "completed" | "failed";
  pending_count: number;
  label: string;
  task_id?: string;
  sequence: number;
}
export interface ChatState {
  sessionId?: string;
  historyReady: boolean;
  sequence: number;
  artifactRevision?: number;
  messages: Message[];
  candidates?: Record<string, Message>;
  decisions: Decision[];
  proposals: Proposal[];
  activity: string;
  workflowReview: WorkflowReview | null;
  taskStatus: string;
  internalIdentifiers: string[];
  failures: TaskFailure[];
  currentTaskId?: string;
  currentTaskSequence: number;
  taskStates: Record<string, { status: string; sequence: number }>;
  activities: ToolActivity[];
  versions: Record<string, number>;
  modelSelections: Record<string, TaskSelection>;
  contextUsage: ContextUsage | null;
  contextSequence: number;
  contextPreflightSequence: number;
}
export interface TaskFailure {
  taskId?: string;
  sequence: number;
  code: string;
  category: string;
  message: string;
  canResume: boolean;
  partialResultsPreserved: boolean;
  recovery:
    | "review_partial_results"
    | "reauthenticate"
    | "retry_new_request"
    | "contact_operator";
}
export const EMPTY_CHAT: ChatState = {
  historyReady: false,
  sequence: 0,
  messages: [],
  candidates: {},
  decisions: [],
  proposals: [],
  activity: "",
  workflowReview: null,
  taskStatus: "idle",
  internalIdentifiers: [],
  failures: [],
  currentTaskSequence: 0,
  taskStates: {},
  activities: [],
  versions: {},
  modelSelections: {},
  contextUsage: null,
  contextSequence: 0,
  contextPreflightSequence: 0,
};

export type ModelValue = string | number | boolean | null;
export interface ModelOption {
  id: string;
  label: string;
  type: "select" | "number" | "boolean";
  role?: string;
  options?: { value: ModelValue; label: string }[];
  default?: ModelValue;
  min?: number;
  max?: number;
  step?: number;
  available_when?: Record<string, ModelValue[]>;
}
export interface CatalogModel {
  id: string;
  label: string;
  is_default?: boolean;
  qualified: boolean;
  access_status?: string;
  disabled_reason?: string;
  group?: string;
  availability?: "configured" | "available" | "unavailable" | "unknown";
  lifecycle?: "current" | "deprecated" | "retired";
  harness_compatible?: boolean;
  supports_streaming?: boolean;
  options: ModelOption[];
}
export interface ProviderInstance {
  id: string;
  driver_kind: string;
  label: string;
  connection_mode: string;
  billing_mode: string;
  connection_id?: string;
  status: string;
  reason?: string;
  models: CatalogModel[];
}
export interface ModelChoice {
  provider_instance_id: string;
  model_id: string;
  model_options: Record<string, ModelValue>;
  catalog_revision: string;
}
export interface ModelSelection extends ModelChoice {
  connection_id?: string;
  connection_mode?: string;
  driver_kind?: string;
  requested?: Partial<ModelChoice>;
  effective?: Partial<ModelChoice> & { status?: string };
}
export interface TaskSelection {
  requested?: Partial<ModelChoice>;
  effective?: {
    model_id?: string;
    model_options?: Record<string, ModelValue>;
    status?: string;
    confirmed_fields?: string[];
    field_sources?: Record<string, string>;
  };
}
export interface ModelCatalog {
  presentation_version: number;
  catalog_revision: string;
  instances: ProviderInstance[];
  defaults: Omit<ModelChoice, "catalog_revision"> | null;
}
export interface ToolActivity extends ContentReference {
  id: string;
  activity_id: string;
  task_id?: string;
  group_id?: string;
  parent_id?: string;
  name: string;
  label: string;
  status: "running" | "completed" | "failed" | "interrupted" | "incomplete";
  details?: unknown;
  error_code?: string;
  late_result?: boolean;
  observed_status?: string;
  counts_as_operation?: boolean;
  admission_refused?: boolean;
  handler_executed?: boolean;
  first_sequence: number;
  last_sequence: number;
}
export type HistoryItem =
  | ({ kind: "message"; task_id?: string; answer_id?: string } & Omit<
      Message,
      "taskId" | "sources"
    > & { sources?: Source[] })
  | ({ kind: "activity" } & ToolActivity)
  | {
      kind: "event";
      id: string;
      first_sequence: number;
      last_sequence: number;
      task_id?: string;
      type: string;
      payload: Record<string, unknown>;
    };
export interface HistoryPage {
  presentation_version: number;
  snapshot_sequence: number;
  items: HistoryItem[];
  has_more: boolean;
  next_cursor: string | null;
  internal_identifiers?: string[];
  retention_state?: string;
}
export interface UsageReport {
  context?: ContextUsage;
  presentation_version: number;
  scope: Record<string, string | null>;
  usage: {
    status: string;
    input_tokens?: number | null;
    output_tokens?: number | null;
    cached_input_tokens?: number | null;
    reasoning_tokens?: number | null;
    source?: string | null;
    observed_at?: number | string | null;
  };
  cost: {
    status: string;
    amount?: number | null;
    currency?: string | null;
    source?: string | null;
    price_revision?: string | null;
  };
  quota: {
    status: string;
    windows: Record<string, unknown>[];
    observed_at?: number | string | null;
  };
  limits: string[];
}
export function isProductEvent(value: unknown): value is ProductEvent {
  if (!value || typeof value !== "object") return false;
  const e = value as Record<string, unknown>;
  return (
    Number.isSafeInteger(e.sequence) &&
    Number(e.sequence) > 0 &&
    typeof e.type === "string" &&
    typeof e.session_id === "string" &&
    !!e.payload &&
    typeof e.payload === "object" &&
    !Array.isArray(e.payload)
  );
}
