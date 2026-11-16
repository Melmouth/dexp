export interface ObjectAnnotation {
  id: string;
  category?: string;
  kind?: string;
  content?: string;
  text?: string;
  status?: string;
  certification_status?: string;
}
export interface ObjectReference {
  id: string;
  session_id: string;
  resource: string;
  kind: string;
  name: string;
  source: string;
  namespace?: string;
  description?: string;
  comment?: string;
  observed_at?: number | string;
  current_observed_at?: number | string;
  current_status?: string;
  sha256?: string;
  status: string;
  columns?: (
    | { name: string; type?: string; description?: string; comment?: string }
    | string
  )[];
  annotations?: ObjectAnnotation[];
  annotation_counts?: Record<string, number>;
  sample_available: boolean;
  url: string;
  sample_url?: string;
}
export interface ObjectSample {
  reference_id: string;
  columns: (string | { name: string })[];
  rows: (unknown[] | Record<string, unknown>)[];
  truncated: boolean;
  observed_at?: number | string;
}
export function objectReferencePath(
  value: string,
  origin: string,
): string | null {
  try {
    const url = new URL(value, origin);
    if (url.origin !== origin || url.username || url.password) return null;
    if (
      /^\/api\/v1\/object-references\/[a-zA-Z0-9_-]+$/.test(url.pathname) &&
      !url.search
    )
      return url.pathname;
    if (
      /^\/api\/v1\/sessions\/[^/]+\/object-references\/inspect$/.test(
        url.pathname,
      ) &&
      url.searchParams.has("resource")
    )
      return url.pathname + url.search;
    return null;
  } catch {
    return null;
  }
}
export function sourceReferenceUrl(
  source: { url?: string; reference_id?: string; resource?: string },
  sessionId?: string,
): string | undefined {
  if (source.reference_id && /^[a-zA-Z0-9_-]+$/.test(source.reference_id))
    return `/api/v1/object-references/${encodeURIComponent(source.reference_id)}`;
  if (source.resource && sessionId)
    return `/api/v1/sessions/${encodeURIComponent(sessionId)}/object-references/inspect?resource=${encodeURIComponent(source.resource)}`;
  if (typeof source.url !== "string") return undefined;
  if (/^\/api\/v1\/object-references\/[a-zA-Z0-9_-]+$/.test(source.url))
    return source.url;
  try {
    const url = new URL(source.url);
    if (url.username || url.password) return undefined;
    if (
      url.protocol === "https:" ||
      (url.protocol === "http:" &&
        ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname))
    )
      return url.href;
  } catch {
    /* Unknown text is never an executable link. */
  }
  return undefined;
}
