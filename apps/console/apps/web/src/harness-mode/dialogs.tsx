import { useState, useRef, useEffect, type ReactNode } from "react";
import { ProviderModelPicker } from "../components/chat/ProviderModelPicker";
import { ComposerModelEffort } from "../components/chat/ComposerModelEffort";
import { Dialog, DialogPopup } from "../components/ui/dialog";
import { Button } from "../components/ui/button";
import { ServiceError } from "../../../../packages/harness-mode/client";
import type {
  Decision,
  Account,
  ModelCatalog,
  ModelChoice,
  ServiceStatus,
  UsageReport,
} from "../../../../packages/harness-mode/contracts";
import {
  categoryLabel,
  safeLink,
} from "../../../../packages/harness-mode/presentation";
import { normalizedModelOptions } from "../../../../packages/harness-mode/model-choice";
import { modelUnavailableReason } from "../../../../packages/harness-mode/model-catalog";
import {
  connectionCatalog,
  connectionReason,
  workConnections,
  defaultWorkConnection,
} from "../../../../packages/harness-mode/connections";
import { api } from "./service";
const providerLabel = (provider: string) =>
  provider === "claude" ? "Claude" : provider === "codex" ? "Codex" : provider;
const labels: Record<string, string> = {
  ready: "Disponible",
  available: "Disponible",
  production_authorized: "Autorisé, à vérifier",
  pilot_authorized: "Pilote autorisé, à vérifier",
  qualification_only: "En qualification",
  unqualified: "À qualifier",
  disabled: "Désactivé",
  not_configured: "À configurer",
  blocked: "Indisponible",
  private_local_demo: "Démo privée locale",
};
const canUse = (status?: string, deploymentMode?: string) =>
  ["ready", "available", "production_authorized", "pilot_authorized"].includes(
    status ?? "",
  ) ||
  (status === "private_local_demo" && deploymentMode === "private_local_demo");
