import { useEffect, useMemo, useRef, useState } from "react";
import {
  SaveIcon,
  SearchIcon,
  CheckIcon,
  XIcon,
  RefreshCwIcon,
} from "lucide-react";
import { Button } from "../ui/button";
import { Dialog, DialogPopup } from "../ui/dialog";
import type { ProductClient } from "../../../../../packages/harness-mode/client";
import { ServiceError } from "../../../../../packages/harness-mode/client";
import { ANNOTATION_CATEGORIES } from "../../../../../packages/harness-mode/contracts";
import { categoryLabel } from "../../../../../packages/harness-mode/presentation";
import {
  KnowledgeClient,
  knowledgeBusinessContent,
  knowledgeExcerpt,
  knowledgeSummaryExcerpt,
  knowledgeProofs,
  knowledgeTitle,
  knowledgeScope,
  knowledgeStatusLabel,
  statusLabel,
  type KnowledgeItem,
  type KnowledgePolicy,
  type KnowledgeView,
  type KnowledgeFilters,
  type KnowledgeInbox,
} from "../../../../../packages/harness-mode/knowledge";

const failure = (error: unknown) =>
  error instanceof Error ? error.message : "La demande n’a pas abouti.";
const views: [KnowledgeView, string][] = [
  ["certified", "Certifiées dans cet espace"],
  ["personal", "Mes connaissances"],
  ["proposals", "Mes propositions"],
  ["personal_history", "Mon historique"],
  ["review", "À certifier"],
  ["historical", "Historique"],
];

