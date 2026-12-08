import { useEffect, useRef, useState } from "react";
import type {
  IdentityAdministration,
  ProductIdentity,
} from "../../../../../packages/harness-mode/admin";
import {
  ProductClient,
  ServiceError,
  StalePresentationResponse,
} from "../../../../../packages/harness-mode/client";
import { Button } from "../ui/button";

export function LocalAccountsPanel({
  api,
  onChanged,
}: {
  api: ProductClient;
  onChanged: (identity?: ProductIdentity) => void;
}) {
  const [state, setState] = useState<IdentityAdministration | null>(null);
  const [selected, setSelected] = useState<ProductIdentity | null>(null);
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const attempt = useRef<{ command: string; key: string } | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api
      .request<IdentityAdministration>("/api/v1/admin/identities", {
        signal: controller.signal,
      })
      .then((value) => {
        if (!controller.signal.aborted) setState(value);
      })
      .catch((error) => {
        if (
          !controller.signal.aborted &&
          !(error instanceof StalePresentationResponse)
        )
          setError(
            error instanceof Error ? error.message : "Comptes indisponibles.",
          );
      });
    return () => {
      controller.abort();
      attempt.current = null;
    };
  }, [api]);
  function choose(identity: ProductIdentity | null) {
    setSelected(identity);
    setUsername(identity?.username ?? "");
    setDisplayName(identity?.display_name ?? "");
    setEnabled(
      identity?.status !== "disabled" && identity?.status !== "suspended",
    );
    setPassword("");
    setError("");
    setNotice("");
    attempt.current = null;
  }
  async function save(reset = false) {
    if (busy || !state?.can_manage_credentials) return;
    const path =
      "/api/v1/admin/identities" +
      (selected
        ? `/${encodeURIComponent(selected.user_id)}${reset ? "/password" : ""}`
        : "");
    const body = reset
      ? { password, force_change: true }
      : selected
        ? { username, display_name: displayName, enabled }
        : { username, display_name: displayName, password, force_change: true };
    const revision = selected ? selected.revision : state.revision;
    const command = JSON.stringify({ path, body, revision });
    if (attempt.current?.command !== command)
      attempt.current = { command, key: crypto.randomUUID() };
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api.request(path, {
        method: !selected || reset ? "POST" : "PUT",
        body: JSON.stringify({
          ...body,
          expected_revision: revision,
          idempotency_key: attempt.current.key,
        }),
      });
      attempt.current = null;
      setPassword("");
      const next = await api.request<IdentityAdministration>(
        "/api/v1/admin/identities",
      );
      setState(next);
      const updated = next.users.find((identity) =>
        selected
          ? identity.user_id === selected.user_id
          : identity.username === username,
      );
      if (updated) {
        setSelected(updated);
        setEnabled(updated.status === "active");
      }
      setNotice(
        reset
          ? "Mot de passe temporaire enregistré. Les sessions du compte sont fermées."
          : selected
            ? "Compte mis à jour."
            : "Compte créé. Affectez-lui un espace et un profil ci-dessous.",
      );
      onChanged(updated);
    } catch (error) {
      if (error instanceof StalePresentationResponse) return;
      if (error instanceof ServiceError && error.status === 401) {
        onChanged();
        return;
      }
      setError(
        error instanceof Error
          ? error.message
          : "La modification n’a pas été confirmée.",
      );
      if (error instanceof ServiceError && error.status === 409) {
        attempt.current = null;
        const next = await api
          .request<IdentityAdministration>("/api/v1/admin/identities")
          .catch(() => null);
        if (next) {
          setState(next);
          if (selected) {
            const current = next.users.find(
              (identity) => identity.user_id === selected.user_id,
            );
            if (current) {
              setSelected(current);
              setUsername(current.username ?? "");
              setDisplayName(current.display_name ?? "");
              setEnabled(current.status === "active");
              setPassword("");
              setError(
                "Le compte a changé. Les valeurs actuelles ont été rechargées ; vérifiez-les avant de continuer.",
              );
            }
          }
        }
      }
    } finally {
      setBusy(false);
    }
  }
  if (state && state.mode !== "local")
    return <p>Les comptes sont gérés par l’annuaire de votre entreprise.</p>;
  if (state && !state.can_manage_credentials)
    return (
      <p>
        La création des comptes et les mots de passe sont gérés par
        l’administrateur des identités.
      </p>
    );
  if (!state)
    return error ? (
      <p role="alert">{error}</p>
    ) : (
      <p role="status">Chargement des comptes…</p>
    );
  return (
    <details className="local-accounts" open>
      <summary>Identifiants et mots de passe</summary>
      <p className="scope-label">
        Ces changements concernent le compte dans tous ses espaces. Les droits
        d’un espace se règlent dans les affectations.
      </p>
      <div className="admin-columns">
        <div>
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => choose(null)}
          >
            Créer un compte local
          </Button>
          <ul className="record-list">
            {state.users
              .filter((identity) => identity.authentication_method === "local")
              .map((identity) => (
                <li key={identity.user_id}>
                  <button
                    disabled={busy}
                    onClick={() => choose(identity)}
                    aria-current={
                      selected?.user_id === identity.user_id
                        ? "true"
                        : undefined
                    }
                  >
                    {identity.display_name ?? identity.username}
                    <small>
                      {identity.username} ·{" "}
                      {identity.status === "active" ? "Actif" : "Suspendu"}
                    </small>
                  </button>
                </li>
              ))}
          </ul>
        </div>
        <form
          className="identity-form"
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <h3>
            {selected ? "Modifier le compte local" : "Nouveau compte local"}
          </h3>
          <label className="form-field">
            Identifiant de connexion
            <input
              autoComplete="off"
              required
              disabled={busy}
              value={username}
              onChange={(event) => setUsername(event.target.value)}
            />
          </label>
          <label className="form-field">
            Nom d’affichage
            <input
              required
              disabled={busy}
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
            />
          </label>
          <label className="form-field">
            {selected
              ? "Nouveau mot de passe temporaire"
              : "Mot de passe temporaire"}
            <input
              type="password"
              autoComplete="new-password"
              minLength={12}
              required={!selected}
              disabled={busy}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
            <small>
              12 caractères minimum. Le compte devra le changer à sa prochaine
              connexion.
            </small>
          </label>
          {selected && (
            <label>
              <input
                type="checkbox"
                checked={enabled}
                disabled={busy}
                onChange={(event) => setEnabled(event.target.checked)}
              />{" "}
              Compte actif dans tous les espaces
            </label>
          )}
          <div className="record-actions">
            <Button type="submit" disabled={busy}>
              {selected ? "Enregistrer le compte" : "Créer le compte"}
            </Button>
            {selected && (
              <Button
                type="button"
                variant="outline"
                disabled={busy || password.length < 12}
                onClick={() => void save(true)}
              >
                Réinitialiser le mot de passe
              </Button>
            )}
          </div>
          {error && <p role="alert">{error}</p>}
          {notice && <p role="status">{notice}</p>}
        </form>
      </div>
    </details>
  );
}
