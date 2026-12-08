import type { Identity } from "./contracts";

/** Opaque presentation namespace; never an authentication credential. */
export function identityScope(identity: Identity | null | undefined): string {
  return identity
    ? JSON.stringify([identity.tenant_id ?? "", identity.user_id])
    : "";
}

export function workspaceScope(
  identity: Identity | null | undefined,
  workspaceId: string | undefined,
): string {
  return JSON.stringify([identityScope(identity), workspaceId ?? ""]);
}

export type IdentityNotice = { type: "identity-invalidated"; version: 1 };
export const IDENTITY_NOTICE: IdentityNotice = {
  type: "identity-invalidated",
  version: 1,
};

/** Tabs exchange invalidations only, without account names or credentials. */
export function isIdentityNotice(value: unknown): value is IdentityNotice {
  if (!value || typeof value !== "object") return false;
  const notice = value as Record<string, unknown>;
  return notice.type === "identity-invalidated" && notice.version === 1;
}