export function KnowledgePanel({
  api,
  workspaceId,
  sessionId,
  initialView = "certified",
  onOpenSession,
  onChanged,
  canReview = false,
  savedFilters,
  onFiltersChange,
  personalInbox = false,
}: {
  api: ProductClient;
  workspaceId: string;
  sessionId?: string;
  initialView?: KnowledgeView;
  onOpenSession: (id: string) => void;
  onChanged?: () => void;
  canReview?: boolean;
  savedFilters?: KnowledgeFilters;
  onFiltersChange?: (filters: KnowledgeFilters) => void;
  personalInbox?: boolean;
}) {
  const client = useMemo(
    () => new KnowledgeClient(api, workspaceId),
    [api, workspaceId],
  );
  const [view, setView] = useState<KnowledgeView>(
    savedFilters?.view ?? initialView,
  );
  const [kind, setKind] = useState(savedFilters?.kind ?? "");
  const [status, setStatus] = useState(savedFilters?.status ?? "");
  const [category, setCategory] = useState(savedFilters?.category ?? "");
  const [source, setSource] = useState(savedFilters?.source ?? "");
  const [advanced, setAdvanced] = useState(false);
  const [requester, setRequester] = useState(savedFilters?.requester_id ?? "");
  const [steward, setSteward] = useState(savedFilters?.steward_id ?? "");
  const [after, setAfter] = useState(savedFilters?.created_after ?? "");
  const [before, setBefore] = useState(savedFilters?.created_before ?? "");
  const [scope, setScope] = useState(savedFilters?.scope ?? "");
  const [sort, setSort] = useState(savedFilters?.sort ?? "updated_at");
  const [query, setQuery] = useState(savedFilters?.q ?? "");
  const [items, setItems] = useState<KnowledgeItem[]>([]);
  const [total, setTotal] = useState(0);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<KnowledgeItem | null>(null);
  function changeView(next: KnowledgeView) {
    setStatus("");
    setView(next);
  }
  const epoch = useRef(0);
  useEffect(() => {
    onFiltersChange?.({
      view,
      kind,
      status,
      category,
      source,
      requester_id: requester,
      steward_id: steward,
      created_after: after,
      created_before: before,
      scope,
      sort,
      q: query,
    });
  }, [
    view,
    kind,
    status,
    category,
    source,
    requester,
    steward,
    after,
    before,
    scope,
    sort,
    query,
  ]);
  useEffect(() => {
    const controller = new AbortController();
    const generation = ++epoch.current;
    setItems([]);
    setSelected(null);
    setCursor(null);
    setLoading(true);
    setError("");
    const timer = setTimeout(
      () => {
        client
          .list(
            {
              view,
              kind,
              status,
              category,
              source,
              requester_id: requester,
              steward_id: steward,
              created_after: after,
              created_before: before,
              scope,
              sort,
              q: query,
              session_id: sessionId,
              limit: 50,
            },
            controller.signal,
          )
          .then((page) => {
            if (!controller.signal.aborted && generation === epoch.current) {
              setItems(page.items);
              setTotal(page.total);
              setCursor(page.next_cursor);
            }
          })
          .catch((e) => {
            if (!controller.signal.aborted) setError(failure(e));
          })
          .finally(() => {
            if (!controller.signal.aborted) setLoading(false);
          });
      },
      query ? 200 : 0,
    );
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [
    client,
    view,
    kind,
    status,
    category,
    source,
    requester,
    steward,
    after,
    before,
    scope,
    sort,
    query,
    sessionId,
    revision,
  ]);
  async function next() {
    if (!cursor || loading) return;
    const generation = epoch.current;
    setLoading(true);
    setError("");
    try {
      const page = await client.list({
        view,
        kind,
        status,
        category,
        source,
        requester_id: requester,
        steward_id: steward,
        created_after: after,
        created_before: before,
        scope,
        sort,
        q: query,
        session_id: sessionId,
        cursor,
        limit: 50,
      });
      if (generation === epoch.current) {
        setItems((old) => [
          ...old,
          ...page.items.filter((item) => !old.some((i) => i.id === item.id)),
        ]);
        setTotal(page.total);
        setCursor(page.next_cursor);
      }
    } catch (e) {
      if (generation === epoch.current) setError(failure(e));
    } finally {
      if (generation === epoch.current) setLoading(false);
    }
  }
  async function inspect(item: KnowledgeItem) {
    const generation = epoch.current;
    setError("");
    try {
      const current = await client.get(item.id);
      if (generation === epoch.current) setSelected(current);
    } catch (e) {
      if (generation === epoch.current) setError(failure(e));
    }
  }
  return (
    <section
      className="product-page knowledge-page"
      aria-label={
        personalInbox
          ? "Mes propositions"
          : sessionId
            ? "Propositions de la conversation"
            : "Connaissances"
      }
    >
      <div className="page-heading">
        <div>
          <h2>
            {personalInbox
              ? "Mes propositions"
              : sessionId
                ? "Propositions de la conversation"
                : "Connaissances"}
          </h2>
          <span className="scope-label">
            {sessionId
              ? "À accepter par le demandeur"
              : personalInbox
                ? "Votre espace personnel"
                : "Dans cet espace"}
          </span>
        </div>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => setRevision((v) => v + 1)}
          aria-label="Actualiser les connaissances"
        >
          <RefreshCwIcon className="size-4" />
        </Button>
      </div>
      {!sessionId && (
        <div
          className="page-tabs"
          role="tablist"
          aria-label="Vue des connaissances"
        >
          {(personalInbox
            ? ([
                ["proposals", "À accepter"],
                ["personal_history", "Mon historique"],
              ] as [KnowledgeView, string][])
            : views
          )
            .filter(
              ([value]) =>
                !["review", "historical"].includes(value) || canReview,
            )
            .map(([value, label]) => (
              <button
                key={value}
                role="tab"
                aria-selected={view === value}
                onClick={() => changeView(value)}
              >
                {label}
              </button>
            ))}
        </div>
      )}
      <div className="table-filters">
        <label className="search-field">
          <SearchIcon className="size-4" aria-hidden="true" />
          <input
            aria-label="Rechercher une connaissance"
            placeholder="Rechercher…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
        <label>
          Nature
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="">Toutes</option>
            <option value="annotation">Annotations</option>
            <option value="relation">Jointures</option>
          </select>
        </label>
        <label>
          Statut
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">Tous</option>
            <option value="proposed">À accepter</option>
            <option value="personal">Personnelles</option>
            <option value="certified">Certifiées</option>
            <option value="refused">Refusées</option>
            <option value="archived">Archivées</option>
          </select>
        </label>
        <label>
          Source
          <input
            className="filter-source"
            aria-label="Filtrer par source"
            placeholder="Toutes"
            value={source}
            onChange={(e) => setSource(e.target.value)}
          />
        </label>
        <label>
          Catégorie
          <select
            value={category}
            onChange={(e) => setCategory(e.target.value)}
          >
            <option value="">Toutes</option>
            {ANNOTATION_CATEGORIES.map((c) => (
              <option key={c} value={c}>
                {categoryLabel(c)}
              </option>
            ))}
          </select>
        </label>
      </div>
      <Button
        variant="ghost"
        size="sm"
        aria-expanded={advanced}
        onClick={() => setAdvanced((v) => !v)}
      >
        Autres filtres
      </Button>
      {advanced && (
        <div className="table-filters advanced-filters">
          <label>
            Demandeur
            <input
              aria-label="Filtrer par demandeur"
              value={requester}
              onChange={(e) => setRequester(e.target.value)}
            />
          </label>
          <label>
            Steward
            <input
              aria-label="Filtrer par steward"
              value={steward}
              onChange={(e) => setSteward(e.target.value)}
            />
          </label>
          <label>
            Créée depuis
            <input
              type="date"
              value={after}
              onChange={(e) => setAfter(e.target.value)}
            />
          </label>
          <label>
            Créée jusqu’au
            <input
              type="date"
              value={before}
              min={after || undefined}
              onChange={(e) => setBefore(e.target.value)}
            />
          </label>
          <label>
            Périmètre
            <input value={scope} onChange={(e) => setScope(e.target.value)} />
          </label>
          <label>
            Tri
            <select value={sort} onChange={(e) => setSort(e.target.value)}>
              <option value="updated_at">Mises à jour récentes</option>
              <option value="created_at">Créations récentes</option>
            </select>
          </label>
        </div>
      )}
      {error && (
        <div className="alert error" role="alert">
          {error}
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setRevision((v) => v + 1)}
          >
            Réessayer
          </Button>
        </div>
      )}
      <p className="result-count" role="status">
        {loading && !items.length
          ? "Chargement…"
          : `${total} connaissance${total === 1 ? "" : "s"}`}
      </p>
      <div className="table-scroll">
        <table className="product-table">
          <thead>
            <tr>
              <th>Connaissance</th>
              <th>Nature</th>
              <th>Objet et sources</th>
              <th>Statut</th>
              <th>Certification</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.id}>
                <td>
                  <button
                    className="table-record"
                    onClick={() => void inspect(item)}
                  >
                    {knowledgeExcerpt(item)}
                  </button>
                  {knowledgeSummaryExcerpt(item) && (
                    <small>{knowledgeSummaryExcerpt(item)}</small>
                  )}
                </td>
                <td>
                  {item.kind === "relation"
                    ? "Jointure"
                    : item.category
                      ? categoryLabel(item.category)
                      : "Annotation"}
                </td>
                <td>
                  {knowledgeScope(item)}
                  <small>{item.sources.join(" · ")}</small>
                </td>
                <td>{knowledgeStatusLabel(item)}</td>
                <td>{statusLabel(item.certification_status)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!loading && !error && !items.length && (
        <p className="page-empty">Aucune connaissance dans cette vue.</p>
      )}
      {cursor && (
        <Button
          variant="outline"
          disabled={loading}
          onClick={() => void next()}
        >
          Charger la suite
        </Button>
      )}
      {selected && (
        <KnowledgeDetail
          key={selected.id}
          client={client}
          item={selected}
          onClose={() => setSelected(null)}
          onOpenSession={onOpenSession}
          onChanged={() => {
            onChanged?.();
            setRevision((v) => v + 1);
          }}
        />
      )}
    </section>
  );
}