export function Consent({
  decision: d,
  now,
  onDecide,
  canDecide = true,
}: {
  decision: Decision;
  now: number;
  canDecide?: boolean;
  onDecide: (
    d: Decision,
    choice: "accept" | "decline" | "cancel",
  ) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const pending = d.status === "pending" && d.expires_at * 1000 > now;
  const choose = async (c: "accept" | "decline") => {
    setBusy(true);
    try {
      await onDecide(d, c);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="consent-card" aria-label="Confirmation de l’action">
      <div className="knowledge-heading">
        <span>◇</span>
        <strong>VOTRE ACCORD EST NÉCESSAIRE</strong>
      </div>
      <p>Vérifiez le contenu complet de l’action avant de confirmer.</p>
      <ConfirmationContent content={d.content} />
      {pending && canDecide ? (
        <div className="card-actions">
          <span>L’accord concerne uniquement cette action.</span>
          <Button
            variant="outline"
            disabled={busy}
            onClick={() => void choose("decline")}
          >
            Refuser
          </Button>
          <Button disabled={busy} onClick={() => void choose("accept")}>
            Confirmer cette action
          </Button>
        </div>
      ) : (
        <p className="quiet">
          {pending && !canDecide
            ? "La confirmation est attendue du membre à l’origine de l’analyse."
            : d.status === "accept"
              ? "Action confirmée."
              : d.status === "decline"
                ? "Action refusée."
                : d.status === "pending"
                  ? "La demande a expiré."
                  : "Cette demande n’est plus active."}
        </p>
      )}
    </section>
  );
}
function ConfirmationContent({ content }: { content: unknown }) {
  if (
    content &&
    typeof content === "object" &&
    "message" in content &&
    typeof (content as { message: unknown }).message === "string"
  )
    return (
      <>
        <pre className="confirmation-content">
          {(content as { message: string }).message}
        </pre>
      </>
    );
  if (
    content &&
    typeof content === "object" &&
    "action" in content &&
    "text" in content
  ) {
    const c = content as Record<string, unknown>;
    return (
      <div className="confirmation-content">
        <strong>{String(c.action)}</strong>
        {typeof c.category === "string" && <p>{categoryLabel(c.category)}</p>}
        <p>{String(c.text)}</p>
        {Object.keys(c).some(
          (k) => !["action", "category", "text"].includes(k),
        ) && <pre>{JSON.stringify(c, null, 2)}</pre>}
      </div>
    );
  }
  return (
    <pre className="confirmation-content">
      {typeof content === "string" ? content : JSON.stringify(content, null, 2)}
    </pre>
  );
}
export function NewConversation({
  purpose = "new",
  initialWorkspaceId,
  workspaces,
  accounts,
  providers,
  deploymentMode,
  onClose,
  onCreate,
  onRefresh,
}: {
  purpose?: "new" | "continue";
  initialWorkspaceId?: string;
  workspaces: {
    id: string;
    label?: string;
    role?: string;
    permissions?: string[];
  }[];
  accounts: Account[];
  providers: ServiceStatus["providers"];
  deploymentMode?: string;
  onClose: () => void;
  onCreate: (
    w: string,
    p: string,
    a: string,
    selection?: ModelChoice,
    connectionId?: string,
  ) => Promise<void>;
  onRefresh: () => Promise<void>;
}) {
  const [workspace, setWorkspace] = useState(
      workspaces.find((workspace) => workspace.id === initialWorkspaceId)?.id ??
        workspaces[0]?.id ??
        "",
    ),
    [account, setAccount] = useState(""),
    [busy, setBusy] = useState(false);
  const workspacePermissions = workspaces.find(
    (item) => item.id === workspace,
  )?.permissions;
  const canUseConnection =
    workspacePermissions === undefined ||
    workspacePermissions.includes("connection.use");
  const [providerLogin, setProviderLogin] = useState<{
    login_id: string;
    provider: string;
    status: string;
    auth_url?: string;
    user_code?: string;
    message?: string;
    operation?: "connect" | "disconnect";
    cancelRequested?: boolean;
  } | null>(null);
  const [modelCatalog, setModelCatalog] = useState<ModelCatalog | null>(null),
    [modelChoice, setModelChoice] = useState<ModelChoice | null>(null),
    [catalogError, setCatalogError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    setModelCatalog(null);
    setModelChoice(null);
    setCatalogError("");
    if (!workspace) return;
    void api
      .request<ModelCatalog>(
        `/api/v1/model-catalog?workspace_id=${encodeURIComponent(workspace)}`,
        { signal: controller.signal },
      )
      .then((c) => {
        if (controller.signal.aborted) return;
        setModelCatalog(c);
        if (c.defaults)
          setModelChoice({
            ...c.defaults,
            catalog_revision: c.catalog_revision,
          });
      })
      .catch((e) => {
        if (!controller.signal.aborted)
          setCatalogError(
            e instanceof Error ? e.message : "Catalogue indisponible.",
          );
      });
    return () => controller.abort();
  }, [workspace]);
  const [loginError, setLoginError] = useState("");
  const [creationError, setCreationError] = useState("");
  const creating = useRef(false);
  async function beginProviderLogin(provider: string) {
    if (!canUseConnection) return;
    setLoginError("");
    setBusy(true);
    try {
      const result = await api.request<{
        login_id: string;
        status: string;
        auth_url?: string;
        user_code?: string;
        message?: string;
      }>(`/api/v1/providers/${provider}/login`, {
        method: "POST",
        body: JSON.stringify({ workspace_id: workspace }),
      });
      setProviderLogin({ ...result, provider, operation: "connect" });
    } catch (e) {
      setLoginError(
        e instanceof ServiceError
          ? e.message
          : "La connexion au fournisseur est indisponible.",
      );
    } finally {
      setBusy(false);
    }
  }
  async function logoutProvider() {
    if (!canUseConnection) return;
    if (!selected) return;
    setLoginError("");
    setBusy(true);
    try {
      const result = await api.request<{
        status?: string;
        login_id?: string;
        message?: string;
      }>(`/api/v1/providers/${selected.provider}/logout`, {
        method: "POST",
        body: JSON.stringify({
          workspace_id: workspace,
          account_id: selected.account_id,
        }),
      });
      if (result.status === "pending" && result.login_id) {
        setProviderLogin({
          login_id: result.login_id,
          provider: selected.provider,
          status: "pending",
          operation: "disconnect",
        });
        return;
      }
      if (result.status !== "signed_out")
        throw new Error("Déconnexion non confirmée.");
      setProviderLogin(null);
      await onRefresh();
    } catch (e) {
      setLoginError(
        e instanceof ServiceError
          ? e.message
          : "La déconnexion du compte n’a pas été confirmée.",
      );
    } finally {
      setBusy(false);
    }
  }
  async function openProviderLogin() {
    const value = providerLogin?.auth_url;
    if (!value) return;
    const target = safeLink(value, window.location.origin);
    if (!target || new URL(target).protocol !== "https:") {
      setLoginError("Le lien de connexion n’est pas valide.");
      return;
    }
    try {
      if (window.harnessDesktop)
        await window.harnessDesktop.openExternal(target);
      else window.open(target, "_blank", "noopener,noreferrer");
    } catch {
      setLoginError(
        "L’ouverture de cette page doit être autorisée dans le profil de l’application. Contactez votre administrateur.",
      );
    }
  }
  async function cancelProviderLogin() {
    if (!providerLogin) return;
    try {
      const result = await api.request<{ status: string; message?: string }>(
        `/api/v1/providers/${providerLogin.provider}/login/${encodeURIComponent(providerLogin.login_id)}/cancel`,
        { method: "POST" },
      );
      setProviderLogin({
        ...providerLogin,
        ...result,
        cancelRequested: result.status === "pending",
      });
    } catch (e) {
      setLoginError(
        e instanceof ServiceError
          ? e.message
          : "La demande d’arrêt n’a pas pu être transmise.",
      );
    }
  }
  useEffect(() => {
    if (!providerLogin || providerLogin.status !== "pending") return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const result = await api.request<{ status: string; message?: string }>(
          `/api/v1/providers/${providerLogin!.provider}/login/${encodeURIComponent(providerLogin!.login_id)}`,
          { signal: controller.signal },
        );
        if (controller.signal.aborted) return;
        setProviderLogin((previous) =>
          previous ? { ...previous, ...result } : null,
        );
        if (result.status === "connected" || result.status === "disconnected") {
          await onRefresh();
          return;
        }
        if (result.status !== "pending") return;
      } catch (e) {
        if (controller.signal.aborted) return;
        if (
          e instanceof ServiceError &&
          [401, 403, 404, 409, 503].includes(e.status)
        ) {
          setLoginError(e.message);
          setProviderLogin((previous) =>
            previous ? { ...previous, status: "failed" } : null,
          );
          return;
        }
        setLoginError("Connexion interrompue ; vérification en cours.");
      }
      if (!controller.signal.aborted) timer = setTimeout(poll, 1500);
    }
    timer = setTimeout(poll, 1000);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [providerLogin?.login_id, providerLogin?.status]);
  const choices = workConnections(
    accounts,
    workspace,
    providers,
    modelCatalog,
    deploymentMode,
  );
  const selected = choices.find((a) => a.id === account);
  const accountCatalog = connectionCatalog(modelCatalog, selected);
  const modelReady = Boolean(
    accountCatalog?.instances.some(
      (instance) =>
        instance.id === modelChoice?.provider_instance_id &&
        instance.models.some(
          (model) =>
            model.id === modelChoice?.model_id &&
            modelUnavailableReason(instance, model) === null,
        ),
    ),
  );
  useEffect(() => {
    if (!selected || !modelCatalog) return;
    const allowed = connectionCatalog(modelCatalog, selected)?.instances ?? [];
    const current = allowed.find(
      (instance) => instance.id === modelChoice?.provider_instance_id,
    );
    if (
      current?.models.some(
        (model) =>
          model.id === modelChoice?.model_id &&
          modelUnavailableReason(current, model) === null,
      )
    )
      return;
    const administeredDefault = modelCatalog.defaults;
    const preferredInstance = allowed.find(
      (instance) =>
        instance.id === administeredDefault?.provider_instance_id &&
        instance.models.some(
          (model) =>
            model.id === administeredDefault.model_id &&
            modelUnavailableReason(instance, model) === null,
        ),
    );
    const instance =
      preferredInstance ??
      allowed.find((instance) =>
        instance.models.some(
          (model) => modelUnavailableReason(instance, model) === null,
        ),
      );
    const preferredModel = preferredInstance?.models.find(
      (model) => model.id === administeredDefault?.model_id,
    );
    const model =
      preferredModel ??
      instance?.models.find(
        (model) =>
          model.is_default && modelUnavailableReason(instance, model) === null,
      ) ??
      instance?.models.find(
        (model) => modelUnavailableReason(instance, model) === null,
      );
    setModelChoice(
      instance && model
        ? {
            provider_instance_id: instance.id,
            model_id: model.id,
            model_options: normalizedModelOptions(
              model.options,
              preferredModel ? (administeredDefault?.model_options ?? {}) : {},
            ),
            catalog_revision: modelCatalog.catalog_revision,
          }
        : null,
    );
  }, [selected?.id, modelCatalog]);

  useEffect(() => {
    if (!modelCatalog) return;
    if (!choices.some((a) => a.id === account))
      setAccount(defaultWorkConnection(choices, modelCatalog));
  }, [
    workspace,
    account,
    modelCatalog,
    JSON.stringify(choices.map((a) => [a.id, a.enabled])),
  ]);
  return (
    <BusinessDialog
      title={
        purpose === "continue"
          ? "Choisir ma connexion"
          : "Nouvelle conversation"
      }
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      <button
        className="modal-close"
        disabled={busy}
        onClick={onClose}
        aria-label="Fermer"
      >
        ×
      </button>
      <h2 id="new-title">
        {purpose === "continue"
          ? "Choisir ma connexion"
          : "Nouvelle conversation"}
      </h2>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (
            !selected?.enabled ||
            !modelChoice ||
            !modelReady ||
            busy ||
            creating.current ||
            workspaces.find((w) => w.id === workspace)?.role === "viewer"
          )
            return;
          creating.current = true;
          setCreationError("");
          setBusy(true);
          void onCreate(
            workspace,
            selected.provider,
            selected.account_id ?? "",
            modelChoice,
            selected.connection_id,
          )
            .catch((e) =>
              setCreationError(
                e instanceof ServiceError
                  ? e.message
                  : purpose === "continue"
                    ? "La connexion n’a pas pu être actualisée. Réessayez."
                    : "La conversation n’a pas pu être ouverte. Vérifiez la connexion puis réessayez.",
              ),
            )
            .finally(() => {
              creating.current = false;
              setBusy(false);
            });
        }}
      >
        {workspaces.length === 1 && choices.length === 1 && (
          <div className="conversation-context">
            <div className="conversation-context-row">
              <span>Espace</span>
              <strong>{workspaces[0].label ?? workspaces[0].id}</strong>
            </div>
            <div className="conversation-context-row">
              <span>Connexion IA</span>
              <strong>
                {choices[0].label ?? providerLabel(choices[0].provider)}
              </strong>
            </div>
          </div>
        )}
        {workspaces.length !== 1 && (
          <label>
            Espace de travail
            <select
              value={workspace}
              onChange={(e) => setWorkspace(e.target.value)}
              autoFocus
              disabled={
                !canUseConnection || busy || providerLogin?.status === "pending"
              }
            >
              {workspaces.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.label ?? w.id}
                </option>
              ))}
            </select>
          </label>
        )}
        {choices.length !== 1 && (
          <label>
            Connexion IA
            <select
              aria-label="Connexion"
              value={account}
              onChange={(e) => setAccount(e.target.value)}
              disabled={busy || !choices.length}
            >
              {!choices.length && (
                <option value="">Aucune connexion disponible</option>
              )}
              {choices.map((a) => {
                return (
                  <option key={a.id} value={a.id}>
                    {a.label} ·{" "}
                    {a.kind === "api" ? "API entreprise" : "Compte personnel"}
                    {a.enabled ? "" : " — indisponible"}
                  </option>
                );
              })}
            </select>
          </label>
        )}
        <div className="flex flex-wrap gap-2">
          <ProviderModelPicker
            catalog={accountCatalog}
            value={modelChoice}
            onChange={setModelChoice}
          />
          <ComposerModelEffort
            catalog={accountCatalog}
            value={modelChoice}
            onChange={setModelChoice}
          />
        </div>
        {selected && (
          <p className="quiet">
            {selected.kind === "api"
              ? "API d’entreprise · facturation à l’usage"
              : "Compte IA personnel · abonnement"}
          </p>
        )}
        {selected && !selected.enabled && (
          <p role="alert">{connectionReason(selected.reason)}</p>
        )}
        {catalogError && <p role="alert">{catalogError}</p>}
        {!choices.length && (
          <div className="alert info">
            {deploymentMode === "private_local_demo"
              ? "Connectez votre compte IA personnel."
              : "Aucune connexion autorisée n’est disponible pour cet espace."}
          </div>
        )}
        <details className="connection-settings" open={!choices.length}>
          <summary>Comptes IA personnels</summary>
          {selected?.kind === "native" && (
            <div className="account-actions">
              <button
                type="button"
                className="text-button"
                disabled={busy || providerLogin?.status === "pending"}
                onClick={() => void logoutProvider()}
              >
                Déconnecter ce compte IA
              </button>
            </div>
          )}
          <div className="provider-login-options">
            {providers
              .filter((p) => ["codex", "claude"].includes(p.id))
              .map((p) => (
                <Button
                  key={p.id}
                  variant="outline"
                  size="sm"
                  disabled={
                    !workspace ||
                    !canUseConnection ||
                    busy ||
                    providerLogin?.status === "pending" ||
                    !canUse(p.status, deploymentMode)
                  }
                  onClick={() => void beginProviderLogin(p.id)}
                >
                  Connecter mon compte {providerLabel(p.id)}
                </Button>
              ))}
          </div>
          {loginError && (
            <div className="alert error" role="alert">
              {loginError}
            </div>
          )}
          {providerLogin && (
            <section
              className="provider-login-status"
              aria-label="Connexion fournisseur"
            >
              <strong>{providerLabel(providerLogin.provider)}</strong>
              {providerLogin.status === "pending" &&
              (providerLogin.operation === "disconnect" ||
                providerLogin.cancelRequested) ? (
                <p role="status">
                  {providerLogin.operation === "disconnect"
                    ? "Déconnexion en cours…"
                    : "Annulation en cours…"}
                </p>
              ) : providerLogin.status === "pending" ? (
                <>
                  <p>
                    {providerLogin.auth_url
                      ? "Connectez-vous sur la page officielle du fournisseur, puis revenez ici."
                      : "Préparation de la connexion…"}
                  </p>
                  {providerLogin.user_code && (
                    <p className="device-code">
                      Code à saisir : <strong>{providerLogin.user_code}</strong>
                    </p>
                  )}
                  <div className="card-actions">
                    <Button
                      size="sm"
                      onClick={() => void openProviderLogin()}
                      disabled={!providerLogin.auth_url}
                    >
                      Continuer dans le navigateur
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => void cancelProviderLogin()}
                    >
                      Annuler la connexion
                    </Button>
                  </div>
                </>
              ) : (
                <p>
                  {providerLogin.status === "connected"
                    ? "Compte connecté. Vous pouvez le sélectionner ci-dessus."
                    : providerLogin.status === "disconnected"
                      ? "Compte déconnecté."
                      : providerLogin.status === "cancelled"
                        ? "Connexion annulée."
                        : (providerLogin.message ??
                          "La connexion n’a pas été terminée.")}
                </p>
              )}
            </section>
          )}
        </details>
        {creationError && (
          <p className="dialog-error" role="alert">
            {creationError}
          </p>
        )}
        <div className="modal-actions">
          <Button variant="outline" disabled={busy} onClick={onClose}>
            Annuler
          </Button>
          <Button
            type="submit"
            disabled={
              !workspace ||
              !canUseConnection ||
              !selected?.enabled ||
              !modelChoice ||
              !modelReady ||
              busy ||
              workspaces.find((w) => w.id === workspace)?.role === "viewer"
            }
          >
            {busy
              ? "En cours…"
              : purpose === "continue"
                ? "Utiliser cette connexion"
                : "Ouvrir la conversation"}
          </Button>
        </div>
      </form>
    </BusinessDialog>
  );
}
export function BusinessDialog({
  title,
  onClose,
  onOutside,
  children,
}: {
  title: string;
  onClose: () => void;
  onOutside?: () => void;
  children: ReactNode;
}) {
  return (
    <Dialog
      open
      onOpenChange={(open, details) => {
        if (!open) {
          if (details.reason === "outside-press" && onOutside) onOutside();
          else onClose();
        }
      }}
    >
      <DialogPopup className="modal" aria-label={title} showCloseButton={false}>
        {children}
      </DialogPopup>
    </Dialog>
  );
}
export function UsagePresentation({ report }: { report: UsageReport }) {
  const status = (value: string) =>
    ({
      reported: "Communiqué par le fournisseur",
      available: "Mesuré",
      estimated: "Estimation",
      partial: "Couverture partielle",
      unavailable: "Non disponible",
    })[value] ?? "Non disponible";
  const source = (value: string | null | undefined) =>
    value?.includes("administered")
      ? "Barème administré"
      : value?.includes("subscription")
        ? "Abonnement sans prix par jeton"
        : value?.includes("native")
          ? "Compteurs du fournisseur"
          : "Source non communiquée";
  return (
    <div className="space-y-3">
      <p>
        Périmètre : conversation sélectionnée ; le quota est partagé au niveau
        du compte.
      </p>
      <p className="text-sm text-muted-foreground">
        {status(report.usage.status)} · {source(report.usage.source)}
      </p>
      <dl className="grid grid-cols-2 gap-2 text-sm">
        <dt>Jetons reçus</dt>
        <dd>{report.usage.input_tokens ?? "Non disponible"}</dd>
        <dt>Jetons produits</dt>
        <dd>{report.usage.output_tokens ?? "Non disponible"}</dd>
        <dt>Jetons en cache</dt>
        <dd>{report.usage.cached_input_tokens ?? "Non disponible"}</dd>
        <dt>Jetons de raisonnement</dt>
        <dd>{report.usage.reasoning_tokens ?? "Non disponible"}</dd>
        <dt>Coût</dt>
        <dd>
          {report.cost.amount == null
            ? "Non disponible"
            : `${report.cost.amount} ${report.cost.currency ?? ""}`}{" "}
          · {status(report.cost.status)}
        </dd>
      </dl>
      <p className="text-xs text-muted-foreground">
        Coût : {source(report.cost.source)}
        {report.cost.price_revision
          ? ` · barème ${Array.isArray(report.cost.price_revision) ? report.cost.price_revision.join(", ") : report.cost.price_revision}`
          : ""}
      </p>
      <h3 className="font-medium">Quota du compte</h3>
      {report.quota.windows.length ? (
        report.quota.windows.map((window, index) => (
          <p key={index} className="text-sm">
            {typeof window.window_minutes === "number"
              ? `Fenêtre de ${window.window_minutes} minutes`
              : `Fenêtre ${index + 1}`}{" "}
            :{" "}
            {typeof window.used_percent === "number"
              ? `${window.used_percent} % utilisés`
              : "Consommation non disponible"}
            {typeof window.resets_at === "number"
              ? ` · réinitialisation ${new Date(window.resets_at * 1000).toLocaleString("fr-FR")}`
              : ""}
          </p>
        ))
      ) : (
        <p>Non disponible</p>
      )}
      {report.usage.observed_at && (
        <p className="text-xs text-muted-foreground">
          Dernière mesure :{" "}
          {new Date(
            typeof report.usage.observed_at === "number"
              ? report.usage.observed_at * 1000
              : report.usage.observed_at,
          ).toLocaleString("fr-FR")}
        </p>
      )}
      {report.limits.map((limit, index) => (
        <p className="text-sm" key={index}>
          {limit}
        </p>
      ))}
      <p className="quiet">Les informations absentes ne sont pas estimées.</p>
    </div>
  );
}
