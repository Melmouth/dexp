import { useEffect, useRef, useState } from "react";
import { Button } from "../ui/button";
import type { ProductClient } from "../../../../../packages/harness-mode/client";
import {
  ServiceError,
  StalePresentationResponse,
} from "../../../../../packages/harness-mode/client";
import type {
  AdminState,
  AdminUser,
  AdminProfile,
  AdminWorkspace,
} from "../../../../../packages/harness-mode/admin";
import { adminWorkspaceAction } from "../../../../../packages/harness-mode/admin";
import { LocalAccountsPanel } from "./LocalAccountsPanel";
const list = (text: string) =>
  text
    .split(",")
    .map((v) => v.trim())
    .filter(Boolean);
const fail = (error: unknown) =>
  error instanceof Error
    ? error.message
    : "La modification n’a pas été confirmée.";
function Choices({
  label,
  options,
  selected,
  onChange,
}: {
  label: string;
  options: { id: string; label: string; description?: string }[];
  selected: string[];
  onChange: (values: string[]) => void;
}) {
  return (
    <fieldset className="choice-list">
      <legend>{label}</legend>
      {options.map((option) => (
        <label key={option.id}>
          <input
            type="checkbox"
            checked={selected.includes(option.id)}
            onChange={(e) =>
              onChange(
                e.target.checked
                  ? [...selected, option.id]
                  : selected.filter((v) => v !== option.id),
              )
            }
          />
          <span>
            {option.label}
            {option.description && <small>{option.description}</small>}
          </span>
        </label>
      ))}
    </fieldset>
  );
}
export function AdminPage({
  api,
  onIdentityChanged,
  workspaceId: currentWorkspaceId,
  authenticationMode,
  credentialAdmin = false,
}: {
  api: ProductClient;
  onIdentityChanged: () => void;
  workspaceId?: string;
  authenticationMode?: string;
  credentialAdmin?: boolean;
}) {
  const [state, setState] = useState<AdminState | null>(null);
  const [tab, setTab] = useState("users");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [reload, setReload] = useState(0);
  const [profile, setProfile] = useState<AdminProfile | null>(null);
  const [profileId, setProfileId] = useState("");
  const [profileLabel, setProfileLabel] = useState("");
  const [permissions, setPermissions] = useState<string[]>([]);
  const [user, setUser] = useState<AdminUser | null>(null);
  const [accountQuery, setAccountQuery] = useState("");
  const lookupController = useRef<AbortController | null>(null);
  const [subject, setSubject] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [workspaceId, setWorkspaceId] = useState(currentWorkspaceId ?? "");
  const [profileIds, setProfileIds] = useState<string[]>([]);
  const [sources, setSources] = useState<string[]>([]);
  const [connections, setConnections] = useState<string[]>([]);
  const [active, setActive] = useState(true);
  const [workspace, setWorkspace] = useState<AdminWorkspace | null>(null);
  const [wsId, setWsId] = useState("");
  const [wsLabel, setWsLabel] = useState("");
  const [wsSources, setWsSources] = useState<string[]>([]);
  const [wsConnections, setWsConnections] = useState<string[]>([]);
  const [owner, setOwner] = useState("");
  const [templateWorkspace, setTemplateWorkspace] = useState("");
  const [settingWorkspace, setSettingWorkspace] = useState(
    currentWorkspaceId ?? "",
  );
  const [consult, setConsult] = useState("");
  const [exploit, setExploit] = useState("");
  const [connectionId, setConnectionId] = useState("");
  const [provider, setProvider] = useState("");
  const [modelId, setModelId] = useState("");
  const attempt = useRef<{ body: string; key: string } | null>(null);
  const generation = useRef(0);
  const pendingIdentity = useRef<string | null>(null);
  useEffect(() => {
    setAccountQuery("");
    setUser(null);
    return () => lookupController.current?.abort();
  }, [api, workspaceId]);
  useEffect(() => {
    const controller = new AbortController();
    ++generation.current;
    setState(null);
    setError("");
    api
      .request<AdminState>("/api/v1/admin/state", { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) setState(data);
      })
      .catch((e) => {
        if (
          !controller.signal.aborted &&
          !(e instanceof StalePresentationResponse)
        )
          setError(fail(e));
      });
    return () => {
      controller.abort();
      ++generation.current;
    };
  }, [api, reload]);
  useEffect(() => {
    if (!state) return;
    if (!state.workspaces.some((workspace) => workspace.id === workspaceId))
      setWorkspaceId(
        state.workspaces.find(
          (workspace) => workspace.id === currentWorkspaceId,
        )?.id ??
          state.workspaces[0]?.id ??
          "",
      );
    if (pendingIdentity.current) {
      const created = state.users.find(
        (account) => account.id === pendingIdentity.current,
      );
      if (created) {
        chooseUser(created);
        pendingIdentity.current = null;
      }
    }
  }, [state, currentWorkspaceId, workspaceId]);
  async function save(
    path: string,
    body: Record<string, unknown>,
    method = "PUT",
  ) {
    if (!state || busy) return;
    const view = generation.current;
    setBusy(true);
    setError("");
    setNotice("");
    const command = JSON.stringify({ path, body, revision: state.revision });
    if (attempt.current?.body !== command)
      attempt.current = { body: command, key: crypto.randomUUID() };
    try {
      const next = await api.request<AdminState>(path, {
        method,
        body: JSON.stringify({
          ...body,
          expected_revision: state.revision,
          idempotency_key: attempt.current.key,
        }),
      });
      if (view !== generation.current) return;
      setState(next);
      attempt.current = null;
      setNotice("Modification enregistrée.");
      onIdentityChanged();
    } catch (e) {
      if (view !== generation.current) return;
      if (e instanceof StalePresentationResponse) return;
      setError(fail(e));
      if (e instanceof ServiceError && e.status === 409) {
        const next = await api
          .request<AdminState>("/api/v1/admin/state")
          .catch(() => null);
        if (next && view === generation.current) {
          setState(next);
          setConflict(true);
          setNotice(
            "Les droits ont changé. Relisez les valeurs actuelles avant de réappliquer votre modification.",
          );
          attempt.current = null;
        }
      }
    } finally {
      if (view === generation.current) setBusy(false);
    }
  }
  function chooseUser(next: AdminUser | null, ws = workspaceId) {
    setUser(next);
    setSubject("");
    attempt.current = null;
    setDisplayName(next?.display_name ?? "");
    const assignment = next?.assignments.find((a) => a.workspace_id === ws);
    setProfileIds(assignment?.profile_ids ?? []);
    setSources(assignment?.sources ?? []);
    setConnections(assignment?.connections ?? []);
    setActive(
      assignment?.active ??
        (assignment ? assignment.status === "active" : true),
    );
  }
  async function lookupAccount() {
    if (
      !state ||
      busy ||
      !adminWorkspaceAction(state, workspaceId, "manage_members")
    )
      return;
    lookupController.current?.abort();
    const controller = new AbortController();
    lookupController.current = controller;
    setBusy(true);
    setError("");
    try {
      const result = await api.request<AdminUser>(
        `/api/v1/admin/users/lookup?${new URLSearchParams({ workspace_id: workspaceId, query: accountQuery.trim() })}`,
        { signal: controller.signal },
      );
      if (!controller.signal.aborted) chooseUser(result);
    } catch (error) {
      if (
        !controller.signal.aborted &&
        !(error instanceof StalePresentationResponse)
      )
        setError(fail(error));
    } finally {
      if (lookupController.current === controller) setBusy(false);
    }
  }
  function chooseSettings(ws: string) {
    setSettingWorkspace(ws);
    const policy = state?.policies.find((p) => p.workspace_id === ws);
    setConsult((policy?.consult ?? []).join(", "));
    setExploit((policy?.exploit ?? []).join(", "));
    const verification = state?.verification_profiles.find(
      (p) => p.workspace_id === ws,
    );
    setProvider(verification?.provider ?? "");
    setConnectionId(verification?.connection_id ?? "");
    setModelId(verification?.model_id ?? "");
  }
  function reloadEditors() {
    if (!state) return;
    const currentProfile = state.profiles.find((p) => p.id === profileId);
    if (currentProfile) {
      setProfile(currentProfile);
      setProfileLabel(currentProfile.label);
      setPermissions(currentProfile.permissions);
    }
    if (user) chooseUser(state.users.find((u) => u.id === user.id) ?? null);
    const currentWorkspace = state.workspaces.find((w) => w.id === wsId);
    if (currentWorkspace) {
      setWorkspace(currentWorkspace);
      setWsLabel(currentWorkspace.label);
      setWsSources(currentWorkspace.sources);
      setWsConnections(currentWorkspace.connections);
    }
    if (settingWorkspace) chooseSettings(settingWorkspace);
    setConflict(false);
    setError("");
    setNotice(
      "Valeurs courantes chargées. Vous pouvez reprendre la modification.",
    );
  }
  return (
    <section className="product-page admin-page" aria-label="Administration">
      <div className="page-heading">
        <h2>Administration</h2>
        <Button
          variant="outline"
          size="sm"
          disabled={busy}
          onClick={() => setReload((v) => v + 1)}
        >
          Actualiser
        </Button>
      </div>
      {error && (
        <div className="alert error" role="alert">
          {error}
        </div>
      )}
      {notice && <p role="status">{notice}</p>}
      {conflict && (
        <Button variant="outline" disabled={busy} onClick={reloadEditors}>
          Charger les valeurs courantes
        </Button>
      )}
      {!state ? (
        <p role="status">
          {error ? "Administration indisponible." : "Chargement…"}
        </p>
      ) : (
        <>
          <div className="page-tabs" role="tablist" aria-label="Administration">
            {[
              ["users", "Comptes Data Explorer"],
              ["profiles", "Profils et droits"],
              ["workspaces", "Espaces"],
              ["settings", "Politiques et vérification"],
            ].map(([id, label]) => (
              <button
                key={id}
                role="tab"
                aria-selected={tab === id}
                onClick={() => setTab(id)}
              >
                {label}
              </button>
            ))}
          </div>
          <fieldset className="admin-editor" disabled={busy || conflict}>
            {tab === "users" &&
              authenticationMode === "local" &&
              credentialAdmin && (
                <LocalAccountsPanel
                  api={api}
                  onChanged={(identity) => {
                    pendingIdentity.current = identity?.user_id ?? null;
                    setReload((revision) => revision + 1);
                    onIdentityChanged();
                  }}
                />
              )}
            {tab === "users" &&
              authenticationMode === "local" &&
              !credentialAdmin && (
                <p>
                  La création des comptes et les mots de passe sont gérés par
                  l’administrateur des identités.
                </p>
              )}
            {tab === "users" && authenticationMode === "oidc" && (
              <p>
                Les identifiants et mots de passe sont gérés par l’annuaire de
                votre entreprise.
              </p>
            )}
            {tab === "users" && (
              <div className="admin-columns">
                <div>
                  <h3>Affectations aux espaces</h3>
                  {adminWorkspaceAction(
                    state,
                    workspaceId,
                    "manage_members",
                  ) && (
                    <form
                      onSubmit={(event) => {
                        event.preventDefault();
                        void lookupAccount();
                      }}
                    >
                      <label className="form-field">
                        {authenticationMode === "local"
                          ? "Identifiant de connexion exact"
                          : "Identifiant interne du compte"}
                        <input
                          value={accountQuery}
                          maxLength={128}
                          required
                          disabled={busy}
                          onChange={(event) =>
                            setAccountQuery(event.target.value)
                          }
                        />
                      </label>
                      <Button
                        type="submit"
                        variant="outline"
                        size="sm"
                        disabled={busy || !accountQuery.trim()}
                      >
                        Rechercher un compte
                      </Button>
                    </form>
                  )}
                  {authenticationMode === "oidc" && (
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={
                        !adminWorkspaceAction(
                          state,
                          workspaceId,
                          "manage_members",
                        )
                      }
                      onClick={() => chooseUser(null)}
                    >
                      Associer une identité d’entreprise
                    </Button>
                  )}
                  <ul className="record-list">
                    {state.users.map((u) => (
                      <li key={u.id}>
                        <button
                          onClick={() => chooseUser(u)}
                          aria-current={u.id === user?.id ? "true" : undefined}
                        >
                          {u.display_name || u.id}
                          <small>
                            {u.status === "active" ? "Actif" : "Désactivé"} ·{" "}
                            {u.assignments.length} espace(s)
                          </small>
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void save(
                      user
                        ? `/api/v1/admin/users/${encodeURIComponent(user.id)}/assignments`
                        : "/api/v1/admin/users",
                      {
                        ...(user
                          ? { active }
                          : { subject, display_name: displayName }),
                        workspace_id: workspaceId,
                        profile_ids: profileIds,
                        sources,
                        connections,
                      },
                      user ? "PUT" : "POST",
                    );
                  }}
                >
                  <h3>{user ? user.display_name : "Choisir un compte"}</h3>
                  {!user && authenticationMode !== "oidc" && (
                    <p>
                      Sélectionnez un compte ou créez-en un ci-dessus pour lui
                      affecter cet espace.
                    </p>
                  )}
                  {!user && authenticationMode === "oidc" && (
                    <>
                      <label className="form-field">
                        Identifiant vérifié de l’IdP
                        <input
                          required
                          value={subject}
                          onChange={(e) => setSubject(e.target.value)}
                        />
                      </label>
                      <label className="form-field">
                        Nom d’affichage
                        <input
                          required
                          value={displayName}
                          onChange={(e) => setDisplayName(e.target.value)}
                        />
                      </label>
                    </>
                  )}
                  <label className="form-field">
                    Espace
                    <select
                      required
                      value={workspaceId}
                      onChange={(e) => {
                        setWorkspaceId(e.target.value);
                        chooseUser(user, e.target.value);
                      }}
                    >
                      <option value="">Choisir…</option>
                      {state.workspaces.map((w) => (
                        <option key={w.id} value={w.id}>
                          {w.label}
                        </option>
                      ))}
                    </select>
                  </label>
                  <Choices
                    label="Profils"
                    options={state.profiles}
                    selected={profileIds}
                    onChange={setProfileIds}
                  />
                  <Choices
                    label="Sources autorisées"
                    options={state.source_catalog.filter((s) =>
                      state.workspaces
                        .find((w) => w.id === workspaceId)
                        ?.sources.includes(s.id),
                    )}
                    selected={sources}
                    onChange={setSources}
                  />
                  <Choices
                    label="Connexions IA autorisées"
                    options={state.connection_catalog.filter((c) =>
                      state.workspaces
                        .find((w) => w.id === workspaceId)
                        ?.connections.includes(c.id),
                    )}
                    selected={connections}
                    onChange={setConnections}
                  />
                  {sources.length > 0 &&
                    sources.length <
                      (state.workspaces.find(
                        (workspace) => workspace.id === workspaceId,
                      )?.sources.length ?? 0) && (
                      <p className="scope-label">
                        Cet accès est limité aux sources sélectionnées.
                        Certaines analyses transverses nécessitent un espace
                        dédié à ce périmètre.
                      </p>
                    )}
                  {user && (
                    <label>
                      <input
                        type="checkbox"
                        checked={active}
                        onChange={(e) => setActive(e.target.checked)}
                      />
                      Affectation active
                    </label>
                  )}
                  <div className="record-actions">
                    <Button
                      type="submit"
                      disabled={
                        !workspaceId ||
                        !profileIds.length ||
                        (!user && authenticationMode !== "oidc") ||
                        !adminWorkspaceAction(
                          state,
                          workspaceId,
                          "manage_members",
                        )
                      }
                    >
                      Enregistrer l’affectation
                    </Button>
                  </div>
                </form>
              </div>
            )}
            {tab === "profiles" && (
              <div className="admin-columns">
                <div>
                  <h3>Profils</h3>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={!state.actions?.manage_profiles}
                    onClick={() => {
                      setProfile(null);
                      setProfileId("");
                      setProfileLabel("");
                      setPermissions([]);
                    }}
                  >
                    Nouveau profil
                  </Button>
                  <ul className="record-list">
                    {state.profiles.map((p) => (
                      <li key={p.id}>
                        <button
                          onClick={() => {
                            setProfile(p);
                            setProfileId(p.id);
                            setProfileLabel(p.label);
                            setPermissions(p.permissions);
                          }}
                        >
                          {p.label}
                          <small>{p.permissions.length} permission(s)</small>
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void save(
                      `/api/v1/admin/profiles/${encodeURIComponent(profileId)}`,
                      { label: profileLabel, permissions },
                    );
                  }}
                >
                  <h3>{profile ? "Modifier le profil" : "Nouveau profil"}</h3>
                  <label className="form-field">
                    Identifiant
                    <input
                      required
                      disabled={!!profile}
                      pattern="[a-zA-Z0-9_.-]+"
                      value={profileId}
                      onChange={(e) => setProfileId(e.target.value)}
                    />
                  </label>
                  <label className="form-field">
                    Nom
                    <input
                      required
                      value={profileLabel}
                      onChange={(e) => setProfileLabel(e.target.value)}
                    />
                  </label>
                  <Choices
                    label="Permissions"
                    options={state.permissions}
                    selected={permissions}
                    onChange={setPermissions}
                  />
                  <Button
                    type="submit"
                    disabled={
                      profile
                        ? !profile.can_manage || profile.system
                        : !state.actions?.manage_profiles
                    }
                  >
                    Enregistrer le profil
                  </Button>
                </form>
              </div>
            )}
            {tab === "workspaces" && (
              <div className="admin-columns">
                <div>
                  <h3>Espaces</h3>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={!state.actions?.create_workspace}
                    onClick={() => {
                      setWorkspace(null);
                      setWsId("");
                      setWsLabel("");
                      setWsSources([]);
                      setWsConnections([]);
                      setOwner("");
                    }}
                  >
                    Nouvel espace
                  </Button>
                  <ul className="record-list">
                    {state.workspaces.map((w) => (
                      <li key={w.id}>
                        <button
                          onClick={() => {
                            setWorkspace(w);
                            setWsId(w.id);
                            setWsLabel(w.label);
                            setWsSources(w.sources);
                            setWsConnections(w.connections);
                          }}
                        >
                          {w.label}
                          <small>{w.sources.length} source(s)</small>
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void save(
                      `/api/v1/admin/workspaces/${encodeURIComponent(wsId)}`,
                      {
                        label: wsLabel,
                        sources: wsSources,
                        connections: wsConnections,
                        ...(!workspace
                          ? {
                              owner_user_id: owner,
                              template_workspace_id: templateWorkspace,
                            }
                          : {}),
                      },
                    );
                  }}
                >
                  <h3>{workspace ? "Modifier l’espace" : "Nouvel espace"}</h3>
                  <label className="form-field">
                    Identifiant
                    <input
                      required
                      disabled={!!workspace}
                      pattern="[a-zA-Z0-9_.-]+"
                      value={wsId}
                      onChange={(e) => setWsId(e.target.value)}
                    />
                  </label>
                  <label className="form-field">
                    Nom
                    <input
                      required
                      value={wsLabel}
                      onChange={(e) => setWsLabel(e.target.value)}
                    />
                  </label>
                  {!workspace && (
                    <label className="form-field">
                      Configuration de référence
                      <select
                        required
                        value={templateWorkspace}
                        onChange={(e) => {
                          setTemplateWorkspace(e.target.value);
                          const template = state.workspaces.find(
                            (w) => w.id === e.target.value,
                          );
                          setWsSources(template?.sources ?? []);
                          setWsConnections(template?.connections ?? []);
                        }}
                      >
                        <option value="">Choisir…</option>
                        {state.workspaces.map((w) => (
                          <option key={w.id} value={w.id}>
                            {w.label}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  {!workspace && (
                    <label className="form-field">
                      Propriétaire
                      <select
                        required
                        value={owner}
                        onChange={(e) => setOwner(e.target.value)}
                      >
                        <option value="">Choisir…</option>
                        {state.users.map((u) => (
                          <option key={u.id} value={u.id}>
                            {u.display_name}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  <Choices
                    label="Sources"
                    options={state.source_catalog}
                    selected={wsSources}
                    onChange={setWsSources}
                  />
                  <Choices
                    label="Connexions IA de l’espace"
                    options={state.connection_catalog}
                    selected={wsConnections}
                    onChange={setWsConnections}
                  />
                  <Button
                    type="submit"
                    disabled={
                      workspace
                        ? !adminWorkspaceAction(state, wsId, "manage_workspace")
                        : !state.actions?.create_workspace
                    }
                  >
                    Enregistrer l’espace
                  </Button>
                </form>
              </div>
            )}
            {tab === "settings" && (
              <div className="settings-editor">
                <label className="form-field">
                  Espace
                  <select
                    aria-label="Espace"
                    value={settingWorkspace}
                    onChange={(e) => chooseSettings(e.target.value)}
                  >
                    <option value="">Choisir…</option>
                    {state.workspaces.map((w) => (
                      <option key={w.id} value={w.id}>
                        {w.label}
                      </option>
                    ))}
                  </select>
                </label>
                {settingWorkspace && (
                  <>
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        void save(
                          `/api/v1/admin/workspaces/${encodeURIComponent(settingWorkspace)}/knowledge-policy`,
                          {
                            consult: list(consult),
                            exploit: list(exploit),
                            policy_expected_revision:
                              state.policies.find(
                                (p) => p.workspace_id === settingWorkspace,
                              )?.revision ?? 0,
                          },
                        );
                      }}
                    >
                      <h3>Droits KM initiaux</h3>
                      <p className="scope-label">
                        Comptes séparés par des virgules ; * désigne l’espace
                        autorisé.
                      </p>
                      <label className="form-field">
                        Consultation
                        <input
                          value={consult}
                          onChange={(e) => setConsult(e.target.value)}
                        />
                      </label>
                      <label className="form-field">
                        Exploitation
                        <input
                          value={exploit}
                          onChange={(e) => setExploit(e.target.value)}
                        />
                      </label>
                      <Button
                        type="submit"
                        disabled={
                          !adminWorkspaceAction(
                            state,
                            settingWorkspace,
                            "manage_policy",
                          )
                        }
                      >
                        Enregistrer la politique
                      </Button>
                    </form>
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        void save(
                          `/api/v1/admin/workspaces/${encodeURIComponent(settingWorkspace)}/verification-profile`,
                          {
                            ...(connectionId
                              ? { connection_id: connectionId }
                              : { provider }),
                            model_id: modelId,
                            model_options:
                              state.verification_profiles.find(
                                (p) => p.workspace_id === settingWorkspace,
                              )?.model_options ?? {},
                          },
                        );
                      }}
                    >
                      <h3>Modèle de vérification</h3>
                      <label className="form-field">
                        Connexion
                        <select
                          value={connectionId}
                          onChange={(e) => {
                            setConnectionId(e.target.value);
                            setProvider(
                              state.connection_catalog.find(
                                (c) => c.id === e.target.value,
                              )?.provider ?? "",
                            );
                          }}
                        >
                          <option value="">Connexion native</option>
                          {state.connection_catalog.map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.label}
                            </option>
                          ))}
                        </select>
                      </label>
                      {!connectionId && (
                        <>
                          <label className="form-field">
                            Fournisseur
                            <input
                              required
                              value={provider}
                              onChange={(e) => setProvider(e.target.value)}
                            />
                          </label>
                          <p className="scope-label">
                            Le compte natif est celui du demandeur.
                          </p>
                        </>
                      )}
                      <label className="form-field">
                        Modèle
                        <input
                          required
                          value={modelId}
                          onChange={(e) => setModelId(e.target.value)}
                        />
                      </label>
                      <Button
                        type="submit"
                        disabled={
                          !adminWorkspaceAction(
                            state,
                            settingWorkspace,
                            "manage_verification",
                          )
                        }
                      >
                        Enregistrer le profil de vérification
                      </Button>
                    </form>
                  </>
                )}
              </div>
            )}
          </fieldset>
        </>
      )}
    </section>
  );
}