function StructuredValue({ value }: { value: unknown }) {
  if (value === null || value === undefined || value === "")
    return <span>—</span>;
  if (Array.isArray(value))
    return (
      <ul>
        {value.map((v, i) => (
          <li key={i}>
            <StructuredValue value={v} />
          </li>
        ))}
      </ul>
    );
  if (typeof value === "object")
    return (
      <dl className="record-fields">
        {Object.entries(value).map(([key, v]) => (
          <div key={key}>
            <dt>
              {(
                {
                  source: "Source",
                  target: "Cible",
                  keys: "Clés",
                  conditions: "Conditions",
                  cardinality: "Cardinalité",
                  description: "Description",
                  text: "Énoncé",
                  resource: "Objet",
                  temporal: "Temporalité",
                  join_type: "Type de jointure",
                  left: "Gauche",
                  right: "Droite",
                  predicate: "Condition",
                  provenance: "Provenance",
                  sql: "SQL",
                  title: "Titre",
                  method: "Méthode",
                  ref: "Référence",
                  origin: "Origine",
                  query: "Requête",
                  result: "Résultat",
                  observation: "Observation",
                  limitations: "Limites",
                  validation: "Validation",
                  definition_provenance: "Fondements de la jointure",
                  support: "Preuves déclarées",
                  confidence: "Confiance",
                  evidence: "Preuves",
                  kind: "Nature",
                } as Record<string, string>
              )[key] ?? key.replaceAll("_", " ")}
            </dt>
            <dd>
              <StructuredValue value={v} />
            </dd>
          </div>
        ))}
      </dl>
    );
  return <span className="preserve-whitespace">{String(value)}</span>;
}

