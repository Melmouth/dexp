import { sourceReferenceUrl } from "../../../../../packages/harness-mode/object-references";
import {
  memo,
  useMemo,
  useState,
  useRef,
  useEffect,
  type ReactNode,
} from "react";
import { LegendList, type LegendListRef } from "@legendapp/list/react";
import {
  CheckIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  LoaderCircleIcon,
  TriangleAlertIcon,
  CopyIcon,
} from "lucide-react";
import type {
  ChatState,
  Message,
  ToolActivity,
} from "../../../../../packages/harness-mode/contracts";
import { presentText } from "../../../../../packages/harness-mode/presentation";
import {
  timelineRows,
  type TimelineRow,
} from "../../../../../packages/harness-mode/timeline";
import ChatMarkdown from "../ChatMarkdown";
import {
  WorkLogBlock,
  WorkLogButton,
  WorkLogList,
  WorkLogDetails,
} from "./WorkLog";
import { Button } from "../ui/button";
import {
  ConversationArtifacts,
  MessageAttachments,
} from "../harness/ConversationArtifacts";
import {
  outputsByMessage,
  type ConversationOutput,
  type MessageDocument,
} from "../../../../../packages/harness-mode/documents";
import { writeTextToClipboard } from "../../hooks/useCopyToClipboard";
import { conversationDocumentLink } from "../../../../../packages/harness-mode/document-links";
const Activity = memo(function Activity({
  activity: a,
  open,
  toggle,
  identifiers,
  onLoad,
}: {
  activity: ToolActivity;
  open: boolean;
  toggle: () => void;
  identifiers: string[];
  onLoad?: (item: Message | ToolActivity) => void;
}) {
  const busy = a.status === "running",
    failed = ["failed", "interrupted", "incomplete"].includes(a.status);
  return (
    <WorkLogBlock layout="group-content">
      <WorkLogButton
        onClick={toggle}
        aria-expanded={open}
        icon={
          busy ? (
            <LoaderCircleIcon className="size-3 animate-spin" />
          ) : failed ? (
            <TriangleAlertIcon className="size-3 text-warning" />
          ) : (
            <CheckIcon className="size-3" />
          )
        }
        label={
          <span>
            {a.label || a.name}
            <span className="ml-2 text-xs text-muted-foreground">
              {
                {
                  running: "En cours",
                  completed: "Terminé",
                  failed: "Échec",
                  interrupted: "Interrompu",
                  incomplete: "Résultat incomplet",
                }[a.status]
              }
            </span>
          </span>
        }
        trailing={
          open ? (
            <ChevronDownIcon className="size-3" />
          ) : (
            <ChevronRightIcon className="size-3" />
          )
        }
      />
      {open && (
        <WorkLogDetails followLive={busy}>
          <p className="font-mono text-xs">{a.name}</p>
          {a.late_result && (
            <p className="text-xs text-warning">
              Résultat reçu après la clôture du travail ; la consultation reste
              à vérifier.
            </p>
          )}
          {a.content_state === "too_large" && (
            <Button size="sm" variant="outline" onClick={() => onLoad?.(a)}>
              Charger le détail complet
            </Button>
          )}
          {a.content_state === "unavailable" && (
            <p role="status">
              {a.history_notice ??
                "Le détail de cette consultation n’est plus disponible."}
            </p>
          )}
          <pre
            className="whitespace-pre-wrap break-words text-xs"
            data-activity-details
          >
            {presentText(
              typeof a.details === "string"
                ? a.details
                : JSON.stringify(
                    a.details ?? { message: "Aucun détail disponible." },
                    null,
                    2,
                  ),
              identifiers,
            )}
          </pre>
        </WorkLogDetails>
      )}
    </WorkLogBlock>
  );
});
export const MessagesTimeline = memo(function MessagesTimeline({
  state,
  footer,
  header,
  identityKey,
  outputs,
  inputs = [],
  openLink,
  onLoadContent,
}: {
  state: ChatState;
  footer?: ReactNode;
  header?: ReactNode;
  identityKey: string;
  outputs: ConversationOutput[];
  inputs?: MessageDocument[];
  openLink?: (url: string) => void;
  onLoadContent?: (item: Message | ToolActivity) => void;
}) {
  const list = useRef<LegendListRef | null>(null);
  const [away, setAway] = useState(false);
  const lastUser = state.messages
    .filter((message) => message.role === "user")
    .at(-1)?.id;
  const opened = useRef<{
    identity: string;
    lastUser: string | undefined;
  } | null>(null);
  useEffect(() => {
    if (!state.historyReady) {
      opened.current = null;
      return;
    }
    // Initial positioning belongs to LegendList's measured bootstrap. An
    // imperative scroll before that bootstrap finishes would cancel it.
    if (!opened.current || opened.current.identity !== identityKey) {
      opened.current = { identity: identityKey, lastUser };
      return;
    }
    if (lastUser && opened.current.lastUser !== lastUser)
      list.current?.scrollToEnd({ animated: false });
    opened.current.lastUser = lastUser;
  }, [lastUser, identityKey, state.historyReady]);
  const rows = useMemo(
    () => timelineRows(state),
    [state.messages, state.activities, state.candidates],
  );
  const attachedOutputs = useMemo(
    () => outputsByMessage(state.messages, outputs),
    [state.messages, outputs],
  );
  const allOutputs = useMemo(
    () => new Map(outputs.map((item) => [item.id, item])),
    [outputs],
  );
  const inputDocumentsKey = JSON.stringify([
    ...inputs,
    ...state.messages.flatMap((message) => message.documents ?? []),
  ]);
  const resolveDocumentLink = useMemo(() => {
    const documents = JSON.parse(inputDocumentsKey) as MessageDocument[];
    const inputs = [
      ...new Map(documents.map((item) => [item.id, item])).values(),
    ];
    const origin =
      typeof window === "undefined"
        ? "https://local.invalid"
        : window.location.origin;
    return (href: string, taskId?: string) =>
      conversationDocumentLink(href, origin, outputs, inputs, taskId);
  }, [inputDocumentsKey, outputs]);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [copyError, setCopyError] = useState("");
  const copyIdentity = useRef(identityKey);
  copyIdentity.current = identityKey;
  const [copiedMessage, setCopiedMessage] = useState<string | null>(null);
  useEffect(() => {
    setCopyError("");
    setCopiedMessage(null);
    setExpanded(new Set());
  }, [identityKey]);
  useEffect(() => {
    if (!copiedMessage) return;
    const timer = setTimeout(() => setCopiedMessage(null), 1500);
    return () => clearTimeout(timer);
  }, [copiedMessage]);
  const toggle = (id: string) =>
    setExpanded((before) => {
      const next = new Set(before);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });
  return (
    <div className="relative h-full min-h-0" data-testid="t3-timeline">
      {state.historyReady ? (
        <LegendList<TimelineRow>
          ref={list}
          onScroll={(event) => {
            const e = event.nativeEvent;
            setAway(
              e.contentSize.height -
                e.layoutMeasurement.height -
                e.contentOffset.y >
                150,
            );
          }}
          key={identityKey}
          data={rows}
          extraData={{
            expanded,
            identifiers: state.internalIdentifiers,
            models: state.modelSelections,
            attachedOutputs,
            allOutputs,
            resolveDocumentLink,
          }}
          keyExtractor={(row) => row.id}
          estimatedItemSize={90}
          initialScrollAtEnd
          maintainScrollAtEnd
          maintainVisibleContentPosition
          maintainScrollAtEndThreshold={0.2}
          className="messages-timeline-scroll scrollbar-gutter-both h-full min-h-0 overflow-x-hidden overscroll-y-contain [overflow-anchor:none]"
          ListHeaderComponent={<>{header}</>}
          ListFooterComponent={
            <div className="mx-auto max-w-(--chat-content-max-width) px-4 pb-6">
              {footer}
              {copyError && <p role="status">{copyError}</p>}
            </div>
          }
          renderItem={({ item }) => (
            <div
              className="mx-auto w-full max-w-(--chat-content-max-width) px-4 py-2"
              data-activity-group={item.kind === "work" ? item.id : undefined}
            >
              {item.kind === "incident" ? (
                <div
                  className="rounded-md border border-warning/30 bg-warning/5 px-3 py-2 text-sm"
                  role="status"
                >
                  <span className="font-medium">Appel non exécuté.</span>{" "}
                  {item.activity.error_code === "context_result_budget_exceeded"
                    ? "La préparation du contexte a empêché cet appel."
                    : "Le service a refusé cet appel avant son exécution."}
                </div>
              ) : item.kind === "work" ? (
                <WorkLogBlock>
                  <WorkLogButton
                    aria-expanded={expanded.has(item.id)}
                    onClick={() => toggle(item.id)}
                    icon={
                      expanded.has(item.id) ? (
                        <ChevronDownIcon className="size-3" />
                      ) : (
                        <ChevronRightIcon className="size-3" />
                      )
                    }
                    label={
                      <span>
                        {item.activities.length}{" "}
                        {item.activities.length === 1
                          ? "consultation"
                          : "consultations"}
                      </span>
                    }
                    trailing={
                      <span className="text-xs text-muted-foreground">
                        {item.activities.filter((a) => a.status === "running")
                          .length
                          ? `${item.activities.filter((a) => a.status === "running").length} en cours · `
                          : ""}
                        {item.activities.some((a) =>
                          ["failed", "interrupted", "incomplete"].includes(
                            a.status,
                          ),
                        ) ? (
                          <span className="text-destructive">
                            {
                              item.activities.filter((a) =>
                                [
                                  "failed",
                                  "interrupted",
                                  "incomplete",
                                ].includes(a.status),
                              ).length
                            }{" "}
                            à vérifier
                          </span>
                        ) : item.activities.some(
                            (a) => a.status === "running",
                          ) ? (
                          ""
                        ) : (
                          "Terminées"
                        )}
                      </span>
                    }
                  />
                  {expanded.has(item.id) && (
                    <WorkLogList>
                      {item.activities.map((a) => (
                        <Activity
                          key={a.id}
                          activity={a}
                          open={expanded.has(a.id)}
                          toggle={() => toggle(a.id)}
                          identifiers={state.internalIdentifiers}
                          onLoad={onLoadContent}
                        />
                      ))}
                    </WorkLogList>
                  )}
                </WorkLogBlock>
              ) : (
                <article
                  aria-busy={
                    item.message.provisionalState === "streaming" || undefined
                  }
                  data-answer-id={item.message.answerId}
                  data-message-id={item.message.id}
                  data-channel={item.message.channel ?? "legacy"}
                  className={
                    item.message.role === "user"
                      ? "flex flex-col items-end py-2"
                      : "group/message min-w-0 py-3"
                  }
                >
                  {item.message.role === "user" ? (
                    <>
                      <div className="max-w-[85%] rounded-2xl bg-secondary px-4 py-2 whitespace-pre-wrap break-words text-sm">
                        {item.message.text}
                      </div>
                      <MessageAttachments items={item.message.documents} />
                    </>
                  ) : (
                    <div className="min-w-0 w-full">
                      {item.message.provisional === true && (
                        <div
                          className="mb-3 inline-flex rounded-md border border-border bg-muted px-2 py-1 text-xs font-medium text-muted-foreground"
                          role="status"
                        >
                          {item.message.provisionalState === "interrupted"
                            ? "Réponse interrompue"
                            : "Rédaction en cours"}
                        </div>
                      )}
                      {item.message.content_state === "too_large" && (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => onLoadContent?.(item.message)}
                        >
                          Charger la réponse complète
                        </Button>
                      )}
                      {item.message.content_state === "unavailable" && (
                        <p role="status">
                          {item.message.history_notice ??
                            "Le contenu de cet échange n’est plus disponible."}
                        </p>
                      )}
                      <ChatMarkdown
                        theme="light"
                        text={presentText(
                          item.message.text,
                          state.internalIdentifiers,
                          !item.message.complete &&
                            item.message.provisionalState !== "interrupted",
                        )}
                        isStreaming={
                          !item.message.complete &&
                          item.message.provisionalState !== "interrupted"
                        }
                        openLink={openLink}
                        resolveDocumentLink={resolveDocumentLink}
                        documentTaskId={item.message.taskId}
                      />
                      <ConversationArtifacts
                        items={attachedOutputs.get(item.message.id) ?? []}
                        allOutputs={allOutputs}
                      />
                      {item.message.complete && (
                        <Button
                          size="icon-xs"
                          variant="ghost-muted"
                          aria-label={
                            copiedMessage === item.message.id
                              ? "Réponse copiée"
                              : "Copier la réponse"
                          }
                          title={
                            copiedMessage === item.message.id
                              ? "Copiée"
                              : "Copier la réponse"
                          }
                          onClick={() => {
                            const view = identityKey;
                            void writeTextToClipboard(
                              presentText(
                                item.message.text,
                                state.internalIdentifiers,
                              ),
                            )
                              .then(() => {
                                if (copyIdentity.current === view) {
                                  setCopiedMessage(item.message.id);
                                  setCopyError("");
                                }
                              })
                              .catch(
                                () =>
                                  copyIdentity.current === view &&
                                  setCopyError(
                                    "La copie de la réponse n’a pas abouti.",
                                  ),
                              );
                          }}
                        >
                          {copiedMessage === item.message.id ? (
                            <CheckIcon className="size-3" />
                          ) : (
                            <CopyIcon className="size-3" />
                          )}
                        </Button>
                      )}
                      {Boolean(item.message.sources.length) && (
                        <details className="mt-2 text-xs text-muted-foreground">
                          <summary>Sources consultées</summary>
                          {item.message.sources.map((s, i) => (
                            <p key={i}>
                              {sourceReferenceUrl(s, state.sessionId) ? (
                                <a
                                  href={sourceReferenceUrl(s, state.sessionId)}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  onClick={
                                    openLink
                                      ? (event) => {
                                          event.preventDefault();
                                          openLink(
                                            sourceReferenceUrl(
                                              s,
                                              state.sessionId,
                                            )!,
                                          );
                                        }
                                      : undefined
                                  }
                                >
                                  {s.label}
                                </a>
                              ) : (
                                s.label
                              )}
                              {s.detail && ` · ${s.detail}`}
                            </p>
                          ))}
                        </details>
                      )}
                      {item.message.legacy && (
                        <small className="text-muted-foreground">
                          Conversation historique — phases non distinguées.
                        </small>
                      )}
                    </div>
                  )}
                </article>
              )}
            </div>
          )}
        />
      ) : (
        <p className="p-6 text-sm text-muted-foreground" role="status">
          Chargement des échanges…
        </p>
      )}
      {away && (
        <Button
          className="absolute bottom-3 right-4"
          variant="secondary"
          size="sm"
          onClick={() => {
            list.current?.scrollToEnd({ animated: false });
            setAway(false);
          }}
        >
          Revenir au dernier échange
        </Button>
      )}
    </div>
  );
});
