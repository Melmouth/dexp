import { useState } from "react";
import type { ServiceStatus } from "../../../../../packages/harness-mode/contracts";
import { Button } from "../ui/button";
import { BrandMark } from "./ProductBrand";

export function LoginPanel({
  authentication,
  desktop,
  onLogin,
  onRefresh,
}: {
  authentication?: ServiceStatus["authentication"];
  desktop: boolean;
  onLogin: (credentials?: {
    username: string;
    password: string;
  }) => Promise<void>;
  onRefresh: () => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const local = authentication?.mode === "local" && !desktop;
  return (
    <section className="welcome login-panel">
      <BrandMark className="brand-welcome-logo" size={56} />
      <h2>
        Data Explorer <span className="brand-company">mc2i</span>
      </h2>
      <form
        className="identity-form"
        onSubmit={async (event) => {
          event.preventDefault();
          if (busy) return;
          setBusy(true);
          try {
            await onLogin(local ? { username, password } : undefined);
          } finally {
            setPassword("");
            setBusy(false);
          }
        }}
      >
        {local && (
          <>
            <label className="form-field">
              Identifiant
              <input
                autoComplete="username"
                autoFocus
                required
                value={username}
                onChange={(event) => setUsername(event.target.value)}
              />
            </label>
            <label className="form-field">
              Mot de passe
              <input
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
            </label>
          </>
        )}
        <Button
          size="lg"
          type="submit"
          disabled={busy || !authentication?.configured}
        >
          {busy
            ? "Connexion…"
            : desktop
              ? "Se connecter dans le navigateur"
              : local
                ? "Se connecter"
                : "Se connecter avec mon compte entreprise"}
        </Button>
      </form>
      {!authentication?.configured && (
        <p className="quiet">
          La connexion doit être configurée par votre administrateur.
        </p>
      )}
      <button className="text-button" onClick={onRefresh} disabled={busy}>
        Vérifier la connexion
      </button>
    </section>
  );
}
