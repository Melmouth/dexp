import { useEffect, useState } from "react";
import { Button } from "../ui/button";
import { Dialog, DialogPopup } from "../ui/dialog";
import { ProductClient } from "../../../../../packages/harness-mode/client";
import type { Session } from "../../../../../packages/harness-mode/contracts";

interface Member {
  user_id: string;
  display_name?: string;
  role: "viewer" | "analyst" | "curator" | "owner";
  status: string;
  sources: string[];
  connections: string[];
  revision: number;
}
interface Participant {
  user_id: string;
  display_name?: string;
  role: "reader" | "contributor";
  revision: number;
  status: string;
}
const name = (user: { user_id: string; display_name?: string }) =>
  user.display_name || `Membre ${user.user_id.slice(0, 8)}`;
const failure = (error: unknown) =>
  error instanceof Error
    ? error.message
    : "La modification n’a pas été confirmée.";

export function ConversationSharing({
  session,
  userId,
  api,
  onClose,
}: {
  session: Session;
  userId: string;
  api: ProductClient;
  onClose: () => void;
}) {
  const [members, setMembers] = useState<Member[]>([]);
  const [participants, setParticipants] = useState<Participant[]>([]);
  const [target, setTarget] = useState("");
  const [role, setRole] = useState<"reader" | "contributor">("reader");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    Promise.all([
      api.request<{ members: Member[] }>(
        `/api/v1/workspaces/${encodeURIComponent(session.workspace_id)}/members`,
        { signal: controller.signal },
      ),
      api.request<{ participants: Participant[] }>(
        `/api/v1/sessions/${encodeURIComponent(session.id)}/participants`,
        { signal: controller.signal },
      ),
    ])
      .then(([m, p]) => {
        if (!controller.signal.aborted) {
          setMembers(m.members);
          setParticipants(p.participants);
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(failure(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [session.id, session.workspace_id, api, reload]);
  async function save(
    user: string,
    desired: "reader" | "contributor",
    active: boolean,
  ) {
    if (busy) return;
    setBusy(true);
    setError("");
    const current = participants.find((p) => p.user_id === user);
    try {
      const updated = await api.request<Participant>(
        `/api/v1/sessions/${encodeURIComponent(session.id)}/participants/${encodeURIComponent(user)}`,
        {
          method: "PUT",
          body: JSON.stringify({
            role: desired,
            active,
            expected_revision: current?.revision ?? 0,
          }),
        },
      );
      setParticipants((items) => [
        ...items.filter((p) => p.user_id !== user),
        updated,
      ]);
      if (active) setTarget("");
    } catch (e) {
      setError(failure(e));
    } finally {
      setBusy(false);
    }
  }
  const candidates = members.filter(
    (m) =>
      m.status === "active" &&
      m.user_id !== userId &&
      !participants.some(
        (p) => p.user_id === m.user_id && p.status === "active",
      ),
  );
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <DialogPopup
        className="modal"
        aria-label="Partager la conversation"
        showCloseButton={!busy}
      >
        <h2>Partager la conversation</h2>
        <p className="dialog-conversation-title">{session.title}</p>
        {loading ? (
          <p role="status">Chargement…</p>
        ) : (
          <>
            <ul className="collaboration-list">
              <li>
                <span>Vous</span>
                <strong>Propriétaire</strong>
              </li>
              {participants
                .filter((p) => p.status === "active")
                .map((p) => (
                  <li key={p.user_id}>
                    <span title={name(p)}>
                      {name({
                        ...p,
                        display_name:
                          p.display_name ??
                          members.find((m) => m.user_id === p.user_id)
                            ?.display_name,
                      })}
                    </span>
                    <select
                      aria-label={`Droits de ${name(p)}`}
                      value={p.role}
                      disabled={busy}
                      onChange={(e) =>
                        void save(
                          p.user_id,
                          e.target.value as Participant["role"],
                          true,
                        )
                      }
                    >
                      <option value="reader">Lecture</option>
                      <option value="contributor">Contribution</option>
                    </select>
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={busy}
                      onClick={() => void save(p.user_id, p.role, false)}
                    >
                      Retirer
                    </Button>
                  </li>
                ))}
            </ul>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (target) void save(target, role, true);
              }}
            >
              <label>
                Membre
                <select
                  aria-label="Membre"
                  value={target}
                  onChange={(e) => setTarget(e.target.value)}
                  disabled={busy || !candidates.length}
                >
                  <option value="">
                    {candidates.length
                      ? "Choisir un membre"
                      : "Aucun membre à ajouter"}
                  </option>
                  {candidates.map((m) => (
                    <option key={m.user_id} value={m.user_id}>
                      {name(m)}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Droits
                <select
                  aria-label="Droits"
                  value={role}
                  onChange={(e) =>
                    setRole(e.target.value as Participant["role"])
                  }
                  disabled={busy}
                >
                  <option value="reader">Lecture</option>
                  <option value="contributor">Contribution</option>
                </select>
              </label>
              <div className="modal-actions">
                <Button type="submit" disabled={busy || !target}>
                  {busy ? "Enregistrement…" : "Partager"}
                </Button>
              </div>
            </form>
          </>
        )}
        {error && (
          <div role="alert" className="dialog-error">
            <p>{error}</p>
            <Button
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => setReload((n) => n + 1)}
            >
              Actualiser les accès
            </Button>
          </div>
        )}
      </DialogPopup>
    </Dialog>
  );
}

export function WorkspaceMembers({
  workspaceId,
  api,
  onClose,
  readOnly = false,
  onManage,
}: {
  workspaceId: string;
  api: ProductClient;
  onClose: () => void;
  readOnly?: boolean;
  onManage?: () => void;
}) {
  const [members, setMembers] = useState<Member[]>([]);
  const [access, setAccess] = useState<{
    role: string;
    sources: string[];
    configured_sources?: string[];
    configured_connections?: string[];
  }>({ role: "viewer", sources: [] });
  const [connections, setConnections] = useState<
    { id: string; label: string }[]
  >([]);
  const [selected, setSelected] = useState("");
  const [role, setRole] = useState<Member["role"]>("analyst");
  const [sources, setSources] = useState<string[]>([]);
  const [connectionIds, setConnectionIds] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    Promise.all([
      api.request<{ members: Member[] }>(
        `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/members`,
        { signal: controller.signal },
      ),
      api.request<{
        role: string;
        sources: string[];
        configured_sources?: string[];
        configured_connections?: string[];
      }>(`/api/v1/workspaces/${encodeURIComponent(workspaceId)}/access`, {
        signal: controller.signal,
      }),
      api.request<{
        instances: { id: string; label: string; connection_mode: string }[];
      }>(
        `/api/v1/model-catalog?workspace_id=${encodeURIComponent(workspaceId)}`,
        { signal: controller.signal },
      ),
    ])
      .then(([m, a, c]) => {
        if (!controller.signal.aborted) {
          setMembers(m.members);
          setAccess(a);
          const visible = c.instances.filter(
            (i) => i.connection_mode === "enterprise_api",
          );
          setConnections(
            (a.configured_connections ?? visible.map((i) => i.id)).map(
              (id) => ({
                id,
                label: visible.find((i) => i.id === id)?.label ?? id,
              }),
            ),
          );
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(failure(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [workspaceId, api, reload]);
  function choose(member: Member) {
    setSelected(member.user_id);
    setRole(member.role);
    setSources([...member.sources]);
    setConnectionIds([...member.connections]);
    setError("");
  }
  async function save(active: boolean) {
    if (busy || !selected.trim()) return;
    setBusy(true);
    setError("");
    const current = members.find((m) => m.user_id === selected.trim());
    try {
      const updated = await api.request<Member>(
        `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/members/${encodeURIComponent(selected.trim())}`,
        {
          method: "PUT",
          body: JSON.stringify({
            role,
            sources,
            connections: connectionIds,
            expected_revision: current?.revision ?? 0,
            active,
          }),
        },
      );
      setMembers((items) => [
        ...items.filter((m) => m.user_id !== updated.user_id),
        updated,
      ]);
      setSelected("");
      setRole("analyst");
      setSources([]);
      setConnectionIds([]);
    } catch (e) {
      setError(failure(e));
    } finally {
      setBusy(false);
    }
  }
  const toggle = (list: string[], value: string) =>
    list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
  const owner = access.role === "owner" && !readOnly;
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <DialogPopup
        className="modal collaboration-modal"
        aria-label="Membres de l’espace"
        showCloseButton={!busy}
      >
        <h2>Membres de l’espace</h2>
        {readOnly && onManage && (
          <Button variant="outline" size="sm" onClick={onManage}>
            Gérer les comptes et profils
          </Button>
        )}
        {loading ? (
          <p role="status">Chargement…</p>
        ) : (
          <ul className="collaboration-list">
            {members.map((m) => (
              <li key={m.user_id}>
                <span title={name(m)}>
                  {name(m)}
                  {m.status !== "active" ? " · accès retiré" : ""}
                </span>
                <span>
                  {
                    {
                      viewer: "Lecteur",
                      analyst: "Analyste",
                      curator: "Référent",
                      owner: "Propriétaire",
                    }[m.role]
                  }
                </span>
                {owner && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => choose(m)}
                    disabled={busy}
                  >
                    Modifier
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}
        {owner && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void save(true);
            }}
          >
            <label>
              Identifiant du membre
              <input
                value={selected}
                className="w-full rounded border border-input bg-background px-3 py-2 text-foreground"
                onChange={(e) => {
                  const value = e.target.value;
                  const known = members.find(
                    (member) => member.user_id === value.trim(),
                  );
                  if (known) choose(known);
                  else {
                    setSelected(value);
                    setRole("analyst");
                    setSources([]);
                    setConnectionIds([]);
                  }
                }}
                maxLength={256}
                disabled={busy}
              />
            </label>
            <label>
              Rôle
              <select
                aria-label="Rôle"
                value={role}
                onChange={(e) => setRole(e.target.value as Member["role"])}
                disabled={busy}
              >
                <option value="viewer">Lecteur</option>
                <option value="analyst">Analyste</option>
                <option value="curator">Référent des connaissances</option>
                <option value="owner">Propriétaire</option>
              </select>
            </label>
            <fieldset disabled={busy}>
              <legend>Sources autorisées</legend>
              {(access.configured_sources ?? access.sources).map((source) => (
                <label key={source} className="scope-option">
                  <input
                    type="checkbox"
                    checked={sources.includes(source)}
                    onChange={() => setSources(toggle(sources, source))}
                  />
                  {source}
                </label>
              ))}
            </fieldset>
            {!!connections.length && (
              <fieldset disabled={busy}>
                <legend>Connexions API autorisées</legend>
                {connections.map((connection) => (
                  <label key={connection.id} className="scope-option">
                    <input
                      type="checkbox"
                      checked={connectionIds.includes(connection.id)}
                      onChange={() =>
                        setConnectionIds(toggle(connectionIds, connection.id))
                      }
                    />
                    {connection.label}
                  </label>
                ))}
              </fieldset>
            )}
            <div className="modal-actions">
              {members.some(
                (m) => m.user_id === selected && m.status === "active",
              ) && (
                <Button
                  type="button"
                  variant="outline"
                  disabled={busy}
                  onClick={() => void save(false)}
                >
                  Retirer l’accès
                </Button>
              )}
              <Button type="submit" disabled={busy || !selected.trim()}>
                {busy ? "Enregistrement…" : "Enregistrer"}
              </Button>
            </div>
          </form>
        )}
        {error && (
          <div role="alert" className="dialog-error">
            <p>{error}</p>
            <Button
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => setReload((n) => n + 1)}
            >
              Actualiser les accès
            </Button>
          </div>
        )}
      </DialogPopup>
    </Dialog>
  );
}
