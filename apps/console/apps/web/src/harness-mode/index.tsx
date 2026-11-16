import { TaskFailures } from "./TaskFailures";
import React, {
  useEffect,
  useRef,
  useState,
  useCallback,
  useMemo,
  type ReactNode,
} from "react";
import { createRoot } from "react-dom/client";
import { CommandPalette } from "../components/CommandPalette";
import { ChatView } from "../components/ChatView";
import { Dialog, DialogPopup } from "../components/ui/dialog";
import { Menu, MenuTrigger, MenuPopup, MenuItem } from "../components/ui/menu";
import {
  MoreHorizontalIcon,
  PanelLeftIcon,
  PencilIcon,
  Trash2Icon,
  CommandIcon,
  RefreshCwIcon,
  XIcon,
  UsersIcon,
  Share2Icon,
} from "lucide-react";
import { BrandMark } from "../components/harness/ProductBrand";
import { ConversationSidebar } from "../components/harness/ConversationSidebar";
import { useConversationOutputs } from "../components/harness/ConversationArtifacts";
import {
  ConversationSharing,
  WorkspaceMembers,
} from "../components/harness/CollaborationPanel";
import { TooltipProvider } from "../components/ui/tooltip";
import "katex/dist/katex.min.css";
import "./t3.css";
import { Button } from "../components/ui/button";
import { Badge } from "../components/ui/badge";
import {
  ProductClient,
  ServiceError,
  StalePresentationResponse,
} from "../../../../packages/harness-mode/client";
import {
  EMPTY_CHAT,
  isProductEvent,
  type ChatState,
  type ServiceStatus,
  type Identity,
  type Session,
  type Decision,
  type Account,
  type ModelCatalog,
  type ModelChoice,
  type HistoryPage,
  type UsageReport,
  type Message,
  type ToolActivity,
} from "../../../../packages/harness-mode/contracts";
import {
  applyEvent,
  mergeHistory,
  presentText,
  safeLink,
} from "../../../../packages/harness-mode/presentation";
import {
  taskIsActive,
  isProgressEvent,
  identityRenewalDelay,
  responseStatus,
} from "../../../../packages/harness-mode/stream-recovery";
import { reconcileSession } from "../../../../packages/harness-mode/sessions";
import {
  toModelChoice,
  selectionRevision,
  nextModelOptions,
  normalizedModelOptions,
} from "../../../../packages/harness-mode/model-choice";
import { modelUnavailableReason } from "../../../../packages/harness-mode/model-catalog";
import {
  connectionCatalog,
  connectionReason,
  workConnections,
  defaultWorkConnection,
} from "../../../../packages/harness-mode/connections";
import "./styles.css";
import "./brand.css";