export function KnowledgeDetail({
  client,
  item: initial,
  onClose,
  onChanged,
  onOpenSession,
}: {
  client: KnowledgeClient;
  item: KnowledgeItem;
  onClose: () => void;
  onChanged: () => void;
  onOpenSession: (id: string) => void;
}) {
  const [item, setItem] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [unavailable, setUnavailable] = useState(false);
  const [reason, setReason] = useState("");
  const [editPolicy, setEditPolicy] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [consult, setConsult] = useState(
    (initial.policy?.consult ?? []).join(", "),
  );
  const [exploit, setExploit] = useState(
    (initial.policy?.exploit ?? []).join(", "),
  );
  const attempt = useRef<{ command: string; key: string } | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  async function act(action: string) {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    const policy: KnowledgePolicy = {
      consult: consult
        .split(",")
        .map((v) => v.trim())
        .filter(Boolean),
      exploit: exploit
        .split(",")
        .map((v) => v.trim())
        .filter(Boolean),
    };
    const command = JSON.stringify({
      action,
      version: item.version_id,
      revision: item.state_revision,
      reason,
      policy: action === "policy" ? policy : null,
    });
    if (attempt.current?.command !== command)
      attempt.current = { command, key: crypto.randomUUID() };
    try {
      if (action === "verify") {
        const result = await client.verify(item, attempt.current.key);
        if (!alive.current) return;
        setNotice(
          item.status === "historical"
            ? "Réexamen ouvert. L’original est conservé."
            : "Vérification ouverte. L’original est conservé.",
        );
        onOpenSession(result.session_id);
      } else {
        const result =
          action === "policy"
            ? await client.policy(item, policy, attempt.current.key)
            : action === "correction"
              ? await client.correction(item, reason, attempt.current.key)
              : await client.mutate(item, action, attempt.current.key, reason);
        if (!alive.current) return;
        setItem(result);
        setEditPolicy(false);
        setArchiveOpen(false);
        setNotice("Modification enregistrée.");
      }
      attempt.current = null;
      onChanged();
    } catch (e) {
      if (!alive.current) return;
      setError(failure(e));
      if (e instanceof ServiceError && [401, 403, 404].includes(e.status))
        setUnavailable(true);
      if (e instanceof ServiceError && e.status === 409) {
        if (e.code === "knowledge_verification_unavailable")
          attempt.current = null;
        try {
          const current = await client.get(item.id);
          if (alive.current) {
            setItem(current);
            setConsult((current.policy?.consult ?? []).join(", "));
            setExploit((current.policy?.exploit ?? []).join(", "));
            setEditPolicy(false);
            setArchiveOpen(false);
            setNotice(
              "La fiche a été actualisée. Relisez-la avant de décider.",
            );
            attempt.current = null;
          }
        } catch (refreshError) {
          if (
            refreshError instanceof ServiceError &&
            [401, 403, 404].includes(refreshError.status)
          )
            setUnavailable(true);
        }
      }
    } finally {
      if (alive.current) setBusy(false);
    }
  }
  const [historyItems, setHistoryItems] = useState<KnowledgeItem[] | null>(
    null,
  );
  const [historyBusy, setHistoryBusy] = useState(false);
  const [historyEvents, setHistoryEvents] = useState<
    {
      id: string;
      operation: string;
      reason?: string;
      created_at: number | string;
    }[]
  >([]);
  const [historyError, setHistoryError] = useState("");
  const [members, setMembers] = useState<
    { user_id: string; display_name?: string; status: string }[]
  >([]);
  const [audienceError, setAudienceError] = useState("");
  useEffect(() => {
    if (!editPolicy) return;
    const controller = new AbortController();
    client
      .members(controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) {
          setMembers(result.members.filter((m) => m.status === "active"));
          setAudienceError("");
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) setAudienceError(failure(e));
      });
    return () => controller.abort();
  }, [client, editPolicy]);
  async function history() {
    setHistoryBusy(true);
    setHistoryError("");
    try {
      const result = await client.history(initial.id);
      if (alive.current) {
        setHistoryItems(result.items);
        setHistoryEvents(result.events);
      }
    } catch (e) {
      if (alive.current) {
        setHistoryError(failure(e));
        if (e instanceof ServiceError && [401, 403, 404].includes(e.status))
          setUnavailable(true);
      }
    } finally {
      if (alive.current) setHistoryBusy(false);
    }
  }
  const historical = item.version_id !== initial.version_id;
  const c = historical ? {} : item.capabilities;
  const audience = [
    {
      user_id: "*",
      display_name: "Membres autorisés de l’espace",
      status: "active",
    },
    ...members,
  ];
  function audienceChoice(
    value: string,
    next: boolean,
    current: string,
    update: (value: string) => void,
  ) {
    const ids = current
      .split(",")
      .map((v) => v.trim())
      .filter(Boolean);
    update(
      (next
        ? [...new Set([...ids, value])]
        : ids.filter((id) => id !== value)
      ).join(", "),
    );
  }
  useEffect(() => {
    if (
      !item.verification ||
      !["queued", "running", "waiting", "finalizing"].includes(
        item.verification.status,
      )
    )
      return;
    const controller = new AbortController();
    const timer = setInterval(() => {
      client
        .get(item.id, controller.signal)
        .then((current) => {
          if (!controller.signal.aborted) setItem(current);
        })
        .catch((e) => {
          if (!controller.signal.aborted) {
            setError(failure(e));
            if (e instanceof ServiceError && [401, 403, 404].includes(e.status))
              setUnavailable(true);
          }
        });
    }, 4000);
    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, [client, item.id, item.verification?.status]);
  if (unavailable)
    return (
      <Dialog
        open
        onOpenChange={(open) => {
          if (!open) onClose();
        }}
      >
        <DialogPopup className="modal" aria-label="Connaissance indisponible">
          <h2>Connaissance indisponible</h2>
          <p role="alert">
            {error ||
              historyError ||
              "Vos droits ne permettent plus de consulter cette connaissance."}
          </p>
        </DialogPopup>
      </Dialog>
    );
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <DialogPopup
        className="modal knowledge-detail"
        aria-label={
          item.kind === "relation" ? "Fiche de jointure" : "Fiche d’annotation"
        }
        showCloseButton={!busy}
      >
        <h2>
          {item.kind === "relation" ? "Jointure" : "Annotation"}
          {item.category ? ` · ${categoryLabel(item.category)}` : ""}
        </h2>
        <div className="record-status">
          <span>{knowledgeStatusLabel(item)}</span>
          <span>{statusLabel(item.certification_status)}</span>
          <span>
            {typeof item.revision === "number"
              ? `Version ${item.revision}`
              : "Révision courante"}
          </span>
        </div>
        {historical && (
          <p role="status" className="alert info">
            Révision historique.{" "}
            <button onClick={() => setItem(initial)}>
              Revenir à la révision courante
            </button>
          </p>
        )}
        <div className="knowledge-statement">
          {item.title && <h3>{item.title}</h3>}
          {item.kind === "relation" && item.summary && <p>{item.summary}</p>}
          <StructuredValue value={knowledgeBusinessContent(item)} />
        </div>
        <div className="record-meta">
          <h3>Périmètre</h3>
          <StructuredValue value={item.scope} />
          <p>{item.sources.join(" · ")}</p>
        </div>
        {item.session_id && (
          <p className="knowledge-source-session">
            <button
              className="table-record"
              disabled={item.source_session_available === false}
              onClick={() => onOpenSession(item.session_id!)}
            >
              {item.source_session_available === false
                ? "Conversation source indisponible"
                : "Ouvrir la conversation source"}
            </button>
          </p>
        )}
        {knowledgeProofs(item) != null && (
          <details className="record-provenance">
            <summary>Provenance et fondements</summary>
            <StructuredValue value={knowledgeProofs(item)} />
          </details>
        )}
        <p className="scope-label">
          {c.can_exploit
            ? "Exploitable avec vos droits actuels"
            : "Consultation uniquement"}
        </p>
        {item.status === "proposed" && c.can_accept && (
          <p>
            L’acceptation permet votre usage personnel et soumet cette version
            au steward.
          </p>
        )}
        {error && (
          <div className="alert error" role="alert">
            {error}
          </div>
        )}
        {notice && <p role="status">{notice}</p>}
        {item.verification && (
          <p className="verification-status" role="status">
            {["queued", "running", "waiting", "finalizing"].includes(
              item.verification.status,
            )
              ? "Vérification en cours"
              : item.verification.status === "completed"
                ? "Vérification terminée"
                : item.verification.available === false
                  ? "Conversation de vérification indisponible"
                  : "Vérification interrompue"}{" "}
            ·{" "}
            <button
              className="table-record"
              disabled={item.verification.available === false}
              onClick={() => onOpenSession(item.verification!.session_id)}
            >
              {item.verification.available === false
                ? "Conversation liée indisponible"
                : "Ouvrir la conversation liée"}
            </button>
          </p>
        )}
        {(c.can_certify || c.can_withdraw || c.can_request_correction) && (
          <label className="form-field">
            Motif
            <textarea
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              maxLength={4000}
            />
          </label>
        )}
        {editPolicy && (
          <fieldset disabled={busy}>
            <legend>Droits de cette connaissance</legend>
            {audienceError && <p role="alert">{audienceError}</p>}
            {[
              ["Consultation", consult, setConsult],
              ["Exploitation", exploit, setExploit],
            ].map(([label, value, update]) => (
              <fieldset className="choice-list" key={String(label)}>
                <legend>{String(label)}</legend>
                {audience.map((member) => (
                  <label key={member.user_id}>
                    <input
                      type="checkbox"
                      checked={String(value)
                        .split(",")
                        .map((v) => v.trim())
                        .includes(member.user_id)}
                      onChange={(e) =>
                        audienceChoice(
                          member.user_id,
                          e.target.checked,
                          String(value),
                          update as (v: string) => void,
                        )
                      }
                    />
                    {member.display_name ??
                      `Compte ${member.user_id.slice(0, 8)}`}
                  </label>
                ))}
              </fieldset>
            ))}
            <Button onClick={() => void act("policy")}>
              Enregistrer les droits
            </Button>
          </fieldset>
        )}
        <div className="record-actions">
          {c.can_request_correction && (
            <Button
              variant="outline"
              disabled={busy || !reason.trim()}
              onClick={() => void act("correction")}
            >
              Demander une correction
            </Button>
          )}
          <Button
            variant="ghost"
            disabled={historyBusy}
            onClick={() => void history()}
          >
            Historique des versions
          </Button>
        </div>
        {historyError && <p role="alert">{historyError}</p>}
        {historyItems && (
          <ul className="version-list">
            {historyItems.map((version, index) => (
              <li key={version.version_id}>
                <button
                  onClick={() => {
                    setItem(version);
                    setEditPolicy(false);
                  }}
                >
                  Révision{" "}
                  {typeof version.revision === "number"
                    ? version.revision
                    : historyItems.length - index}{" "}
                  · {knowledgeStatusLabel(version)} ·{" "}
                  {statusLabel(version.certification_status)}
                </button>
              </li>
            ))}
          </ul>
        )}
        {!!historyEvents.length && (
          <details>
            <summary>Décisions et motifs</summary>
            <ul>
              {historyEvents.map((event) => (
                <li key={event.id}>
                  <strong>
                    {(
                      {
                        accept: "Acceptation",
                        refuse: "Refus",
                        certify: "Certification",
                        reject: "Certification refusée",
                        withdraw: "Certification retirée",
                        request_correction: "Correction demandée",
                        policy: "Droits modifiés",
                      } as Record<string, string>
                    )[event.operation] ?? event.operation.replaceAll("_", " ")}
                  </strong>
                  {event.reason && (
                    <p className="preserve-whitespace">{event.reason}</p>
                  )}
                  <small>
                    {new Date(
                      typeof event.created_at === "number"
                        ? event.created_at * 1000
                        : event.created_at,
                    ).toLocaleString("fr-FR")}
                  </small>
                </li>
              ))}
            </ul>
          </details>
        )}
        <div className="record-actions">
          {c.can_accept && (
            <Button disabled={busy} onClick={() => void act("accept")}>
              <CheckIcon className="size-4" />
              Accepter
            </Button>
          )}
          {c.can_refuse && (
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => void act("refuse")}
            >
              <XIcon className="size-4" />
              Refuser
            </Button>
          )}
          {(c.can_verify || item.verification) && (
            <Button
              variant="outline"
              disabled={busy || !c.can_verify}
              onClick={() => void act("verify")}
            >
              <SearchIcon className="size-4" />
              {item.verification?.relaunch_required
                ? "Relancer la vérification"
                : item.status === "historical"
                  ? "Réexaminer"
                  : "Vérifier"}
            </Button>
          )}
          {!c.can_verify &&
            item.verification &&
            ["queued", "running", "waiting", "finalizing"].includes(
              item.verification.status,
            ) && (
              <span className="scope-label">
                Une vérification est déjà en cours.
              </span>
            )}
          {c.can_certify && (
            <>
              <Button disabled={busy} onClick={() => void act("certify")}>
                Certifier pour cet espace
              </Button>
              <Button
                variant="outline"
                disabled={busy || !reason.trim()}
                onClick={() => void act("reject")}
              >
                Refuser la certification
              </Button>
            </>
          )}
          {c.can_withdraw && (
            <Button
              variant="outline"
              disabled={busy || !reason.trim()}
              onClick={() => void act("withdraw")}
            >
              Retirer la certification
            </Button>
          )}
          {c.can_archive && (
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => setArchiveOpen(true)}
            >
              Archiver
            </Button>
          )}
          {(c.can_edit_policy || c.can_change_policy) && (
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => setEditPolicy((v) => !v)}
            >
              Droits
            </Button>
          )}
        </div>
        {archiveOpen && (
          <Dialog
            open
            onOpenChange={(open) => {
              if (!busy) setArchiveOpen(open);
            }}
          >
            <DialogPopup
              className="modal"
              aria-label="Archiver cette connaissance"
              showCloseButton={!busy}
            >
              <h2>Archiver cette connaissance ?</h2>
              <p className="dialog-conversation-title">
                {knowledgeTitle(item)}
              </p>
              <p>
                Son exploitation s’arrête, y compris pour sa version diffusée à
                l’espace. L’historique est conservé. Les copies déjà exportées
                ne sont pas rappelées.
              </p>
              <label className="form-field">
                Motif de l’archivage
                <textarea
                  required
                  value={reason}
                  maxLength={4000}
                  disabled={busy}
                  onChange={(event) => setReason(event.target.value)}
                />
              </label>
              {error && (
                <p className="dialog-error" role="alert">
                  {error}
                </p>
              )}
              <div className="modal-actions">
                <Button
                  autoFocus
                  variant="outline"
                  disabled={busy}
                  onClick={() => setArchiveOpen(false)}
                >
                  Annuler
                </Button>
                <Button
                  variant="destructive"
                  disabled={busy || !reason.trim() || !c.can_archive}
                  onClick={() => void act("archive")}
                >
                  {busy ? "En cours…" : "Confirmer l’archivage"}
                </Button>
              </div>
            </DialogPopup>
          </Dialog>
        )}
      </DialogPopup>
    </Dialog>
  );
}

