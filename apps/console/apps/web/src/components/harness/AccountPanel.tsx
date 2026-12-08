import { useState } from "react";
import type { Identity } from "../../../../../packages/harness-mode/contracts";
import {
  ProductClient,
  ServiceError,
  StalePresentationResponse,
} from "../../../../../packages/harness-mode/client";
import { Button } from "../ui/button";

export function AccountPanel({
  api,
  identity,
  onPasswordChanged,
  onAuthenticationRequired,
}: {
  api: ProductClient;
  identity: Identity;
  onPasswordChanged: () => void;
  onAuthenticationRequired: () => void;
}) {
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <section className="product-page account-page" aria-label="Mon compte">
      <h2>Mon compte Data Explorer</h2>
      <p>{identity.display_name ?? identity.name}</p>
      <p className="scope-label">{identity.username ?? identity.user_id}</p>
      {identity.authentication_method === "local" ? (
        <form
          className="identity-form"
          onSubmit={async (event) => {
            event.preventDefault();
            if (busy) return;
            if (newPassword !== confirmation) {
              setError("Les deux mots de passe ne correspondent pas.");
              return;
            }
            setBusy(true);
            setError("");
            try {
              await api.request("/api/v1/me/password", {
                method: "POST",
                body: JSON.stringify({
                  current_password: currentPassword,
                  new_password: newPassword,
                  idempotency_key: crypto.randomUUID(),
                }),
              });
              setCurrentPassword("");
              setNewPassword("");
              setConfirmation("");
              onPasswordChanged();
            } catch (error) {
              if (error instanceof ServiceError && error.status === 401) {
                onAuthenticationRequired();
                return;
              }
              if (!(error instanceof StalePresentationResponse))
                setError(
                  error instanceof Error
                    ? error.message
                    : "Le mot de passe n’a pas été modifié.",
                );
            } finally {
              setBusy(false);
            }
          }}
        >
          <h3>Changer mon mot de passe</h3>
          {identity.password_change_required && (
            <p>
              Choisissez un nouveau mot de passe pour accéder à votre espace.
            </p>
          )}
          <label className="form-field">
            Mot de passe actuel
            <input
              type="password"
              autoComplete="current-password"
              required
              value={currentPassword}
              onChange={(event) => setCurrentPassword(event.target.value)}
            />
          </label>
          <label className="form-field">
            Nouveau mot de passe
            <input
              type="password"
              autoComplete="new-password"
              minLength={12}
              required
              value={newPassword}
              onChange={(event) => setNewPassword(event.target.value)}
            />
            <small>12 caractères minimum.</small>
          </label>
          <label className="form-field">
            Confirmer le nouveau mot de passe
            <input
              type="password"
              autoComplete="new-password"
              minLength={12}
              required
              value={confirmation}
              onChange={(event) => setConfirmation(event.target.value)}
            />
          </label>
          {error && <p role="alert">{error}</p>}
          <Button type="submit" disabled={busy}>
            {busy ? "Enregistrement…" : "Enregistrer et me reconnecter"}
          </Button>
        </form>
      ) : (
        <p>
          Votre compte et votre mot de passe sont gérés par votre entreprise.
        </p>
      )}
    </section>
  );
}
