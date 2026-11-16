import { useEffect, useState } from "react";
import { DownloadIcon, PaperclipIcon } from "lucide-react";
import {
  StalePresentationResponse,
  type ProductClient,
} from "../../../../../packages/harness-mode/client";
import {
  conversationOutputs,
  documentContentPath,
  formatBytes,
  groupConversationOutputs,
  outputSource,
  type ConversationOutput,
  type ConversationOutputGroup,
  type MessageDocument,
} from "../../../../../packages/harness-mode/documents";

export function useConversationOutputs(
  api: ProductClient,
  sessionId: string | undefined,
  actorId: string | undefined,
  revision: string,
) {
  const key =
    sessionId && actorId ? JSON.stringify([sessionId, actorId]) : undefined;
  const [inventory, setInventory] = useState<{
    key: string;
    items: ConversationOutput[];
    error: string;
  }>();
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!sessionId || !key) {
      setInventory(undefined);
      return;
    }
    const controller = new AbortController();
    api
      .request<{ artifacts: ConversationOutput[] }>(
        `/api/v1/sessions/${encodeURIComponent(sessionId)}/artifacts`,
        { signal: controller.signal },
      )
      .then((response) => {
        if (!controller.signal.aborted)
          setInventory({
            key,
            items: conversationOutputs(response.artifacts),
            error: "",
          });
      })
      .catch((error) => {
        if (
          controller.signal.aborted ||
          error instanceof StalePresentationResponse
        )
          return;
        setInventory({
          key,
          items: [],
          error: "Les documents créés sont momentanément indisponibles.",
        });
      });
    return () => controller.abort();
  }, [sessionId, key, revision, api, retry]);
  return {
    items: inventory && inventory.key === key ? inventory.items : EMPTY_OUTPUTS,
    error: inventory && inventory.key === key ? inventory.error : "",
    loading: Boolean(key && inventory?.key !== key),
    reload: () => setRetry((value) => value + 1),
  };
}
const EMPTY_OUTPUTS: ConversationOutput[] = [];

export function MessageAttachments({ items }: { items?: MessageDocument[] }) {
  if (!items?.length) return null;
  return (
    <ul
      className="conversation-artifacts sent-attachments"
      aria-label="Pièces jointes"
    >
      {items.map((item) => (
        <li key={item.id}>
          <a href={documentContentPath(item.id)} download={item.name}>
            <PaperclipIcon className="size-4 shrink-0" aria-hidden="true" />
            <span>{item.name}</span>
          </a>
        </li>
      ))}
    </ul>
  );
}

export function ConversationArtifacts({
  items,
  allOutputs,
}: {
  items: ConversationOutput[];
  allOutputs: ReadonlyMap<string, ConversationOutput>;
}) {
  if (!items.length) return null;
  const groups = groupConversationOutputs(items, [...allOutputs.values()]);
  return (
    <ul className="conversation-artifacts" aria-label="Documents créés">
      {groups.map((group) => (
        <li key={group.key} className="conversation-artifact-group">
          <div className="artifact-links">
            <ArtifactLinks item={group.current} allOutputs={allOutputs} />
          </div>
          <ArtifactHistory group={group} allOutputs={allOutputs} />
        </li>
      ))}
    </ul>
  );
}

export function ArtifactLinks({
  item,
  allOutputs,
}: {
  item: ConversationOutput;
  allOutputs: ReadonlyMap<string, ConversationOutput>;
}) {
  return (
    <>
      <a href={item.url} download={item.name}>
        <DownloadIcon className="size-4 shrink-0" aria-hidden="true" />
        <span>{item.name}</span>
      </a>
      <ArtifactSourceLink item={item} allOutputs={allOutputs} />
    </>
  );
}

export function ArtifactSourceLink({
  item,
  allOutputs,
}: {
  item: ConversationOutput;
  allOutputs: ReadonlyMap<string, ConversationOutput>;
}) {
  const source = outputSource(item, allOutputs);
  return source ? (
    <a
      className="artifact-source"
      href={source.path}
      download={source.name ?? ""}
      aria-label={`Télécharger le Markdown source de ${item.name}`}
    >
      Markdown source
    </a>
  ) : null;
}

export function ArtifactHistory({
  group,
  allOutputs,
}: {
  group: ConversationOutputGroup;
  allOutputs: ReadonlyMap<string, ConversationOutput>;
}) {
  return (
    <>
      <ArtifactVersionList
        items={group.previous}
        allOutputs={allOutputs}
        label="Versions précédentes"
      />
      <ArtifactVersionList
        items={group.sourcePrevious}
        allOutputs={allOutputs}
        label="Historique de la source"
      />
    </>
  );
}

function ArtifactVersionList({
  items,
  allOutputs,
  label,
}: {
  items: readonly ConversationOutput[];
  allOutputs: ReadonlyMap<string, ConversationOutput>;
  label: string;
}) {
  if (!items.length) return null;
  return (
    <details className="artifact-history">
      <summary>
        {label} ({items.length})
      </summary>
      <ol>
        {items.map((item) => (
          <li key={item.id}>
            <a
              href={item.url}
              download={item.name}
              aria-label={`Télécharger ${item.name} — version ${item.path_version}`}
            >
              Version {item.path_version} · {formatBytes(item.bytes)}
            </a>
            <ArtifactSourceLink item={item} allOutputs={allOutputs} />
          </li>
        ))}
      </ol>
    </details>
  );
}