export function useKnowledgeInbox({
  api,
  workspaceId,
  actorId,
  revision,
}: {
  api: ProductClient;
  workspaceId?: string;
  actorId?: string;
  revision: number;
}) {
  const [inbox, setInbox] = useState<KnowledgeInbox | null>(null);
  const [error, setError] = useState(false);
  const scope = `${actorId ?? ""}:${workspaceId ?? ""}`;
  const loadedScope = useRef("");
  useEffect(() => {
    const controller = new AbortController();
    let pending = false;
    if (loadedScope.current !== scope) {
      setInbox(null);
      setError(false);
    }
    if (!workspaceId || !actorId) return () => controller.abort();
    const refresh = async () => {
      if (pending || controller.signal.aborted) return;
      pending = true;
      try {
        const current = await new KnowledgeClient(api, workspaceId).inbox(
          controller.signal,
        );
        if (
          !controller.signal.aborted &&
          current.workspace_id === workspaceId
        ) {
          loadedScope.current = scope;
          setInbox(current);
          setError(false);
        }
      } catch {
        if (!controller.signal.aborted) setError(true);
      } finally {
        pending = false;
      }
    };
    void refresh();
    const timer = setInterval(() => void refresh(), 12000);
    window.addEventListener("focus", refresh);
    return () => {
      controller.abort();
      clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [api, scope, workspaceId, actorId, revision]);
  return { inbox: loadedScope.current === scope ? inbox : null, error };
}

export function ProposalBadge({
  count,
  error,
  onOpen,
}: {
  count: number | null;
  error: boolean;
  onOpen: () => void;
}) {
  return (
    <Button
      variant="ghost-muted"
      size="sm"
      className={`proposal-badge${count ? " has-proposals" : ""}`}
      aria-label={
        error
          ? "Propositions : compteur indisponible"
          : `${count ?? "…"} propositions en attente`
      }
      title="Mes propositions"
      onClick={onOpen}
    >
      <SaveIcon className="size-4" />
      <span aria-hidden="true">{error ? "!" : (count ?? "…")}</span>
    </Button>
  );
}
