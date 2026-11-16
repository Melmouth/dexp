import type { ContextPreflight, ContextUsage, ProductEvent } from "./contracts";
const count = (v: unknown, positive = false): v is number =>
  typeof v === "number" && Number.isSafeInteger(v) && v >= (positive ? 1 : 0);
export function contextFromEvent(event: ProductEvent): ContextUsage | null {
  const p = event.payload;
  if (
    !["reported", "compacting", "awaiting_update"].includes(String(p.status)) ||
    typeof p.source !== "string" ||
    !p.source ||
    p.source.length > 100
  )
    return null;
  const reported = p.status === "reported";
  const used = reported && count(p.used_tokens) ? p.used_tokens : null;
  const maximum = reported && count(p.max_tokens, true) ? p.max_tokens : null;
  const explicit = [
    "provider_reported",
    "codex.native",
    "qualified_native_catalog",
    "application_context_policy",
  ].includes(String(p.threshold_source));
  const threshold =
    reported &&
    explicit &&
    count(p.compact_at_tokens, true) &&
    (maximum === null || p.compact_at_tokens <= maximum)
      ? p.compact_at_tokens
      : null;
  if (reported && used === null && maximum === null) return null;
  return {
    status: p.status as ContextUsage["status"],
    scope: "conversation",
    used_tokens: used,
    max_tokens: maximum,
    compact_at_tokens: threshold,
    threshold_source: threshold === null ? null : String(p.threshold_source),
    source: p.source,
    observed_at: event.created_at || null,
    sequence: event.sequence,
    ...(typeof p.model_id === "string" && p.model_id.length <= 256
      ? { model_id: p.model_id }
      : {}),
    ...(typeof p.provider_instance_id === "string" &&
    p.provider_instance_id.length <= 128
      ? { provider_instance_id: p.provider_instance_id }
      : {}),
  };
}
export function preflightFromEvent(
  event: ProductEvent,
): ContextPreflight | null {
  const p = event.payload;
  if (
    p.source !== "api.preflight" ||
    p.status !== "estimated" ||
    !count(p.estimated_input_tokens) ||
    typeof p.estimate_method !== "string" ||
    !p.estimate_method ||
    p.estimate_method.length > 160 ||
    typeof p.estimate_exact !== "boolean"
  )
    return null;
  const maximum = count(p.max_tokens, true) ? p.max_tokens : null;
  const limit = count(p.input_limit) ? p.input_limit : null;
  if (maximum !== null && limit !== null && limit > maximum) return null;
  if (
    count(p.removed_units) &&
    count(p.total_units) &&
    p.removed_units > p.total_units
  )
    return null;
  return {
    status: "estimated",
    scope: "request",
    source: "api.preflight",
    estimated_input_tokens: p.estimated_input_tokens,
    estimate_method: p.estimate_method,
    estimate_exact: p.estimate_exact,
    max_tokens: maximum,
    input_limit: limit,
    observed_at: event.created_at || null,
    sequence: event.sequence,
    ...(count(p.removed_units) ? { removed_units: p.removed_units } : {}),
    ...(count(p.total_units) ? { total_units: p.total_units } : {}),
    ...(typeof p.model_id === "string" &&
    p.model_id.length > 0 &&
    p.model_id.length <= 256
      ? { model_id: p.model_id }
      : {}),
    ...(typeof p.provider_instance_id === "string" &&
    p.provider_instance_id.length > 0 &&
    p.provider_instance_id.length <= 128
      ? { provider_instance_id: p.provider_instance_id }
      : {}),
  };
}
export function contextRemaining(context?: ContextUsage | null): number | null {
  if (
    !context ||
    context.status !== "reported" ||
    !count(context.used_tokens) ||
    !count(context.compact_at_tokens, true)
  )
    return null;
  return Math.max(0, context.compact_at_tokens - context.used_tokens);
}
export const shortTokens = (value: number) =>
  new Intl.NumberFormat("fr-FR", {
    notation: "compact",
    maximumFractionDigits: 1,
  }).format(value);
