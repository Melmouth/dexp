import {
  documentContentPath,
  type ConversationOutput,
  type MessageDocument,
} from "./documents";

export interface DocumentDownload {
  url: string;
  name?: string;
}

/** undefined is an ordinary link, null is an unavailable document reference. */
export type ConversationDocumentLink = DocumentDownload | null | undefined;

const canonicalArtifact = /^\/api\/v1\/artifacts\/([a-f0-9]{32})\/content$/;
const canonicalDocument = /^\/api\/v1\/documents\/([a-f0-9]{32})\/content$/;
const inputDocument = /^input\/([a-f0-9]{32})\.(csv|xlsx|md|pdf)$/i;
const controlCharacters = /[\u0000-\u001f\u007f\\]/;

function safeRelativePath(value: string): string | null {
  let decoded: string;
  try {
    decoded = decodeURIComponent(value);
  } catch {
    return null;
  }
  if (controlCharacters.test(decoded)) return null;
  const path = decoded.replace(/^\.\//, "").replace(/^\//, "");
  if (path.split("/").some((part) => !part || part.startsWith(".")))
    return null;
  return path;
}

function selectOutput(
  candidates: readonly ConversationOutput[],
  taskId?: string,
): ConversationOutput | undefined {
  if (candidates.length > 1 && candidates.some((item) => !item.path))
    return undefined;
  const scoped = taskId
    ? candidates.filter((item) => item.task_id === taskId)
    : [];
  const selected = scoped.length ? scoped : candidates;
  if (selected.length === 1) return selected[0];
  if (new Set(selected.map((item) => item.path)).size !== 1) return undefined;
  if (!scoped.length) return undefined;
  const versioned = scoped.filter(
    (item) => Number.isSafeInteger(item.path_version) && item.path_version! > 0,
  );
  if (versioned.length !== scoped.length) return undefined;
  return versioned.reduce((latest, item) =>
    item.path_version! > latest.path_version! ? item : latest,
  );
}

/** Resolve only the current conversation's server-authorized document inventory. */
export function conversationDocumentLink(
  href: string,
  origin: string,
  outputs: readonly ConversationOutput[],
  inputs: readonly MessageDocument[] = [],
  taskId?: string,
): ConversationDocumentLink {
  let path = href;
  if (/^(?:https?:)?\/\//i.test(href)) {
    let parsed: URL;
    try {
      parsed = new URL(href, origin);
    } catch {
      return undefined;
    }
    if (parsed.origin !== origin || parsed.username || parsed.password)
      return undefined;
    if (parsed.search || parsed.hash)
      return /^(?:\/(?:input|output)\/|\/api\/v1\/(?:artifacts|documents)\/)/.test(
        parsed.pathname,
      )
        ? null
        : undefined;
    path = parsed.pathname;
  }
  const artifact = canonicalArtifact.exec(path);
  if (artifact) {
    const output = outputs.find((item) => item.id === artifact[1]);
    return output ? { url: output.url, name: output.name } : null;
  }
  const document = canonicalDocument.exec(path);
  if (document) {
    const input = inputs.find((item) => item.id === document[1]);
    const referenced = outputs.some(
      (item) => item.source_document_id === document[1],
    );
    return input || referenced
      ? { url: documentContentPath(document[1]!), name: input?.name }
      : null;
  }
  if (/^\/?api\/v1\/(?:artifacts|documents)\//.test(path)) return null;

  const relative = safeRelativePath(path);
  const isFilePath = /^(?:\.\/|\/)?(?:input|output)(?:\/|%2f)/i.test(path);
  const bareKnownFile =
    relative !== null &&
    !relative.includes("/") &&
    (outputs.some((item) => item.name === relative) ||
      inputs.some((item) => item.name === relative));
  if (!isFilePath && !bareKnownFile) return undefined;
  if (!relative || relative.includes("?") || relative.includes("#"))
    return null;
  if (relative.startsWith("input/")) {
    const match = inputDocument.exec(relative);
    if (!match) return null;
    const input = inputs.find(
      (item) => item.id === match[1] && item.format === match[2]!.toLowerCase(),
    );
    if (input) return { url: documentContentPath(input.id), name: input.name };
    return outputs.some((item) => item.source_document_id === match[1])
      ? { url: documentContentPath(match[1]!) }
      : null;
  }
  const candidates = outputs.filter((item) =>
    bareKnownFile
      ? item.name === relative
      : item.path === relative ||
        (!item.path && relative === `output/${item.name}`),
  );
  const inputMatches = bareKnownFile
    ? [
        ...new Map(
          inputs
            .filter((item) => item.name === relative)
            .map((item) => [item.id, item]),
        ).values(),
      ]
    : [];
  // A bare name cannot distinguish an input from an output, even in one task.
  if (candidates.length && inputMatches.length) return null;
  const output = selectOutput(candidates, taskId);
  if (output) return { url: output.url, name: output.name };
  if (inputMatches.length === 1)
    return {
      url: documentContentPath(inputMatches[0]!.id),
      name: inputMatches[0]!.name,
    };
  return null;
}
