import type { Account, ModelCatalog, ProviderStatus } from "./contracts";
import { accountKey, selectableAccounts } from "./accounts";

export interface WorkConnection {
  id: string;
  label: string;
  provider: string;
  kind: "native" | "api";
  account_id?: string;
  connection_id?: string;
  provider_instance_id?: string;
  status: string;
  enabled: boolean;
  reason?: string;
}

export function connectionReason(code?: string): string {
  if (!code) return "Connexion indisponible.";
  if (/auth|login|reauthentication/.test(code)) return "Reconnectez ce compte.";
  if (/quota|rate_limit/.test(code)) return "Limite du fournisseur atteinte.";
  if (/secret|credential/.test(code))
    return "La connexion doit être configurée par l’administrateur.";
  if (/qualif|catalog|version|profile/.test(code))
    return "Cette intégration doit être vérifiée par l’administrateur.";
  if (/disabled|configured/.test(code))
    return "Cette connexion doit être activée par l’administrateur.";
  if (/network|timeout/.test(code))
    return "Le fournisseur est momentanément injoignable.";
  return "Cette connexion est indisponible. Contactez l’administrateur.";
}

/** Visibility, authentication and execution admission are separate states. */
export function workConnections(
  accounts: Account[],
  workspace: string,
  providers: ProviderStatus[],
  catalog: ModelCatalog | null,
  deploymentMode?: string,
): WorkConnection[] {
  const admitted = new Set(
    selectableAccounts(accounts, workspace, providers, deploymentMode).map(
      accountKey,
    ),
  );
  const native = accounts
    .filter((a) => {
      const scope = (a as Account & { workspace_id?: string }).workspace_id;
      return !scope || scope === workspace;
    })
    .map((account): WorkConnection => {
      const provider = providers.find((p) => p.id === account.provider);
      const enabled = admitted.has(accountKey(account));
      const reason =
        account.status === "needs_reauthentication" ||
        account.status === "disconnected"
          ? "login_required"
          : provider?.reason;
      return {
        id: "native:" + accountKey(account),
        kind: "native",
        provider: account.provider,
        account_id: account.account_id,
        label: account.label ?? account.provider,
        status: account.status ?? "unknown",
        enabled,
        reason: enabled ? undefined : reason,
      };
    });
  const api = (catalog?.instances ?? [])
    .filter((i) => i.connection_mode === "enterprise_api")
    .map((instance): WorkConnection => ({
      id: "api:" + instance.id,
      kind: "api",
      provider: instance.driver_kind,
      provider_instance_id: instance.id,
      connection_id: instance.connection_id ?? instance.id,
      label: instance.label,
      status: instance.status,
      enabled:
        instance.status === "ready" && instance.models.some((m) => m.qualified),
      reason: instance.reason,
    }));
  return [...api, ...native];
}

export function connectionCatalog(
  catalog: ModelCatalog | null,
  connection?: WorkConnection,
): ModelCatalog | null {
  if (!catalog || !connection) return catalog;
  return {
    ...catalog,
    instances: catalog.instances.filter((instance) =>
      connection.kind === "api"
        ? instance.id === connection.provider_instance_id
        : instance.connection_mode === "native_subscription" &&
          instance.driver_kind === connection.provider,
    ),
  };
}

/** Respect the operator default when available; adding API must not change native billing implicitly. */
export function defaultWorkConnection(
  choices: WorkConnection[],
  catalog: ModelCatalog | null,
): string {
  const instance = catalog?.defaults?.provider_instance_id;
  const preferred =
    instance &&
    choices.find(
      (choice) =>
        choice.enabled &&
        connectionCatalog(catalog, choice)?.instances.some(
          (candidate) => candidate.id === instance,
        ),
    );
  return (
    (preferred || choices.find((choice) => choice.enabled) || choices[0])?.id ??
    ""
  );
}