import { api } from "./service";
import {
  Consent,
  NewConversation,
  BusinessDialog,
  UsagePresentation,
} from "./dialogs";
import { ObjectInspector } from "../components/harness/ObjectInspector";
import { objectReferencePath } from "../../../../packages/harness-mode/object-references";
import {
  conversationAllows,
  workspaceAllows,
  workspaceCanCreate,
} from "../../../../packages/harness-mode/permissions";
import {
  newKnowledgeNotifications,
  type KnowledgeFilters,
} from "../../../../packages/harness-mode/knowledge";
import { HubPage } from "../components/harness/HubPage";
import {
  KnowledgePanel,
  ProposalBadge,
  useKnowledgeInbox,
} from "../components/harness/KnowledgePanel";
import { AdminPage } from "../components/harness/AdminPage";
import { DocumentsPanel } from "../components/harness/DocumentsPanel";
import { useConversationDocuments } from "../components/harness/useConversationDocuments";
import {
  documentMention,
  resolveDocumentMentions,
} from "../../../../packages/harness-mode/document-mentions";
import {
  readProductRoute,
  productRouteHash,
  type ProductRoute,
} from "../../../../packages/harness-mode/navigation";
import {
  groupConversationOutputs,
  type ConversationDocument,
} from "../../../../packages/harness-mode/documents";
import "./product-pages.css";
declare global {
  interface Window {
    harnessDesktop?: {
      login(): Promise<void>;
      openExternal(url: string): Promise<void>;
      version(): Promise<string>;
    };
  }
}
type ContentPage = {
  presentation_version: number;
  item_id: string;
  snapshot_sequence: number;
  text: string;
  offset: number;
  has_more: boolean;
  next_cursor: string | null;
  content_type: string;
};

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
function App() {
  const [demoIdentities, setDemoIdentities] = useState<
    { id: string; label: string; profile: string }[]
  >([]);
  const [demoPersona, setDemoPersona] = useState("");
  const [demoSwitching, setDemoSwitching] = useState(false);
  const [referencePath, setReferencePath] = useState<string | null>(null);
  const [route, setRoute] = useState(() =>
    readProductRoute(window.location.hash),
  );
  const [workspaceChoice, setWorkspaceChoice] = useState(
    route.workspaceId ?? "",
  );
  const [proposalsLanding, setProposalsLanding] = useState(0);
  const [documentsOpen, setDocumentsOpen] = useState(false);
  const [knowledgeRevision, setKnowledgeRevision] = useState(0);
  const [selectedDocuments, setSelectedDocuments] = useState<
    ConversationDocument[]
  >([]);
  const documentSelections = useRef<Record<string, ConversationDocument[]>>({});
  const documentSelectionRestore = useRef<Record<string, string[]>>({});
  const knowledgeFilters = useRef<Record<string, KnowledgeFilters>>({});
  const presentedKnowledgeNotifications = useRef(
    new Map<string, Set<string>>(),
  );
  function navigate(next: ProductRoute) {
    if (next.workspaceId) setWorkspaceChoice(next.workspaceId);
    window.location.hash = productRouteHash(next);
    setRoute(next);
  }
  useEffect(() => {
    const update = () => {
      const next = readProductRoute(window.location.hash);
      setRoute(next);
      if (next.workspaceId) setWorkspaceChoice(next.workspaceId);
    };
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, []);
  const [status, setStatus] = useState<ServiceStatus | null>(null),
    [identity, setIdentity] = useState<Identity | null>(null),
    [sessions, setSessions] = useState<Session[]>([]),
    [active, setActive] = useState<Session | null>(null),
    [chat, setChat] = useState<ChatState>({ ...EMPTY_CHAT }),
    [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [loading, setLoading] = useState(true),
    [newOpen, setNewOpen] = useState(false),
    [needsReadmission, setNeedsReadmission] = useState(false),
    [draft, setDraft] = useState(""),
    [sending, setSending] = useState(false),
    [connection, setConnection] = useState("Connexion au service…");
  const [paletteOpen, setPaletteOpen] = useState(false);
  const canCreateConversations = Boolean(
    identity?.workspaces.some(workspaceCanCreate),
  );
  function openNewConversation() {
    if (canCreateConversations) setNewOpen(true);
  }
  const [changingChoice, setChangingChoice] = useState(false);
  const [quietFor, setQuietFor] = useState(0);
  const [sidebarOpen, setSidebarOpen] = useState(() => window.innerWidth > 850);
  const [compactViewport, setCompactViewport] = useState(
    () => window.innerWidth <= 850,
  );
  const [sessionQuery, setSessionQuery] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<Session | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const deleteOperation = useRef<string | null>(null);
  const [renameTarget, setRenameTarget] = useState<Session | null>(null);
  const [shareTarget, setShareTarget] = useState<Session | null>(null);
  const [connectionTarget, setConnectionTarget] = useState<Session | null>(
    null,
  );
  const [membersWorkspace, setMembersWorkspace] = useState<string | null>(null);
  useEffect(() => {
    setShareTarget(null);
    setConnectionTarget(null);
    setMembersWorkspace(null);
  }, [identity?.user_id]);
  const [renameSaving, setRenameSaving] = useState(false);
  const [renameError, setRenameError] = useState("");
  useEffect(() => {
    const query = window.matchMedia("(max-width: 850px)");
    const update = () => {
      setCompactViewport(query.matches);
      if (query.matches) setSidebarOpen(false);
    };
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null),
    [choice, setChoice] = useState<ModelChoice | null>(null),
    [usage, setUsage] = useState<{ kind: string; report: UsageReport } | null>(
      null,
    ),
    [historyCursor, setHistoryCursor] = useState<string | null>(null),
    [historyBusy, setHistoryBusy] = useState(false),
    [renaming, setRenaming] = useState(false),
    [renameValue, setRenameValue] = useState("");
  const drafts = useRef<Record<string, string>>({});
  // A late list observation cannot undo a newer live task event.
  const activityRevisions = useRef(new Map<string, number>());
  const activeIdRef = useRef<string | null>(null);
  activeIdRef.current = active?.id ?? null;
  async function loadCatalog(workspace: string, signal?: AbortSignal) {
    const data = await api.request<ModelCatalog>(
      `/api/v1/model-catalog?workspace_id=${encodeURIComponent(workspace)}`,
      { signal },
    );
    if (data.presentation_version !== 2)
      throw new Error("Contrat de présentation incompatible.");
    if (!signal?.aborted) setCatalog(data);
    return data;
  }
  async function changeChoice(value: ModelChoice) {
    if (!active || changingChoice) return;
    const view = viewRef.current;
    setChangingChoice(true);
    try {
      const updated = await api.request<Session>(
        `/api/v1/sessions/${encodeURIComponent(active.id)}/readmit`,
        {
          method: "POST",
          body: JSON.stringify(
            selectionRevision(
              active.account_id,
              value,
              active.connection_id ?? active.selection?.connection_id,
            ),
          ),
        },
      );
      if (view !== viewRef.current) return;
      setChoice(toModelChoice(updated.selection ?? value));
      setError("");
      setActive((previous) =>
        previous?.id === updated.id
          ? reconcileSession(previous, updated)
          : previous,
      );
      setSessions((list) =>
        list.map((s) =>
          s.id === updated.id ? reconcileSession(s, updated) : s,
        ),
      );
    } catch (e) {
      if (view === viewRef.current) fail(e);
    } finally {
      setChangingChoice(false);
    }
  }
  async function showUsage(kind: "usage" | "cost") {
    if (!active) return;
    const view = viewRef.current;
    try {
      const report = await api.request<UsageReport>(
        `/api/v1/usage?workspace_id=${encodeURIComponent(active.workspace_id)}&session_id=${encodeURIComponent(active.id)}`,
      );
      if (view === viewRef.current) setUsage({ kind, report });
    } catch (e) {
      if (view === viewRef.current) fail(e);
    }
  }
  async function olderHistory() {
    if (!active || !historyCursor || historyBusy) return;
    const view = viewRef.current;
    setHistoryBusy(true);
    try {
      const page = await api.request<HistoryPage>(
        `/api/v1/sessions/${encodeURIComponent(active.id)}/history?limit=100&cursor=${encodeURIComponent(historyCursor)}`,
      );
      if (view !== viewRef.current) return;
      setChat((previous) => {
        const next = mergeHistory(previous, page);
        stateRef.current = next;
        return next;
      });
      setHistoryCursor(page.next_cursor);
    } catch (e) {
      if (view === viewRef.current) fail(e);
    } finally {
      if (view === viewRef.current) setHistoryBusy(false);
    }
  }
  const contentLoads = useRef(new Set<string>());
  async function loadContent(item: Message | ToolActivity) {
    if (!active || !item.content_url || contentLoads.current.has(item.id))
      return;
    const view = viewRef.current,
      sessionId = active.id;
    const expected = `/api/v1/sessions/${encodeURIComponent(sessionId)}/history/items/${encodeURIComponent(item.id)}/content`;
    const contentURL = new URL(item.content_url, window.location.origin);
    if (
      contentURL.origin !== window.location.origin ||
      contentURL.pathname !== expected ||
      contentURL.hash ||
      [...contentURL.searchParams.keys()].some((key) => key !== "cursor")
    ) {
      fail(
        new ServiceError(
          400,
          "invalid_content_url",
          "Le lien de ce contenu n’est pas valide.",
        ),
      );
      return;
    }
    contentLoads.current.add(item.id);
    setNotice("Chargement du contenu complet…");
    try {
      let cursor: string | null = contentURL.searchParams.get("cursor"),
        parts: string[] = [],
        snapshot = 0,
        contentType = "",
        offset = 0;
      do {
        const result: ContentPage = await api.request<ContentPage>(
          expected + (cursor ? `?cursor=${encodeURIComponent(cursor)}` : ""),
        );
        if (view !== viewRef.current) return;
        if (
          result.presentation_version !== 2 ||
          result.item_id !== item.id ||
          result.offset !== offset ||
          typeof result.text !== "string"
        )
          throw new ServiceError(
            409,
            "content_inconsistent",
            "La lecture de ce contenu a changé ; rechargez l’historique.",
          );
        parts.push(result.text);
        offset += Array.from(result.text).length;
        snapshot = result.snapshot_sequence;
        contentType = result.content_type;
        if (result.has_more && !result.next_cursor)
          throw new Error("Contenu incomplet");
        cursor = result.has_more ? result.next_cursor : null;
      } while (cursor);
      const text = parts.join("");
      const full = !("role" in item)
        ? contentType === "application/json"
          ? JSON.parse(text)
          : { details: text }
        : null;
      if (
        full &&
        contentType === "application/json" &&
        (full.id !== item.id || full.kind !== "activity")
      )
        throw new ServiceError(
          409,
          "content_identity_mismatch",
          "Ce contenu ne correspond pas à la consultation demandée.",
        );
      setChat((previous) => {
        let next = previous;
        if ("role" in item) {
          next = {
            ...previous,
            messages: previous.messages.map((message) =>
              message.id === item.id && (message.last_sequence ?? 0) <= snapshot
                ? { ...message, text, content_state: "ready" }
                : message,
            ),
          };
        } else {
          next = {
            ...previous,
            activities: previous.activities.map((activity) =>
              activity.id === item.id && activity.last_sequence <= snapshot
                ? { ...activity, ...full, content_state: "ready" }
                : activity,
            ),
          };
        }
        stateRef.current = next;
        return next;
      });
      setNotice("");
    } catch (e) {
      if (view === viewRef.current) fail(e);
    } finally {
      contentLoads.current.delete(item.id);
    }
  }
  const renameCancelled = useRef(false);
  const renameAttempt = useRef<{
      session: string;
      title: string;
      revision: number;
      key: string;
    } | null>(null),
    renameBusy = useRef(false),
    sendBusy = useRef(new Set<string>());
  const viewRef = useRef("");
  viewRef.current = `${identity?.user_id ?? ""}:${active?.id ?? ""}:${active?.binding_id ?? ""}`;
  function openRename(session: Session) {
    if (
      !conversationAllows(
        session,
        identity?.workspaces ?? [],
        "conversation.rename",
      )
    )
      return;
    if (session.access && session.access.access !== "owner") return;
    setRenameTarget(session);
    setRenameError("");
    setRenameValue(session.title);
    renameCancelled.current = false;
    setRenaming(true);
    if (compactViewport) setSidebarOpen(false);
  }
  async function rename() {
    const target = renameTarget ?? active;
    if (!target || !renameValue.trim() || renameBusy.current) return;
    renameBusy.current = true;
    setRenameSaving(true);
    setRenameError("");
    const view = viewRef.current,
      title = renameValue.trim(),
      revision = target.title_revision ?? 0;
    let attempt = renameAttempt.current;
    if (!attempt || attempt.session !== target.id || attempt.title !== title) {
      attempt = {
        session: target.id,
        title,
        revision,
        key: crypto.randomUUID(),
      };
      renameAttempt.current = attempt;
    }
    try {
      const updated = await api.request<Session>(
        `/api/v1/sessions/${encodeURIComponent(target.id)}/title`,
        {
          method: "POST",
          body: JSON.stringify({
            title,
            expected_revision: attempt.revision,
            idempotency_key: attempt.key,
          }),
        },
      );
      if (view !== viewRef.current) return;
      setSessions((list) =>
        list.map((s) =>
          s.id === updated.id ? reconcileSession(s, updated) : s,
        ),
      );
      setActive((previous) =>
        previous?.id === updated.id
          ? reconcileSession(previous, updated)
          : previous,
      );
      setRenaming(false);
      renameAttempt.current = null;
    } catch (e) {
      if (view !== viewRef.current || e instanceof StalePresentationResponse)
        return;
      if (e instanceof ServiceError && e.status === 401) {
        fail(e);
        return;
      }
      setRenameError(
        e instanceof ServiceError
          ? e.message
          : "Le titre n’a pas pu être enregistré. Vous pouvez réessayer.",
      );
      if (e instanceof ServiceError && e.code === "title_revision_conflict") {
        renameAttempt.current = null;
        try {
          const latest = await api.request<{ sessions: Session[] }>(
            "/api/v1/sessions",
          );
          if (view !== viewRef.current) return;
          const current = latest.sessions.find(
            (session) => session.id === target.id,
          );
          if (current) setRenameTarget(current);
          setSessions(latest.sessions);
        } catch {
          /* Keep the original, actionable conflict visible. */
        }
      }
    } finally {
      renameBusy.current = false;
      setRenameSaving(false);
    }
  }
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (
        document.querySelector(
          '[role="dialog"], [role="alertdialog"], [role="menu"]',
        )
      )
        return;
      if (
        (e.ctrlKey || e.metaKey) &&
        e.key.toLocaleLowerCase() === "k" &&
        !e.repeat &&
        identity &&
        !newOpen &&
        !renaming &&
        !deleteTarget &&
        !usage
      ) {
        e.preventDefault();
        setPaletteOpen((value) => !value);
        return;
      }
      if (
        e.altKey &&
        e.key.toLocaleLowerCase() === "n" &&
        identity &&
        canCreateConversations &&
        !e.repeat &&
        !newOpen &&
        !renaming &&
        !deleteTarget
      ) {
        e.preventDefault();
        openNewConversation();
        return;
      }
      if (
        e.key === "F2" &&
        route.page === "chat" &&
        active &&
        !e.repeat &&
        !newOpen &&
        !renaming &&
        !deleteTarget &&
        !usage
      ) {
        e.preventDefault();
        openRename(active);
      }
    }
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [
    active,
    identity,
    newOpen,
    renaming,
    deleteTarget,
    usage,
    route.page,
    canCreateConversations,
  ]);
  const failRef = useRef<(error: unknown) => void>(() => {});
  const openExternal = useCallback((url: string) => {
    void window.harnessDesktop
      ?.openExternal(url)
      .catch((error) => failRef.current(error));
  }, []);
  const messageAttempts = useRef(
    new Map<
      string,
      { session: string; text: string; key: string; documentIds: string }
    >(),
  );
  const identityRef = useRef<Identity | null>(null),
    refreshGeneration = useRef(0);
  const suspendedView = useRef<{
    userId: string;
    route: ProductRoute;
    drafts: Record<string, string>;
    documentSelectionIds: Record<string, string[]>;
  } | null>(null);
  const stateRef = useRef(chat),
    streamAbort = useRef<AbortController | null>(null),
    messageAttempt = useRef<{
      session: string;
      text: string;
      key: string;
      documentIds: string;
    } | null>(null),
    [clock, setClock] = useState(Date.now());
  useEffect(() => {
    stateRef.current = chat;
  }, [chat]);
  useEffect(() => {
    const pending = chat.decisions.filter((d) => d.status === "pending");
    if (!pending.length) return;
    setClock(Date.now());
    const t = setInterval(() => {
      const now = Date.now();
      setClock(now);
      if (pending.every((d) => d.expires_at * 1000 <= now)) clearInterval(t);
    }, 1000);
    return () => clearInterval(t);
  }, [chat.decisions]);
  function clearPresentation() {
    suspendedView.current = null;
    streamAbort.current?.abort();
    api.invalidatePresentation();
    stateRef.current = { ...EMPTY_CHAT };
    messageAttempt.current = null;
    messageAttempts.current.clear();
    setActive(null);
    setPaletteOpen(false);
    renameCancelled.current = true;
    setRenaming(false);
    setRenameTarget(null);
    setRenameValue("");
    setDeleteTarget(null);
    setDeleteBusy(false);
    setDeleteError("");
    deleteOperation.current = null;
    setSessionQuery("");
    renameAttempt.current = null;
    sendBusy.current.clear();
    setHistoryCursor(null);
    setCatalog(null);
    setChoice(null);
    setUsage(null);
    drafts.current = {};
    documentSelections.current = {};
    documentSelectionRestore.current = {};
    knowledgeFilters.current = {};
    presentedKnowledgeNotifications.current.clear();
    setSelectedDocuments([]);
    setDocumentsOpen(false);
    setReferencePath(null);
    navigate({ page: "home" });
    setChat({ ...EMPTY_CHAT });
    setSessions([]);
    activityRevisions.current.clear();
    setDraft("");
    setNotice("");
    setNeedsReadmission(false);
    setNewOpen(false);
    setSending(false);
  }
  function requireLogin(error: ServiceError) {
    const userId = identityRef.current?.user_id;
    const suspended =
      ["identity_expired", "authentication_required"].includes(error.code) &&
      userId
        ? {
            userId,
            route: readProductRoute(window.location.hash),
            drafts: drafts.current,
            documentSelectionIds: Object.fromEntries(
              Object.entries(documentSelections.current).map(([id, items]) => [
                id,
                items.map((item) => item.id),
              ]),
            ),
          }
        : null;
    refreshGeneration.current++;
    clearPresentation();
    suspendedView.current = suspended;
    identityRef.current = null;
    setIdentity(null);
    setConnection("Connexion à votre compte requise");
    setLoading(false);
  }
  const fail = (e: unknown) => {
    if (e instanceof StalePresentationResponse) return;
    setError(
      e instanceof ServiceError
        ? e.message
        : e instanceof TypeError
          ? "Le service est momentanément inaccessible. La demande n’a pas été rejouée."
          : "Le service a rencontré une difficulté.",
    );
    if (
      e instanceof ServiceError &&
      e.code === "session_readmission_required"
    ) {
      setNeedsReadmission(true);
      streamAbort.current?.abort();
      setChat((previous) => ({
        ...previous,
        decisions: previous.decisions.map((d) =>
          d.status === "pending" ? { ...d, status: "superseded" } : d,
        ),
      }));
    }
    if (
      e instanceof ServiceError &&
      (e.status === 401 || e.code === "identity_revoked")
    ) {
      requireLogin(e);
    }
  };
  failRef.current = fail;
  async function refresh() {
    const generation = ++refreshGeneration.current;
    setLoading(true);
    setError("");
    try {
      const status = await api.request<ServiceStatus>("/api/v1/status");
      if (generation !== refreshGeneration.current) return;
      if (status.schema_version !== 1 || status.presentation_version !== 2)
        throw new ServiceError(
          409,
          "presentation_incompatible",
          "Ce client nécessite un serveur compatible avec la présentation version 2. Mettez le serveur à jour avant de poursuivre.",
        );
      setStatus(status);
      const me = await api.request<Identity>("/api/v1/me");
      if (generation !== refreshGeneration.current) return;
      if (identityRef.current && identityRef.current.user_id !== me.user_id)
        clearPresentation();
      if (suspendedView.current?.userId !== me.user_id)
        suspendedView.current = null;
      identityRef.current = me;
      setIdentity(me);
      const list = await api.request<{ sessions: Session[] }>(
        "/api/v1/sessions",
      );
      if (generation !== refreshGeneration.current) return;
      setSessions(list.sessions ?? []);
      const suspended = suspendedView.current;
      if (suspended) {
        suspendedView.current = null;
        drafts.current = Object.fromEntries(
          list.sessions
            .filter((session) => Object.hasOwn(suspended.drafts, session.id))
            .map((session) => [session.id, suspended.drafts[session.id]]),
        );
        documentSelectionRestore.current = Object.fromEntries(
          list.sessions
            .filter((session) =>
              Object.hasOwn(suspended.documentSelectionIds, session.id),
            )
            .map((session) => [
              session.id,
              suspended.documentSelectionIds[session.id],
            ]),
        );
        if (
          suspended.route.page !== "chat" ||
          list.sessions.some(
            (session) => session.id === suspended.route.sessionId,
          )
        )
          navigate(suspended.route);
      }
      setActive((previous) => {
        if (!previous) return null;
        const updated = list.sessions?.find(
          (session) => session.id === previous.id,
        );
        return updated ? reconcileSession(previous, updated) : null;
      });
      setConnection("Connecté au service");
    } catch (e) {
      if (
        generation !== refreshGeneration.current ||
        e instanceof StalePresentationResponse
      )
        return;
      if (e instanceof ServiceError && e.status === 401) {
        if (identityRef.current) requireLogin(e);
        else setConnection("Connexion à votre compte requise");
      } else {
        fail(e);
        setConnection("Service momentanément inaccessible");
      }
    } finally {
      if (generation === refreshGeneration.current) setLoading(false);
    }
  }
  useEffect(() => {
    void refresh();
    return () => streamAbort.current?.abort();
  }, []);
  useEffect(() => {
    const actor = identity?.user_id;
    const expiresAt = identity?.expires_at;
    if (
      status?.deployment_mode !== "private_local_demo" ||
      !actor ||
      typeof expiresAt !== "number" ||
      !Number.isFinite(expiresAt)
    )
      return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let retryDelay = 1000;
    let renewing = false;
    async function renew() {
      if (
        controller.signal.aborted ||
        renewing ||
        identityRef.current?.user_id !== actor
      )
        return;
      renewing = true;
      try {
        const renewed = await api.request<{
          user_id: string;
          expires_at: number;
        }>("/auth/demo/renew", {
          method: "POST",
          signal: AbortSignal.any([
            controller.signal,
            AbortSignal.timeout(8000),
          ]),
        });
        const current = identityRef.current;
        if (controller.signal.aborted || !current || current.user_id !== actor)
          return;
        if (renewed.user_id !== actor) {
          fail(
            new ServiceError(
              401,
              "identity_changed",
              "Votre compte actif a changé.",
            ),
          );
          return;
        }
        if (
          !Number.isFinite(renewed.expires_at) ||
          renewed.expires_at <= expiresAt!
        )
          throw new Error("Échéance de connexion non renouvelée.");
        const updated = {
          ...current,
          expires_at: renewed.expires_at,
        };
        identityRef.current = updated;
        setIdentity(updated);
      } catch (e) {
        if (controller.signal.aborted || e instanceof StalePresentationResponse)
          return;
        const remaining = expiresAt! * 1000 - Date.now();
        if (e instanceof ServiceError && e.status === 401) {
          if (
            remaining <= 0 &&
            e.code !== "identity_revoked" &&
            e.code !== "identity_changed"
          )
            fail(
              new ServiceError(
                401,
                "identity_expired",
                "Votre connexion a expiré.",
              ),
            );
          else fail(e);
        } else if (
          remaining > 0 &&
          (e instanceof TypeError ||
            (e instanceof DOMException && e.name === "TimeoutError"))
        ) {
          timer = setTimeout(
            () => void renew(),
            Math.min(retryDelay, remaining),
          );
          retryDelay = Math.min(15000, retryDelay * 2);
        } else if (remaining > 0) {
          timer = setTimeout(() => void renew(), remaining);
        } else {
          fail(
            new ServiceError(
              401,
              "identity_expired",
              "Votre connexion a expiré.",
            ),
          );
        }
      } finally {
        renewing = false;
      }
    }
    const delay = identityRenewalDelay(expiresAt);
    const renewAt = Date.now() + delay;
    timer = setTimeout(() => void renew(), delay);
    const onVisible = () => {
      if (document.visibilityState === "visible" && Date.now() >= renewAt) {
        clearTimeout(timer);
        void renew();
      }
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      controller.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [status?.deployment_mode, identity?.user_id, identity?.expires_at]);
  const hasKnownBusySession = sessions.some((session) => session.busy);
  useEffect(() => {
    const actor = identity?.user_id;
    if (!actor) return;
    const controller = new AbortController();
    let pending = false;
    async function refreshActivity() {
      if (pending || controller.signal.aborted) return;
      pending = true;
      const generation = refreshGeneration.current;
      const revisions = new Map(activityRevisions.current);
      try {
        const result = await api.request<{ sessions: Session[] }>(
          "/api/v1/sessions",
          {
            signal: AbortSignal.any([
              controller.signal,
              AbortSignal.timeout(8000),
            ]),
          },
        );
        if (
          controller.signal.aborted ||
          identityRef.current?.user_id !== actor ||
          generation !== refreshGeneration.current
        )
          return;
        const observed = new Map(
          result.sessions.map((session) => [session.id, session]),
        );
        const update = (session: Session): Session => {
          const latest = observed.get(session.id);
          if (
            !latest ||
            typeof latest.busy !== "boolean" ||
            revisions.get(session.id) !==
              activityRevisions.current.get(session.id)
          )
            return session;
          const count =
            Number.isInteger(latest.active_task_count) &&
            latest.active_task_count! >= 0
              ? latest.active_task_count
              : session.active_task_count;
          return session.busy === latest.busy &&
            session.active_task_count === count
            ? session
            : { ...session, busy: latest.busy, active_task_count: count };
        };
        // Update existing entries only: do not resurrect a deleted conversation,
        // replace a title or restore an older binding from this background read.
        setSessions((previous) => previous.map(update));
        setActive((previous) => (previous ? update(previous) : previous));
      } catch (e) {
        if (
          !controller.signal.aborted &&
          identityRef.current?.user_id === actor &&
          e instanceof ServiceError &&
          e.status === 401
        )
          fail(e);
      } finally {
        pending = false;
      }
    }
    const focus = () => {
      void refreshActivity();
    };
    window.addEventListener("focus", focus);
    const timer = hasKnownBusySession ? setInterval(focus, 10000) : undefined;
    if (hasKnownBusySession) focus();
    return () => {
      controller.abort();
      window.removeEventListener("focus", focus);
      if (timer) clearInterval(timer);
    };
  }, [identity?.user_id, hasKnownBusySession]);
  useEffect(() => {
    streamAbort.current?.abort();
    setChat({ ...EMPTY_CHAT });
    setNeedsReadmission(false);
    stateRef.current = { ...EMPTY_CHAT };
    setNotice("");
    setSending(false);
    if (!active) return;
    const controller = new AbortController();
    streamAbort.current = controller;
    const id = active.id;
    const actor = identityRef.current?.user_id;
    setDraft(drafts.current[id] ?? "");
    setChoice(active.selection ? toModelChoice(active.selection) : null);
    setUsage(null);
    setHistoryCursor(null);
    void loadCatalog(active.workspace_id, controller.signal).catch((e) => {
      if (!controller.signal.aborted) fail(e);
    });
    let progressAt = Date.now(),
      lastReconcile = 0,
      reconciling = false;
    let probedExpiry = false;
    let probe: Promise<boolean> | null = null;
    let reloadingHistory: Promise<void> | null = null;
    async function loadLatestHistory() {
      if (reloadingHistory) return reloadingHistory;
      reloadingHistory = (async () => {
        const page = await api.request<HistoryPage>(
          `/api/v1/sessions/${encodeURIComponent(id)}/history?limit=100`,
          { signal: controller.signal },
        );
        if (controller.signal.aborted) return;
        if (page.presentation_version !== 2)
          throw new Error("Version de l’historique incompatible.");
        const next = mergeHistory({ ...EMPTY_CHAT, sessionId: id }, page);
        stateRef.current = next;
        setChat(next);
        setHistoryCursor(page.next_cursor);
        if (page.retention_state === "partial")
          setNotice(
            "Certains échanges anciens ne sont plus disponibles dans cet historique.",
          );
      })();
      try {
        await reloadingHistory;
      } finally {
        reloadingHistory = null;
      }
    }
    async function recoverStream(error: unknown): Promise<boolean> {
      if (
        controller.signal.aborted ||
        error instanceof StalePresentationResponse
      )
        return false;
      if (!(error instanceof ServiceError)) return true;
      if (error.status === 410 && error.code === "event_cursor_expired") {
        try {
          await loadLatestHistory();
          return !controller.signal.aborted;
        } catch (historyError) {
          if (!controller.signal.aborted) fail(historyError);
          return false;
        }
      }
      if (error.status === 400 || error.status === 409) {
        fail(error);
        return false;
      }
      if (error.code === "identity_revoked") {
        fail(error);
        return false;
      }
      if (error.status === 403 || error.status === 404) {
        fail(error);
        delete drafts.current[id];
        delete documentSelections.current[id];
        messageAttempts.current.delete(id);
        setSessions((list) => list.filter((session) => session.id !== id));
        setActive(null);
        setChat({ ...EMPTY_CHAT });
        stateRef.current = { ...EMPTY_CHAT };
        controller.abort();
        return false;
      }
      if (error.status !== 401) return true;
      if (error.code === "identity_expired" && probe) return probe;
      if (error.code !== "identity_expired" || probedExpiry) {
        fail(error);
        return false;
      }
      probedExpiry = true;
      // A cookie renewal in another tab can win the race with an expiry frame.
      // Verify the actor with a read before reconnecting at the existing cursor.
      probe = (async () => {
        try {
          const me = await api.request<Identity>("/api/v1/me", {
            signal: AbortSignal.any([
              controller.signal,
              AbortSignal.timeout(8000),
            ]),
          });
          if (controller.signal.aborted) return false;
          if (me.user_id === actor) {
            const knownExpiry = identityRef.current?.expires_at ?? 0;
            if ((me.expires_at ?? 0) > knownExpiry) {
              identityRef.current = me;
              setIdentity(me);
            }
            return true;
          }
          fail(
            new ServiceError(
              401,
              "identity_changed",
              "Votre compte actif a changé.",
            ),
          );
          return false;
        } catch (e) {
          if (
            controller.signal.aborted ||
            e instanceof StalePresentationResponse
          )
            return false;
          if (e instanceof ServiceError && [401, 403].includes(e.status)) {
            fail(
              e.code === "identity_revoked" || e.code === "identity_changed"
                ? e
                : error,
            );
            return false;
          }
          probedExpiry = false;
          return true;
        }
      })();
      try {
        return await probe;
      } finally {
        probe = null;
      }
    }
    setQuietFor(0);
    const receive = (event: Parameters<typeof isProgressEvent>[0]) => {
      if (
        controller.signal.aborted ||
        event.session_id !== id ||
        event.sequence <= stateRef.current.sequence
      )
        return;
      probedExpiry = false;
      if (event.type === "session.title.updated") {
        const title = event.payload.title,
          revision = Number(event.payload.title_revision);
        if (typeof title === "string" && Number.isSafeInteger(revision)) {
          const update = (previous: Session): Session =>
            revision < (previous.title_revision ?? 0)
              ? previous
              : {
                  ...previous,
                  title,
                  title_revision: revision,
                  title_source:
                    event.payload.title_source === "manual" ? "manual" : "auto",
                  title_status:
                    event.payload.title_status === "placeholder"
                      ? "placeholder"
                      : "ready",
                };
          setActive((previous) =>
            previous?.id === id ? update(previous) : previous,
          );
          setSessions((list) =>
            list.map((session) =>
              session.id === id ? update(session) : session,
            ),
          );
        }
      }
      if (event.sequence <= stateRef.current.sequence) return;
      if (
        event.type.startsWith("knowledge.") ||
        event.type.startsWith("annotation.")
      )
        setKnowledgeRevision((v) => v + 1);
      if (event.type.startsWith("task.")) {
        const busy = [
          "queued",
          "running",
          "started",
          "waiting",
          "finalizing",
        ].includes(event.type.slice(5));
        activityRevisions.current.set(
          id,
          (activityRevisions.current.get(id) ?? 0) + 1,
        );
        const update = (session: Session): Session =>
          session.id === id
            ? {
                ...session,
                busy,
                active_task_count: busy
                  ? Math.max(1, session.active_task_count ?? 0)
                  : 0,
              }
            : session;
        setSessions((previous) => previous.map(update));
        setActive((previous) => (previous ? update(previous) : previous));
      }
      if (isProgressEvent(event)) {
        progressAt = Date.now();
        setQuietFor(0);
      }
      const next = applyEvent(stateRef.current, event);
      stateRef.current = next;
      setChat(next);
      setConnection("Connecté au service");
      retries = 0;
    };
    // Reconcile only with the persisted event log; never resubmit a question.
    const recoveryTimer = setInterval(async () => {
      if (controller.signal.aborted) return;
      if (!taskIsActive(stateRef.current)) {
        setQuietFor(0);
        return;
      }
      const now = Date.now();
      setQuietFor(now - progressAt);
      if (
        reconciling ||
        now - progressAt < 15000 ||
        now - lastReconcile < 15000
      )
        return;
      reconciling = true;
      lastReconcile = now;
      try {
        for (let batch = 0; batch < 8 && !controller.signal.aborted; batch++) {
          const after = stateRef.current.sequence;
          const result = await api.request<{ events: unknown[] }>(
            `/api/v1/sessions/${encodeURIComponent(id)}/events?after=${after}`,
            { signal: controller.signal },
          );
          if (controller.signal.aborted) return;
          for (const event of result.events)
            if (isProductEvent(event)) receive(event);
          if (
            stateRef.current.sequence === after ||
            !taskIsActive(stateRef.current)
          )
            break;
        }
      } catch (e) {
        if (await recoverStream(e))
          setConnection("Vérification de la connexion au service…");
      } finally {
        reconciling = false;
      }
    }, 5000);
    let retries = 0;
    void (async () => {
      try {
        await loadLatestHistory();
      } catch (e) {
        if (controller.signal.aborted) return;
        fail(e);
        return;
      }
      while (!controller.signal.aborted) {
        try {
          await api.events(
            id,
            stateRef.current.sequence,
            receive,
            controller.signal,
            () => setConnection("Connecté au service"),
          );
          if (!controller.signal.aborted)
            setConnection("Reconnexion au service…");
        } catch (e) {
          if (!(await recoverStream(e))) return;
          setConnection("Connexion interrompue ; reprise en cours…");
        }
        if (controller.signal.aborted) return;
        retries++;
        await new Promise<void>((resolve) => {
          const finish = () => {
            controller.signal.removeEventListener("abort", onAbort);
            resolve();
          };
          const t = setTimeout(
            finish,
            Math.min(1000 * 2 ** Math.min(retries, 4), 15000),
          );
          const onAbort = () => {
            clearTimeout(t);
            finish();
          };
          controller.signal.addEventListener("abort", onAbort, { once: true });
        });
      }
    })();
    return () => {
      clearInterval(recoveryTimer);
      controller.abort();
    };
  }, [active?.id, active?.binding_id]);
  async function login() {
    setError("");
    try {
      if (status?.deployment_mode === "private_local_demo") {
        if (status.authentication.mode !== "private_local_demo")
          throw new Error(
            "L’identité locale de démonstration est indisponible.",
          );
        await api.request("/auth/demo/login", { method: "POST", body: "{}" });
        await refresh();
      } else if (window.harnessDesktop) {
        await window.harnessDesktop.login();
        await refresh();
      } else {
        const path = status?.authentication.login_url;
        if (!path?.startsWith("/") || path.startsWith("//"))
          throw new Error("Le parcours de connexion n’est pas configuré.");
        window.location.assign(path);
      }
    } catch (e) {
      fail(e);
    }
  }
  async function logout() {
    try {
      await api.request("/auth/logout", { method: "POST" });
      refreshGeneration.current++;
      clearPresentation();
      identityRef.current = null;
      setIdentity(null);
      setConnection("Déconnecté");
    } catch (e) {
      fail(e);
    }
  }
  async function readmit() {
    if (!active) return;
    const view = viewRef.current;
    try {
      const revised = await api.request<Session>(
        `/api/v1/sessions/${encodeURIComponent(active.id)}/readmit`,
        {
          method: "POST",
          body: JSON.stringify(
            (active.connection_id ?? active.selection?.connection_id)
              ? {
                  connection_id:
                    active.connection_id ?? active.selection?.connection_id,
                }
              : { account_id: active.account_id },
          ),
        },
      );
      if (view !== viewRef.current) return;
      setNeedsReadmission(false);
      setError("");
      setActive((previous) =>
        previous?.id === revised.id
          ? reconcileSession(previous, revised)
          : previous,
      );
      setSessions((previous) =>
        previous.map((s) =>
          s.id === revised.id ? reconcileSession(s, revised) : s,
        ),
      );
    } catch (e) {
      fail(e);
    }
  }
  async function chooseOwnConnection(
    _workspace: string,
    _provider: string,
    accountId: string,
    selection?: ModelChoice,
    connectionId?: string,
  ) {
    const target = connectionTarget;
    if (!target || !selection) return;
    const actor = identityRef.current?.user_id;
    const revised = await api.request<Session>(
      `/api/v1/sessions/${encodeURIComponent(target.id)}/readmit`,
      {
        method: "POST",
        body: JSON.stringify(
          selectionRevision(accountId, selection, connectionId),
        ),
      },
    );
    if (actor !== identityRef.current?.user_id) return;
    setSessions((previous) =>
      previous.map((session) =>
        session.id === revised.id
          ? reconcileSession(session, revised)
          : session,
      ),
    );
    if (activeIdRef.current === revised.id) {
      setActive((previous) =>
        previous?.id === revised.id
          ? reconcileSession(previous, revised)
          : previous,
      );
      setChoice(toModelChoice(revised.selection ?? selection));
      setNeedsReadmission(false);
    }
    setConnectionTarget(null);
    setError("");
  }
  async function deleteConversation() {
    if (!deleteTarget || deleteBusy || deleteTargetBusy) return;
    const target = deleteTarget,
      actor = identityRef.current?.user_id;
    const operation = crypto.randomUUID();
    deleteOperation.current = operation;
    setDeleteBusy(true);
    setDeleteError("");
    try {
      const leaving = target.access && target.access.access !== "owner";
      const result = await api.request<{
        id?: string;
        session_id?: string;
        status: string;
      }>(
        leaving
          ? `/api/v1/sessions/${encodeURIComponent(target.id)}/participation?expected_revision=${target.access?.participant_revision ?? 0}`
          : `/api/v1/sessions/${encodeURIComponent(target.id)}`,
        { method: "DELETE" },
      );
      if (
        actor !== identityRef.current?.user_id ||
        deleteOperation.current !== operation
      )
        return;
      if (
        leaving
          ? result.session_id !== target.id || result.status !== "revoked"
          : result.id !== target.id || result.status !== "deleted"
      )
        throw new Error("Invalid deletion receipt");
      delete drafts.current[target.id];
      setSessions((list) => list.filter((session) => session.id !== target.id));
      if (activeIdRef.current === target.id) {
        streamAbort.current?.abort();
        stateRef.current = { ...EMPTY_CHAT };
        setChat({ ...EMPTY_CHAT });
        setDraft("");
        setUsage(null);
        setActive(null);
      }
      setDeleteTarget(null);
      setNotice(
        leaving
          ? "Vous avez quitté la conversation."
          : "Conversation supprimée de votre espace.",
      );
    } catch (e) {
      if (
        actor !== identityRef.current?.user_id ||
        deleteOperation.current !== operation ||
        e instanceof StalePresentationResponse
      )
        return;
      if (e instanceof ServiceError && e.status === 401) fail(e);
      else
        setDeleteError(
          e instanceof ServiceError && e.code === "session_busy"
            ? "Une analyse est en cours dans cette conversation. Attendez sa fin avant de la supprimer."
            : e instanceof ServiceError
              ? e.message
              : "La suppression n’a pas pu être confirmée. Réessayez ; aucun autre élément ne sera supprimé.",
        );
    } finally {
      if (deleteOperation.current === operation) {
        setDeleteBusy(false);
        deleteOperation.current = null;
      }
    }
  }
  async function createSession(
    workspace_id: string,
    provider: string,
    account_id: string,
    selection?: ModelChoice,
    connection_id?: string,
  ) {
    try {
      const session = await api.request<Session>("/api/v1/sessions", {
        method: "POST",
        body: JSON.stringify({
          workspace_id,
          provider,
          ...(connection_id ? { connection_id } : { account_id }),
          ...selection,
        }),
      });
      setSessionQuery("");
      setSessions((s) => [session, ...s]);
      setActive(session);
      navigate({
        page: "chat",
        sessionId: session.id,
        workspaceId: session.workspace_id,
      });
      setNewOpen(false);
      setError("");
    } catch (e) {
      if (e instanceof ServiceError && e.status === 401) fail(e);
      throw e;
    }
  }
  async function send(text = draft) {
    if (
      !active ||
      active.access?.can_execute === false ||
      active.access?.requires_own_binding ||
      changingChoice ||
      !text.trim() ||
      sendBusy.current.has(viewRef.current)
    )
      return;
    if (
      conversationDocuments.uploading ||
      conversationDocuments.preparing ||
      documentSelectionRestore.current[active.id]
    )
      return;
    const resolved = resolveDocumentMentions(
      text,
      conversationDocuments.documents,
      documentSelections.current[active.id] ?? [],
    );
    if (resolved.error) {
      setError(resolved.error);
      return;
    }
    const view = viewRef.current;
    sendBusy.current.add(view);
    setSending(true);
    setError("");
    const documentIds = resolved.documents.map((document) => document.id);
    let attempt = messageAttempts.current.get(view) ?? null;
    if (
      !attempt ||
      attempt.session !== active.id ||
      attempt.text !== text ||
      attempt.documentIds !== JSON.stringify(documentIds)
    ) {
      attempt = {
        session: active.id,
        text,
        documentIds: JSON.stringify(documentIds),
        key: crypto.randomUUID(),
      };
      messageAttempt.current = attempt;
      messageAttempts.current.set(view, attempt);
    }
    try {
      await api.request(
        `/api/v1/sessions/${encodeURIComponent(active.id)}/messages`,
        {
          method: "POST",
          body: JSON.stringify({
            text,
            idempotency_key: attempt.key,
            document_ids: documentIds,
          }),
        },
      );
      if (drafts.current[active.id] === text) {
        drafts.current[active.id] = "";
        if (view === viewRef.current && activeIdRef.current === active.id)
          setDraft("");
      }
      const remainingDocuments = (
        documentSelections.current[active.id] ?? []
      ).filter((document) => !documentIds.includes(document.id));
      documentSelections.current[active.id] = remainingDocuments;
      if (activeIdRef.current === active.id)
        setSelectedDocuments(remainingDocuments);
      messageAttempt.current = null;
      messageAttempts.current.delete(view);
    } catch (e) {
      if (view === viewRef.current) fail(e);
    } finally {
      sendBusy.current.delete(view);
      if (view === viewRef.current) setSending(false);
    }
  }
  async function decide(
    d: Decision,
    decision: "accept" | "decline" | "cancel",
  ) {
    const view = viewRef.current;
    try {
      await api.request(`/api/v1/decisions/${encodeURIComponent(d.id)}`, {
        method: "POST",
        body: JSON.stringify({ decision, fingerprint: d.fingerprint }),
      });
      if (view !== viewRef.current) return;
      setChat((s) => ({
        ...s,
        decisions: s.decisions.map((x) =>
          x.id === d.id ? { ...x, status: decision } : x,
        ),
      }));
    } catch (e) {
      if (view === viewRef.current) fail(e);
    }
  }
  async function cancelTask() {
    if (
      active?.access?.can_execute === false ||
      active?.access?.requires_own_binding
    )
      return;
    const taskId = [...chat.messages]
      .reverse()
      .find((m) => m.role === "user")?.taskId;
    if (!taskId) return;
    const view = viewRef.current;
    try {
      await api.request(`/api/v1/tasks/${encodeURIComponent(taskId)}/cancel`, {
        method: "POST",
      });
      if (view !== viewRef.current) return;
      setNotice(
        "L’arrêt a été demandé. Une modification déjà commencée peut encore aboutir.",
      );
    } catch (e) {
      if (view === viewRef.current) fail(e);
    }
  }
  const presentedChat = chat.sessionId === active?.id ? chat : EMPTY_CHAT;
  const outputs = useConversationOutputs(
    api,
    active?.id,
    identity?.user_id,
    `${presentedChat.artifactRevision ?? 0}:${presentedChat.taskStatus}:${presentedChat.currentTaskId ?? "history"}`,
  );
  const createdDocumentCount = useMemo(
    () => groupConversationOutputs(outputs.items).length,
    [outputs.items],
  );
  const taskActive =
    Boolean(active?.busy) ||
    ["queued", "running", "started", "waiting", "finalizing"].includes(
      presentedChat.taskStatus,
    );
  const deleteTargetBusy =
    deleteTarget?.access && deleteTarget.access.access !== "owner"
      ? false
      : deleteTarget?.id === active?.id
        ? taskActive
        : Boolean(
            sessions.find((session) => session.id === deleteTarget?.id)?.busy,
          );
  const workspaces = (identity?.workspaces ?? []).map((w) =>
    typeof w === "string" ? { id: w, label: w } : w,
  );
  const activeWorkspace = workspaces.find((w) => w.id === active?.workspace_id);
  const selectedWorkspace =
    workspaces.find((w) => w.id === workspaceChoice) ??
    activeWorkspace ??
    workspaces[0];
  const canAdmin = Boolean(
    identity?.can_admin || identity?.permissions?.includes("product.admin"),
  );
  const page = route.page === "admin" && !canAdmin ? "home" : route.page;
  const inboxWorkspace =
    page === "chat"
      ? (activeWorkspace ?? selectedWorkspace)
      : selectedWorkspace;
  const { inbox, error: inboxError } = useKnowledgeInbox({
    api,
    workspaceId: inboxWorkspace?.id,
    actorId: identity?.user_id,
    revision: knowledgeRevision,
  });
  const proposalCount = inboxError ? null : (inbox?.pending_count ?? null);
  function openMyProposals() {
    delete knowledgeFilters.current[
      `${identity?.user_id}:${inboxWorkspace?.id}:proposals`
    ];
    setProposalsLanding((value) => value + 1);
    navigate({ page: "proposals", workspaceId: inboxWorkspace?.id });
    if (compactViewport) setSidebarOpen(false);
  }
  useEffect(() => {
    if (
      !inbox ||
      !identity?.user_id ||
      !newKnowledgeNotifications(
        inbox,
        identity.user_id,
        presentedKnowledgeNotifications.current,
      ).length
    )
      return;
    setNotice(
      inbox.pending_count
        ? `${inbox.pending_count} proposition${inbox.pending_count === 1 ? "" : "s"} à accepter dans Mes propositions.`
        : "Vos propositions ont été mises à jour.",
    );
  }, [inbox, identity?.user_id]);
  useEffect(() => {
    if (route.page !== "chat" || !route.sessionId) return;
    const session = sessions.find((s) => s.id === route.sessionId);
    if (session)
      setActive((previous) =>
        previous?.id === session.id ? previous : session,
      );
  }, [route.page, route.sessionId, sessions]);
  useEffect(() => {
    setDocumentsOpen(false);
    setSelectedDocuments(
      active ? (documentSelections.current[active.id] ?? []) : [],
    );
  }, [active?.id, identity?.user_id]);
  async function openSessionId(id: string) {
    try {
      const result = await api.request<{ sessions: Session[] }>(
        "/api/v1/sessions",
      );
      setSessions(result.sessions);
      const session = result.sessions.find((s) => s.id === id);
      if (!session) throw new Error("La conversation liée est indisponible.");
      setActive(session);
      navigate({
        page: "chat",
        sessionId: id,
        workspaceId: session.workspace_id,
      });
    } catch (e) {
      fail(e);
    }
  }
  function openConversation(session: Session) {
    setActive(session);
    navigate({
      page: "chat",
      sessionId: session.id,
      workspaceId: session.workspace_id,
    });
    setError("");
    if (compactViewport) setSidebarOpen(false);
  }

  const sharedReadOnly =
    active?.access?.access === "reader" ||
    active?.access?.can_execute === false;
  function selectReferencedDocument(document: ConversationDocument) {
    const sessionId = activeIdRef.current;
    if (!sessionId || document.session_id !== sessionId) return;
    const before = documentSelections.current[sessionId] ?? [];
    const next = before.filter(
      (item) => item.id !== document.id && item.name !== document.name,
    );
    if (next.length >= 20) {
      setError("Un message peut référencer au maximum 20 documents.");
      return;
    }
    next.push(document);
    documentSelections.current[sessionId] = next;
    setSelectedDocuments(next);
  }
  const canReadConversationDocuments = Boolean(
    active &&
    identity &&
    workspaceAllows(workspaces, active.workspace_id, "document.read"),
  );
  const canUploadConversationDocuments = Boolean(
    active &&
    !sharedReadOnly &&
    workspaceAllows(workspaces, active.workspace_id, "document.upload"),
  );
  useEffect(() => {
    if (canReadConversationDocuments) return;
    setDocumentsOpen(false);
    if (active?.id) documentSelections.current[active.id] = [];
    if (active?.id) delete documentSelectionRestore.current[active.id];
    setSelectedDocuments([]);
  }, [active?.id, canReadConversationDocuments]);
  const conversationDocuments = useConversationDocuments({
    api,
    sessionId: page === "chat" ? active?.id : undefined,
    actorId: identity?.user_id,
    canRead: canReadConversationDocuments,
    canUpload: canUploadConversationDocuments,
    onAttach: selectReferencedDocument,
  });
  useEffect(() => {
    if (!active?.id || !conversationDocuments.loaded) return;
    const pending = documentSelectionRestore.current[active.id];
    if (!pending) return;
    const current = conversationDocuments.documents.filter((document) =>
      pending.includes(document.id),
    );
    delete documentSelectionRestore.current[active.id];
    documentSelections.current[active.id] = current;
    setSelectedDocuments(current);
  }, [
    active?.id,
    conversationDocuments.loaded,
    conversationDocuments.documents,
  ]);
  function referenceDocument(document: ConversationDocument) {
    if (!active) return;
    selectReferencedDocument(document);
    const token = documentMention(document.name);
    const before = drafts.current[active.id] ?? draft;
    const next = before.includes(token)
      ? before
      : before + (before && !/\s$/.test(before) ? " " : "") + token + " ";
    drafts.current[active.id] = next;
    setDraft(next);
    setDocumentsOpen(false);
  }
  const displayName =
    (identity as Identity & { display_name?: string })?.display_name ??
    identity?.name ??
    "Mon espace";
  const privateLocalDemo = status?.deployment_mode === "private_local_demo";
  useEffect(() => {
    const controller = new AbortController();
    setDemoIdentities([]);
    if (!privateLocalDemo || !identity) return;
    api
      .request<{
        items: { id: string; label: string; profile: string }[];
        current_id?: string;
      }>("/api/v1/demo/identities", { signal: controller.signal })
      .then((result) => {
        if (!controller.signal.aborted) {
          setDemoIdentities(result.items);
          setDemoPersona(result.current_id ?? "");
        }
      })
      .catch((e) => {
        if (
          !controller.signal.aborted &&
          !(e instanceof ServiceError && e.status === 404)
        )
          fail(e);
      });
    return () => controller.abort();
  }, [privateLocalDemo, identity?.user_id]);
  async function changeDemoIdentity(id: string) {
    if (demoSwitching || !id) return;
    setDemoSwitching(true);
    try {
      await api.request<Identity>("/api/v1/demo/identity", {
        method: "POST",
        body: JSON.stringify({ id }),
      });
      clearPresentation();
      identityRef.current = null;
      setIdentity(null);
      await refresh();
    } catch (e) {
      fail(e);
    } finally {
      setDemoSwitching(false);
    }
  }

  const sidebar = (
    <ConversationSidebar
      sessions={sessions}
      activeId={active?.id ?? null}
      query={sessionQuery}
      onQuery={setSessionQuery}
      onSelect={openConversation}
      onRename={openRename}
      canRenameSession={(session) =>
        conversationAllows(session, workspaces, "conversation.rename")
      }
      canDeleteSession={(session) =>
        conversationAllows(session, workspaces, "conversation.delete")
      }
      onDelete={(session) => {
        setDeleteError("");
        setDeleteTarget(session);
        if (compactViewport) setSidebarOpen(false);
      }}
      onNew={() => {
        openNewConversation();
        if (compactViewport) setSidebarOpen(false);
      }}
      onClose={() => {
        setSidebarOpen(false);
        requestAnimationFrame(() =>
          document
            .querySelector<HTMLButtonElement>(
              '[aria-label="Afficher les conversations"]',
            )
            ?.focus(),
        );
      }}
      onLogout={() => void logout()}
      onProposals={openMyProposals}
      proposalCount={proposalCount}
      authenticated={Boolean(identity)}
      canCreate={canCreateConversations}
      displayName={displayName}
      connection={
        privateLocalDemo && identity
          ? "Identité locale de démonstration"
          : connection
      }
      loading={loading}
      busyId={taskActive ? (active?.id ?? null) : null}
    />
  );
  return (
    <div
      className="workspace"
      onClickCapture={(event) => {
        const anchor = (event.target as Element).closest?.("a[href]");
        if (!anchor) return;
        const path = objectReferencePath(
          anchor.getAttribute("href") ?? "",
          window.location.origin,
        );
        if (path) {
          event.preventDefault();
          event.stopPropagation();
          setReferencePath(path);
        }
      }}
    >
      {sidebarOpen && !compactViewport && (
        <aside className="sidebar" aria-label="Conversations">
          {sidebar}
        </aside>
      )}
      {sidebarOpen && compactViewport && (
        <Dialog open onOpenChange={setSidebarOpen}>
          <DialogPopup
            className="navigation-drawer"
            aria-label="Conversations"
            showCloseButton={false}
            bottomStickOnMobile={false}
          >
            {sidebar}
          </DialogPopup>
        </Dialog>
      )}
      <main className="main">
        <header className="topbar">
          <div className="topbar-conversation">
            {identity && (
              <nav
                className="product-navigation"
                aria-label="Navigation principale"
              >
                <button
                  aria-current={page === "home" ? "page" : undefined}
                  onClick={() =>
                    navigate({
                      page: "home",
                      workspaceId: selectedWorkspace?.id,
                    })
                  }
                >
                  Accueil
                </button>
                <button
                  aria-current={page === "knowledge" ? "page" : undefined}
                  onClick={() =>
                    navigate({
                      page: "knowledge",
                      workspaceId: selectedWorkspace?.id,
                    })
                  }
                >
                  KM
                </button>
                {canAdmin && (
                  <button
                    aria-current={page === "admin" ? "page" : undefined}
                    onClick={() => navigate({ page: "admin" })}
                  >
                    Admin
                  </button>
                )}
              </nav>
            )}
            {identity && inboxWorkspace && (
              <ProposalBadge
                count={proposalCount}
                error={inboxError}
                onOpen={openMyProposals}
              />
            )}

            {!sidebarOpen && (
              <Button
                variant="ghost-muted"
                size="icon-sm"
                onClick={() => {
                  setSidebarOpen(true);
                  if (!compactViewport)
                    requestAnimationFrame(() =>
                      document
                        .querySelector<HTMLButtonElement>(
                          '[aria-label="Masquer les conversations"]',
                        )
                        ?.focus(),
                    );
                }}
                aria-label="Afficher les conversations"
                title="Afficher les conversations"
                aria-expanded={sidebarOpen}
              >
                <PanelLeftIcon className="size-4" />
              </Button>
            )}
            <h1
              title={
                page === "chat"
                  ? (active?.title ?? "Conversations")
                  : page === "proposals"
                    ? "Mes propositions"
                    : page === "knowledge"
                      ? "Connaissances"
                      : page === "admin"
                        ? "Administration"
                        : "Accueil"
              }
            >
              {page === "chat"
                ? (active?.title ?? "Conversations")
                : page === "proposals"
                  ? "Mes propositions"
                  : page === "knowledge"
                    ? "Connaissances"
                    : page === "admin"
                      ? "Administration"
                      : "Accueil"}
            </h1>
            {active &&
              page === "chat" &&
              (conversationAllows(active, workspaces, "conversation.rename") ||
                conversationAllows(active, workspaces, "conversation.delete") ||
                workspaceAllows(
                  workspaces,
                  active.workspace_id,
                  "conversation.share",
                )) && (
                <Menu>
                  <MenuTrigger
                    render={
                      <Button
                        variant="ghost-muted"
                        size="icon-sm"
                        aria-label="Actions de la conversation"
                        title="Actions de la conversation"
                      />
                    }
                  >
                    <MoreHorizontalIcon className="size-4" />
                  </MenuTrigger>
                  <MenuPopup align="start">
                    {conversationAllows(
                      active,
                      workspaces,
                      "conversation.rename",
                    ) && (
                      <MenuItem
                        disabled={Boolean(
                          active.access && active.access.access !== "owner",
                        )}
                        onClick={() => openRename(active)}
                      >
                        <PencilIcon className="size-4" />
                        Renommer<span className="menu-shortcut">F2</span>
                      </MenuItem>
                    )}
                    {activeWorkspace?.managed &&
                      workspaceAllows(
                        workspaces,
                        active.workspace_id,
                        "conversation.share",
                      ) &&
                      activeWorkspace.role !== "viewer" &&
                      active.access?.can_execute !== false &&
                      (!active.access || active.access.access === "owner") && (
                        <MenuItem onClick={() => setShareTarget(active)}>
                          <Share2Icon className="size-4" />
                          Partager
                        </MenuItem>
                      )}
                    {conversationAllows(
                      active,
                      workspaces,
                      "conversation.delete",
                    ) && (
                      <MenuItem
                        disabled={
                          taskActive &&
                          (!active.access || active.access.access === "owner")
                        }
                        onClick={() => {
                          setDeleteError("");
                          setDeleteTarget(active);
                        }}
                        className="text-destructive"
                      >
                        <Trash2Icon className="size-4" />
                        {active.access && active.access.access !== "owner"
                          ? "Quitter la conversation"
                          : "Supprimer"}
                      </MenuItem>
                    )}
                  </MenuPopup>
                </Menu>
              )}
          </div>
          <div className="service-state">
            {page === "chat" &&
              activeWorkspace?.managed &&
              activeWorkspace.role !== "viewer" &&
              workspaceAllows(
                workspaces,
                activeWorkspace.id,
                "identity.manage",
              ) && (
                <Button
                  variant="ghost-muted"
                  size="icon-sm"
                  onClick={() => setMembersWorkspace(activeWorkspace.id)}
                  title="Membres de l’espace"
                  aria-label="Membres de l’espace"
                >
                  <UsersIcon className="size-4" />
                </Button>
              )}
            {!!demoIdentities.length && (
              <select
                className="demo-identity-select"
                aria-label="Identité de démonstration"
                disabled={demoSwitching}
                value={demoPersona}
                onChange={(e) => void changeDemoIdentity(e.target.value)}
              >
                <option value="" disabled>
                  Compte actuel
                </option>
                {demoIdentities.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.label} · {item.profile}
                  </option>
                ))}
              </select>
            )}
            {privateLocalDemo && (
              <span
                className="mode-label"
                aria-label="Mode de déploiement"
                title="Démo privée locale : identité limitée à ce poste"
              >
                Démo privée locale
              </span>
            )}
            <span
              role="img"
              className={identity ? "state-dot online" : "state-dot"}
              title={identity ? connection : "Non connecté"}
              aria-label={identity ? connection : "Non connecté"}
            />
            {identity && (
              <Button
                variant="ghost-muted"
                size="icon-sm"
                onClick={() => setPaletteOpen(true)}
                aria-label="Commandes · Ctrl+K"
                title="Commandes · Ctrl+K"
              >
                <CommandIcon className="size-4" />
              </Button>
            )}
            <Button
              variant="ghost-muted"
              size="icon-sm"
              disabled={loading}
              aria-label="Actualiser les disponibilités"
              title="Actualiser les disponibilités"
              onClick={() => void refresh()}
            >
              <RefreshCwIcon
                className={`size-4${loading ? " animate-spin" : ""}`}
              />
            </Button>
          </div>
        </header>
        <div className="workspace-notices">
          {page === "chat" && sharedReadOnly && (
            <div className="alert info" role="status">
              Conversation partagée en lecture.
            </div>
          )}
          {page === "chat" &&
            !sharedReadOnly &&
            active?.access?.requires_own_binding && (
              <div className="alert info" role="status">
                <span>
                  Choisissez votre connexion pour poursuivre cette conversation.
                </span>
                <Button
                  size="sm"
                  disabled={
                    !workspaceAllows(
                      workspaces,
                      active.workspace_id,
                      "connection.use",
                    )
                  }
                  onClick={() => setConnectionTarget(active)}
                >
                  Choisir ma connexion
                </Button>
              </div>
            )}
          {error && (
            <div className="alert error" role="alert">
              <span>{error}</span>
              <button aria-label="Fermer l’erreur" onClick={() => setError("")}>
                ×
              </button>
            </div>
          )}
          {page === "chat" &&
            active?.context_continuity?.requires_new_conversation && (
              <div className="alert info" role="status">
                <span>
                  Cette conversation ne peut plus être poursuivie après le
                  changement d’accès.
                </span>
                {canCreateConversations && (
                  <Button size="sm" onClick={openNewConversation}>
                    Ouvrir une nouvelle conversation
                  </Button>
                )}
              </div>
            )}
          {page === "chat" && needsReadmission && active && (
            <div className="alert info" role="status">
              <span>Les accès ont changé.</span>
              <Button size="sm" onClick={() => void readmit()}>
                Actualiser les accès
              </Button>
            </div>
          )}
          {notice && (
            <div className="alert info" role="status">
              <span>{notice}</span>
              <button
                aria-label="Fermer l’information"
                onClick={() => setNotice("")}
              >
                <XIcon className="size-4" />
              </button>
            </div>
          )}
        </div>
        {loading && !identity ? (
          <section className="welcome" role="status">
            <p className="quiet">Connexion…</p>
          </section>
        ) : !identity ? (
          <section className="welcome login-panel">
            <BrandMark className="brand-welcome-logo" size={56} />
            <h2>
              Data Explorer <span className="brand-company">mc2i</span>
            </h2>
            <Button
              size="lg"
              onClick={() => void login()}
              disabled={loading || !status?.authentication.configured}
            >
              {privateLocalDemo
                ? "Ouvrir la démo locale"
                : "Se connecter à mon espace"}
            </Button>
            {!loading && !status?.authentication.configured && (
              <p className="quiet">
                {privateLocalDemo
                  ? "L’identité locale de démonstration est indisponible."
                  : "La connexion entreprise doit être configurée par votre administrateur."}
              </p>
            )}
            <button className="text-button" onClick={() => void refresh()}>
              Vérifier la connexion
            </button>
          </section>
        ) : page === "home" ? (
          <>
            <div className="workspace-selector">
              <label>
                Espace
                <select
                  aria-label="Espace courant"
                  value={selectedWorkspace?.id ?? ""}
                  onChange={(e) => {
                    setWorkspaceChoice(e.target.value);
                    navigate({ page: "home", workspaceId: e.target.value });
                  }}
                >
                  {workspaces.map((w) => (
                    <option key={w.id} value={w.id}>
                      {w.label ?? w.id}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <HubPage
              name={displayName}
              sessions={sessions.filter(
                (s) => s.workspace_id === selectedWorkspace?.id,
              )}
              canCreate={Boolean(
                selectedWorkspace && workspaceCanCreate(selectedWorkspace),
              )}
              canAdmin={canAdmin}
              onConversation={openConversation}
              onNew={openNewConversation}
              onKnowledge={() =>
                navigate({
                  page: "knowledge",
                  workspaceId: selectedWorkspace?.id,
                })
              }
              onAdmin={() => navigate({ page: "admin" })}
            />
          </>
        ) : page === "knowledge" || page === "proposals" ? (
          <>
            <div className="workspace-selector">
              <label>
                Espace
                <select
                  aria-label="Espace courant"
                  value={selectedWorkspace?.id ?? ""}
                  onChange={(e) => {
                    setWorkspaceChoice(e.target.value);
                    navigate({
                      page,
                      workspaceId: e.target.value,
                    });
                  }}
                >
                  {workspaces.map((w) => (
                    <option key={w.id} value={w.id}>
                      {w.label ?? w.id}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {selectedWorkspace ? (
              <KnowledgePanel
                key={`${identity.user_id}:${selectedWorkspace.id}:${page}:${page === "proposals" ? proposalsLanding : ""}`}
                api={api}
                workspaceId={selectedWorkspace.id}
                personalInbox={page === "proposals"}
                initialView={page === "proposals" ? "proposals" : "certified"}
                savedFilters={
                  knowledgeFilters.current[
                    `${identity.user_id}:${selectedWorkspace.id}:${page}`
                  ]
                }
                onFiltersChange={(filters) => {
                  knowledgeFilters.current[
                    `${identity.user_id}:${selectedWorkspace.id}:${page}`
                  ] = filters;
                }}
                canReview={Boolean(
                  (selectedWorkspace.permissions ?? identity.permissions)?.some(
                    (p) =>
                      ["knowledge.review", "knowledge.certify"].includes(p),
                  ),
                )}
                onOpenSession={(id) => void openSessionId(id)}
                onChanged={() => setKnowledgeRevision((v) => v + 1)}
              />
            ) : (
              <p className="page-empty">Aucun espace autorisé.</p>
            )}
          </>
        ) : page === "admin" ? (
          <AdminPage api={api} onIdentityChanged={() => void refresh()} />
        ) : !active ? (
          <section className="welcome">
            <BrandMark className="brand-welcome-logo" size={56} />
            <h2>
              Data Explorer <span className="brand-company">mc2i</span>
            </h2>
            {canCreateConversations && (
              <Button size="lg" onClick={openNewConversation}>
                Nouvelle conversation
              </Button>
            )}
            <div className="providers">
              {status?.providers.map((p) => (
                <span key={p.id}>
                  {providerLabel(p.id)}{" "}
                  <Badge
                    variant={
                      canUse(p.status, status.deployment_mode)
                        ? "success"
                        : "outline"
                    }
                  >
                    {labels[p.status] ?? "Indisponible"}
                  </Badge>
                </span>
              ))}
            </div>
          </section>
        ) : (
          <>
            <nav
              className="conversation-view-tabs"
              aria-label="Vue de la conversation"
            >
              <button
                type="button"
                aria-current={!documentsOpen ? "page" : undefined}
                onClick={() => setDocumentsOpen(false)}
              >
                Conversation
              </button>
              {canReadConversationDocuments && (
                <button
                  type="button"
                  aria-current={documentsOpen ? "page" : undefined}
                  onClick={() => setDocumentsOpen(true)}
                >
                  Documents
                  {conversationDocuments.documents.length +
                    createdDocumentCount >
                  0
                    ? ` (${conversationDocuments.documents.length + createdDocumentCount})`
                    : ""}
                </button>
              )}
            </nav>
            <div className="conversation-chat-panel" hidden={documentsOpen}>
              <ChatView
                state={presentedChat}
                outputs={outputs.items}
                inputs={conversationDocuments.documents}
                onLoadContent={(item) => {
                  void loadContent(item);
                }}
                openLink={window.harnessDesktop ? openExternal : undefined}
                composer={{
                  draftKey: active.id,
                  readOnly: sharedReadOnly,
                  value: draft,
                  onChange: (value) => {
                    drafts.current[active.id] = value;
                    setDraft(value);
                  },
                  onSend: () => {
                    void send();
                  },
                  onCancel: () => {
                    void cancelTask();
                  },
                  disabled:
                    sharedReadOnly ||
                    Boolean(active.access?.requires_own_binding) ||
                    sending ||
                    changingChoice ||
                    needsReadmission ||
                    Boolean(
                      active.context_continuity?.requires_new_conversation,
                    ) ||
                    conversationDocuments.uploading ||
                    conversationDocuments.preparing ||
                    Boolean(documentSelectionRestore.current[active.id]),
                  running:
                    taskActive &&
                    !sharedReadOnly &&
                    !active.access?.requires_own_binding,
                  catalog:
                    catalog && active.selection?.provider_instance_id
                      ? {
                          ...catalog,
                          instances: catalog.instances.filter(
                            (instance) =>
                              instance.id ===
                              active.selection?.provider_instance_id,
                          ),
                        }
                      : catalog,
                  context: presentedChat.contextUsage,
                  choice,
                  onChoice: (value) => {
                    void changeChoice(value);
                  },
                  onNewConnection:
                    canCreateConversations &&
                    !sharedReadOnly &&
                    catalog?.instances.some(
                      (instance) =>
                        instance.id !==
                          active.selection?.provider_instance_id &&
                        instance.models.some(
                          (model) =>
                            modelUnavailableReason(instance, model) === null,
                        ),
                    )
                      ? openNewConversation
                      : undefined,
                  onUsage: (kind) => {
                    void showUsage(kind);
                  },
                  attachments:
                    sharedReadOnly || !canReadConversationDocuments
                      ? []
                      : selectedDocuments,
                  onOpenDocuments: canReadConversationDocuments
                    ? () => setDocumentsOpen(true)
                    : undefined,
                  documents: canReadConversationDocuments
                    ? conversationDocuments.documents
                    : [],
                  onDocumentReference: selectReferencedDocument,
                  onDropDocuments: canUploadConversationDocuments
                    ? conversationDocuments.uploadFiles
                    : undefined,
                  documentStatus: conversationDocuments.uploading
                    ? "Transfert des documents…"
                    : conversationDocuments.preparing
                      ? "Lecture des documents…"
                      : undefined,
                  documentError:
                    conversationDocuments.error ||
                    conversationDocuments.preparationError ||
                    conversationDocuments.uploads.find(
                      (item) =>
                        item.status === "failed" || item.status === "duplicate",
                    )?.error,
                  onDismissDocumentError: conversationDocuments.dismissErrors,
                  onRemoveAttachment: (id) => {
                    const next = (
                      documentSelections.current[active.id] ?? []
                    ).filter((document) => document.id !== id);
                    documentSelections.current[active.id] = next;
                    setSelectedDocuments(next);
                    const removed = conversationDocuments.documents.find(
                      (document) => document.id === id,
                    );
                    if (removed) {
                      const value = (
                        drafts.current[active.id] ?? draft
                      ).replaceAll(documentMention(removed.name), "");
                      drafts.current[active.id] = value;
                      setDraft(value);
                    }
                  },
                }}
                header={
                  <div className="mx-auto max-w-(--chat-content-max-width) px-4 py-1">
                    {historyCursor && (
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={historyBusy}
                        onClick={() => void olderHistory()}
                      >
                        Charger les échanges précédents
                      </Button>
                    )}
                  </div>
                }
                footer={
                  <>
                    {presentedChat.decisions
                      .filter(
                        (decision) =>
                          decision.status === "pending" &&
                          decision.expires_at * 1000 > clock,
                      )
                      .map((d) => (
                        <Consent
                          key={d.id}
                          decision={d}
                          canDecide={
                            !sharedReadOnly &&
                            !active.access?.requires_own_binding &&
                            (d.actor_user_id
                              ? d.actor_user_id === identity?.user_id
                              : !active.access ||
                                active.access.access === "owner")
                          }
                          now={clock}
                          onDecide={decide}
                        />
                      ))}
                    <TaskFailures state={presentedChat} />
                    {taskActive && presentedChat.activity && (
                      <p
                        className="text-sm text-muted-foreground"
                        role="status"
                      >
                        {connection === "Connecté au service"
                          ? responseStatus(presentedChat, quietFor)
                          : connection}
                      </p>
                    )}
                  </>
                }
              />
            </div>
          </>
        )}
        {referencePath && (
          <ObjectInspector
            key={`${identity?.user_id}:${referencePath}`}
            api={api}
            path={referencePath}
            onClose={() => setReferencePath(null)}
          />
        )}
        {page === "chat" &&
          documentsOpen &&
          active &&
          canReadConversationDocuments && (
            <DocumentsPanel
              key={active.id}
              api={api}
              sessionId={active.id}
              readOnly={sharedReadOnly}
              canUpload={
                !sharedReadOnly &&
                workspaceAllows(
                  workspaces,
                  active.workspace_id,
                  "document.upload",
                )
              }
              canExtract={
                !sharedReadOnly &&
                workspaceAllows(
                  workspaces,
                  active.workspace_id,
                  "document.extract",
                )
              }
              outputs={outputs.items}
              outputsError={outputs.error}
              outputsLoading={outputs.loading}
              reloadOutputs={outputs.reload}
              selected={selectedDocuments}
              onSelect={(items) => {
                documentSelections.current[active.id] = items;
                setSelectedDocuments(items);
              }}
              controller={conversationDocuments}
              onReference={referenceDocument}
            />
          )}
        <CommandPalette
          open={paletteOpen}
          onOpenChange={setPaletteOpen}
          hasConversation={page === "chat" && Boolean(active)}
          canAdmin={canAdmin}
          canCreate={canCreateConversations}
          onCommand={(command) => {
            if (command === "new") openNewConversation();
            else if (
              command === "home" ||
              command === "knowledge" ||
              command === "admin"
            )
              navigate({ page: command, workspaceId: selectedWorkspace?.id });
            else if (command === "documents") setDocumentsOpen(true);
            else void showUsage(command);
          }}
        />
        {shareTarget && identity && (
          <ConversationSharing
            session={shareTarget}
            userId={identity.user_id}
            api={api}
            onClose={() => setShareTarget(null)}
          />
        )}
        {membersWorkspace && (
          <WorkspaceMembers
            workspaceId={membersWorkspace}
            readOnly
            onManage={
              canAdmin
                ? () => {
                    setMembersWorkspace(null);
                    navigate({ page: "admin", workspaceId: membersWorkspace });
                  }
                : undefined
            }
            api={api}
            onClose={() => setMembersWorkspace(null)}
          />
        )}
        {deleteTarget && (
          <BusinessDialog
            title={
              deleteTarget.access && deleteTarget.access.access !== "owner"
                ? "Quitter la conversation"
                : "Supprimer la conversation"
            }
            onClose={() => {
              if (!deleteBusy) setDeleteTarget(null);
            }}
          >
            <h2>
              {deleteTarget.access && deleteTarget.access.access !== "owner"
                ? "Quitter cette conversation ?"
                : "Supprimer cette conversation ?"}
            </h2>
            <p className="dialog-conversation-title">{deleteTarget.title}</p>
            <p>
              {deleteTarget.access && deleteTarget.access.access !== "owner"
                ? "Les autres participants conservent leur accès."
                : "Les connaissances enregistrées sont conservées."}
            </p>
            {deleteError && (
              <p className="dialog-error" role="alert">
                {deleteError}
              </p>
            )}
            {deleteTargetBusy && (
              <p className="quiet">
                Attendez la fin de l’analyse pour supprimer cette conversation.
              </p>
            )}
            <div className="modal-actions">
              <Button
                autoFocus
                variant="outline"
                disabled={deleteBusy}
                onClick={() => setDeleteTarget(null)}
              >
                Annuler
              </Button>
              <Button
                variant="destructive"
                disabled={deleteBusy || deleteTargetBusy}
                onClick={() => void deleteConversation()}
              >
                {deleteBusy
                  ? "En cours…"
                  : deleteTarget.access &&
                      deleteTarget.access.access !== "owner"
                    ? "Quitter la conversation"
                    : "Supprimer la conversation"}
              </Button>
            </div>
          </BusinessDialog>
        )}
        {renaming && (
          <BusinessDialog
            title="Renommer la conversation"
            onClose={() => {
              if (renameSaving) return;
              renameCancelled.current = true;
              setRenaming(false);
            }}
          >
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void rename();
              }}
            >
              <h2>Renommer la conversation</h2>
              <label>
                Titre
                <input
                  autoFocus
                  value={renameValue}
                  className="w-full rounded border border-input bg-background px-3 py-2 text-foreground"
                  maxLength={160}
                  onChange={(e) => setRenameValue(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") {
                      if (renameSaving) {
                        e.preventDefault();
                        e.stopPropagation();
                        return;
                      }
                      renameCancelled.current = true;
                      e.preventDefault();
                      e.stopPropagation();
                      setRenaming(false);
                    }
                  }}
                />
              </label>
              {renameError && (
                <p className="dialog-error" role="alert">
                  {renameError}
                </p>
              )}
              <div className="card-actions">
                <Button
                  type="button"
                  variant="ghost"
                  disabled={renameSaving}
                  data-rename-cancel
                  onClick={() => {
                    renameCancelled.current = true;
                    setRenaming(false);
                  }}
                >
                  Annuler
                </Button>
                <Button
                  type="submit"
                  data-rename-save
                  disabled={!renameValue.trim() || renameSaving}
                >
                  {renameSaving ? "Enregistrement…" : "Enregistrer le titre"}
                </Button>
              </div>
            </form>
          </BusinessDialog>
        )}
        {usage && (
          <BusinessDialog
            title={usage.kind === "usage" ? "Utilisation" : "Coût"}
            onClose={() => setUsage(null)}
          >
            <button
              aria-label="Fermer"
              onClick={() => setUsage(null)}
              className="modal-close"
            >
              ×
            </button>
            <h2>
              {usage.kind === "usage"
                ? "Utilisation de la conversation"
                : "Coût de la conversation"}
            </h2>
            <UsagePresentation report={usage.report} />
          </BusinessDialog>
        )}
        {newOpen && canCreateConversations && (
          <NewConversation
            workspaces={workspaces.filter(workspaceCanCreate)}
            accounts={identity?.accounts ?? []}
            providers={status?.providers ?? []}
            deploymentMode={status?.deployment_mode}
            onClose={() => setNewOpen(false)}
            onCreate={createSession}
            onRefresh={refresh}
          />
        )}
        {connectionTarget && (
          <NewConversation
            key={connectionTarget.id}
            purpose="continue"
            workspaces={workspaces.filter(
              (workspace) => workspace.id === connectionTarget.workspace_id,
            )}
            accounts={identity?.accounts ?? []}
            providers={status?.providers ?? []}
            deploymentMode={status?.deployment_mode}
            onClose={() => setConnectionTarget(null)}
            onCreate={chooseOwnConnection}
            onRefresh={refresh}
          />
        )}
      </main>
    </div>
  );
}
createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <TooltipProvider>
      <App />
    </TooltipProvider>
  </React.StrictMode>,
);
