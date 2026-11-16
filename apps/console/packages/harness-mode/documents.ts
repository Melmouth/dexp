import type { Message } from "./contracts";

export interface MessageDocument {
  id: string;
  name: string;
  format: "csv" | "xlsx" | "md" | "pdf";
}
export interface ConversationDocument extends MessageDocument {
  session_id: string;
  sha256: string;
  bytes: number;
  version: number;
  direction: "input";
  upload_status: string;
  extraction_status: "queued" | "running" | "ready" | "failed";
  error_code: string | null;
  created_at: number;
  url: string;
  extraction_url: string;
}
export interface ConversationOutput {
  id: string;
  name: string;
  bytes: number;
  url: string;
  sha256?: string;
  task_id?: string | null;
  path?: string | null;
  path_version?: number | null;
  media_type?: string | null;
  source_document_id?: string | null;
  source_artifact_id?: string | null;
  source_sha256?: string | null;
}
export interface ConversationOutputGroup {
  key: string;
  current: ConversationOutput;
  previous: ConversationOutput[];
  sourcePrevious: ConversationOutput[];
}
export interface DocumentList {
  documents: ConversationDocument[];
  outputs: ConversationOutput[];
  next_offset: number | null;
}
export interface ExtractionSegment {
  text: string;
  locator: { kind: string; [key: string]: unknown };
}
export interface DocumentExtraction {
  document_id: string;
  status: string;
  error_code: string | null;
  parser_version: string;
  segments: ExtractionSegment[];
  truncated: boolean;
  next_offset: number | null;
}
export function documentContentPath(id: string): string {
  return `/api/v1/documents/${encodeURIComponent(id)}/content`;
}
const documentId = /^[a-f0-9]{32}$/;
export function safeArtifactPath(path: unknown): string | null {
  return typeof path === "string" &&
    /^\/api\/v1\/artifacts\/[a-f0-9]{32}\/content$/.test(path)
    ? path
    : null;
}
export function messageDocuments(value: unknown): MessageDocument[] {
  if (!Array.isArray(value)) return [];
  return value
    .slice(0, 20)
    .filter(
      (item): item is MessageDocument =>
        item != null &&
        typeof item === "object" &&
        typeof item.id === "string" &&
        documentId.test(item.id) &&
        typeof item.name === "string" &&
        item.name.length > 0 &&
        ["csv", "xlsx", "md", "pdf"].includes(item.format),
    );
}
export function conversationOutputs(value: unknown): ConversationOutput[] {
  if (!Array.isArray(value)) return [];
  const outputs = new Map<string, ConversationOutput>();
  for (const item of value) {
    if (
      !item ||
      typeof item.id !== "string" ||
      !documentId.test(item.id) ||
      typeof item.name !== "string" ||
      !item.name ||
      !Number.isSafeInteger(item.bytes) ||
      item.bytes < 0 ||
      item.url !== `/api/v1/artifacts/${item.id}/content`
    )
      continue;
    outputs.set(item.id, item);
  }
  return [...outputs.values()];
}
export function outputSource(
  item: ConversationOutput,
  items: ReadonlyMap<string, ConversationOutput>,
) {
  if (
    !conversationOutputs([item]).length ||
    !item.name.toLowerCase().endsWith(".pdf") ||
    (item.source_document_id && item.source_artifact_id)
  )
    return null;
  if (
    typeof item.source_document_id === "string" &&
    documentId.test(item.source_document_id)
  )
    return {
      path: documentContentPath(item.source_document_id),
      name: undefined,
    };
  if (
    typeof item.source_artifact_id === "string" &&
    documentId.test(item.source_artifact_id) &&
    item.source_artifact_id !== item.id
  ) {
    const [source] = conversationOutputs([items.get(item.source_artifact_id)]);
    if (
      source?.name.toLowerCase().endsWith(".md") &&
      (item.source_sha256 == null ||
        (/^[a-f0-9]{64}$/.test(item.source_sha256) &&
          item.source_sha256 === source.sha256))
    )
      return { path: source.url, name: source.name };
  }
  return null;
}

function versionedPath(item: ConversationOutput): string | null {
  if (
    typeof item.path !== "string" ||
    !item.path.startsWith("output/") ||
    /[\\\u0000-\u001f\u007f]/.test(item.path) ||
    !Number.isSafeInteger(item.path_version) ||
    (item.path_version ?? 0) < 1
  )
    return null;
  const parts = item.path.split("/");
  return parts.at(-1) === item.name &&
    parts.every((part) => part.length > 0 && !part.startsWith("."))
    ? item.path
    : null;
}

/** Project only the supplied conversation/turn; source lookup never selects a newer version. */
export function groupConversationOutputs(
  items: readonly ConversationOutput[],
  allOutputs: readonly ConversationOutput[] = items,
): ConversationOutputGroup[] {
  const validated = conversationOutputs(items);
  const sources = new Map(
    conversationOutputs(allOutputs).map((item) => [item.id, item]),
  );
  const byPath = new Map<string, ConversationOutput[]>();
  for (const item of validated) {
    const path = versionedPath(item);
    const key = path ? `path:${path}` : `id:${item.id}`;
    const versions = byPath.get(key);
    if (versions) versions.push(item);
    else byPath.set(key, [item]);
  }
  const groups: ConversationOutputGroup[] = [];
  for (const [key, versions] of byPath) {
    // Inconsistent metadata must not silently hide a downloadable publication.
    if (
      new Set(versions.map((item) => item.path_version)).size !==
      versions.length
    ) {
      groups.push(
        ...versions.map((current) => ({
          key: `id:${current.id}`,
          current,
          previous: [],
          sourcePrevious: [],
        })),
      );
      continue;
    }
    const ordered = [...versions].sort(
      (a, b) => (b.path_version ?? 0) - (a.path_version ?? 0),
    );
    groups.push({
      key,
      current: ordered[0]!,
      previous: ordered.slice(1),
      sourcePrevious: [],
    });
  }
  const byHead = new Map(groups.map((group) => [group.current.id, group]));
  const attached = new Set<string>();
  for (const group of groups) {
    const sourceId = group.current.source_artifact_id;
    const sourceGroup = sourceId ? byHead.get(sourceId) : undefined;
    if (sourceGroup && outputSource(group.current, sources)) {
      group.sourcePrevious = sourceGroup.previous;
      attached.add(sourceGroup.key);
    }
  }
  return groups.filter((group) => !attached.has(group.key));
}

export function matchingOutputGroups(
  groups: readonly ConversationOutputGroup[],
  query: string,
  allOutputs: ReadonlyMap<string, ConversationOutput>,
): ConversationOutputGroup[] {
  const needle = query.trim().toLocaleLowerCase();
  return groups.filter((group) =>
    [group.current, ...group.previous, ...group.sourcePrevious].some(
      (item) =>
        item.name.toLocaleLowerCase().includes(needle) ||
        outputSource(item, allOutputs)
          ?.name?.toLocaleLowerCase()
          .includes(needle),
    ),
  );
}
export function outputsByMessage(
  messages: readonly Message[],
  items: readonly ConversationOutput[],
) {
  const finalByTask = new Map<string, Message>();
  for (const message of messages) {
    if (
      !message.taskId ||
      message.role !== "assistant" ||
      message.channel !== "final" ||
      !message.complete
    )
      continue;
    const previous = finalByTask.get(message.taskId);
    if (
      !previous ||
      (message.last_sequence ?? 0) > (previous.last_sequence ?? 0)
    )
      finalByTask.set(message.taskId, message);
  }
  const byMessage = new Map<string, ConversationOutput[]>();
  for (const item of items) {
    const message = item.task_id ? finalByTask.get(item.task_id) : undefined;
    if (!message) continue;
    const group = byMessage.get(message.id);
    if (group) group.push(item);
    else byMessage.set(message.id, [item]);
  }
  return byMessage;
}
export function formatBytes(size: number): string {
  if (size < 1024) return `${size} o`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} Ko`;
  return `${(size / 1024 / 1024).toFixed(1)} Mo`;
}
export interface DocumentFormat {
  format: string;
  max_bytes: number;
  notes: string[];
  text_encoding?: string;
  ocr?: boolean;
}
export function documentValidation(
  file: { name: string; size: number },
  formats?: DocumentFormat[],
): string | null {
  const format = file.name.split(".").at(-1)?.toLowerCase();
  if (!format || !["csv", "xlsx", "md", "pdf"].includes(format))
    return "Formats acceptés : XLSX, CSV, MD et PDF.";
  if (!file.size) return "Le fichier est vide.";
  const maximum =
    formats?.find((f) => f.format === format)?.max_bytes ??
    (format === "csv"
      ? 50 * 1024 ** 2
      : format === "xlsx"
        ? 30 * 1024 ** 2
        : format === "md"
          ? 8 * 1024 ** 2
          : 64 * 1024 ** 2);
  return file.size > maximum
    ? "Ce fichier dépasse la limite autorisée pour son format."
    : null;
}
