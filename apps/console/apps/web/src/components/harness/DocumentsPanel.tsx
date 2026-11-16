import { useEffect, useRef, useState } from "react";
import {
  UploadIcon,
  DownloadIcon,
  FileTextIcon,
  SearchIcon,
} from "lucide-react";
import { Button } from "../ui/button";
import { Dialog, DialogPopup } from "../ui/dialog";
import type { ProductClient } from "../../../../../packages/harness-mode/client";
import {
  documentContentPath,
  formatBytes,
  groupConversationOutputs,
  matchingOutputGroups,
  type ConversationDocument,
  type ConversationOutput,
  type DocumentExtraction,
} from "../../../../../packages/harness-mode/documents";
import { matchingDocuments } from "../../../../../packages/harness-mode/document-mentions";
import type { ConversationDocuments } from "./useConversationDocuments";
import { ArtifactHistory, ArtifactSourceLink } from "./ConversationArtifacts";
const message = (error: unknown) =>
  error instanceof Error ? error.message : "Le document est indisponible.";
const states: Record<string, string> = {
  queued: "Lecture en attente",
  running: "Lecture en cours",
  ready: "Prêt",
  failed: "Lecture impossible",
};
function extractionError(code: string | null | undefined) {
  return (
    (
      {
        document_no_extractable_text: "Aucun texte exploitable dans ce PDF.",
        document_encrypted: "Ce PDF est chiffré.",
        document_job_interrupted: "La lecture a été interrompue.",
        document_active_content:
          "Le classeur contient des macros ou des connexions externes non autorisées.",
        document_invalid_encoding:
          "Le document doit utiliser l’encodage UTF-8.",
      } as Record<string, string>
    )[code ?? ""] ?? "Le contenu n’a pas pu être lu."
  );
}
export function DocumentsPanel({
  api,
  sessionId,
  readOnly,
  canUpload,
  canExtract,
  outputs,
  outputsError,
  outputsLoading,
  reloadOutputs,
  selected,
  onSelect,
  onReference,
  controller,
}: {
  api: ProductClient;
  sessionId: string;
  readOnly: boolean;
  canUpload: boolean;
  canExtract: boolean;
  outputs: ConversationOutput[];
  outputsError: string;
  outputsLoading: boolean;
  reloadOutputs: () => void;
  selected: ConversationDocument[];
  onSelect: (items: ConversationDocument[]) => void;
  onReference: (document: ConversationDocument) => void;
  controller: ConversationDocuments;
}) {
  const [filter, setFilter] = useState<"all" | "inputs" | "outputs">("all");
  const [query, setQuery] = useState("");
  const [preview, setPreview] = useState<ConversationDocument | null>(null);
  const [drag, setDrag] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const extractionAttempts = useRef(new Map<string, string>());
  const documents = matchingDocuments(controller.documents, query);
  const allOutputs = new Map(outputs.map((item) => [item.id, item]));
  const outputGroups = groupConversationOutputs(outputs);
  const created = matchingOutputGroups(outputGroups, query, allOutputs);
  const count =
    (filter !== "outputs" ? documents.length : 0) +
    (filter !== "inputs" ? created.length : 0);
  async function extract(document: ConversationDocument) {
    const key =
      extractionAttempts.current.get(document.id) ?? crypto.randomUUID();
    extractionAttempts.current.set(document.id, key);
    try {
      await api.request(
        `/api/v1/documents/${encodeURIComponent(document.id)}/extract`,
        { method: "POST", body: JSON.stringify({ idempotency_key: key }) },
      );
      extractionAttempts.current.delete(document.id);
      controller.reload();
    } catch (error) {
      controller.setError(message(error));
    }
  }
  return (
    <section
      className={`conversation-documents-page${drag ? " dragging" : ""}`}
      aria-label="Documents de la conversation"
      onDragOver={(event) => {
        if (canUpload && event.dataTransfer.types.includes("Files")) {
          event.preventDefault();
          setDrag(true);
        }
      }}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node))
          setDrag(false);
      }}
      onDrop={(event) => {
        if (canUpload && event.dataTransfer.files.length) {
          event.preventDefault();
          setDrag(false);
          controller.uploadFiles(Array.from(event.dataTransfer.files));
        }
      }}
    >
      <div className="documents-page-heading">
        <div>
          <h2>Documents</h2>
          <span className="quiet">
            {count} document{count === 1 ? "" : "s"}
          </span>
        </div>
        {canUpload && (
          <Button variant="outline" onClick={() => picker.current?.click()}>
            <UploadIcon className="size-4" aria-hidden="true" />
            Ajouter des documents
          </Button>
        )}
        <input
          ref={picker}
          type="file"
          multiple
          hidden
          accept=".csv,.xlsx,.md,.pdf"
          onChange={(event) => {
            controller.uploadFiles(Array.from(event.target.files ?? []));
            event.target.value = "";
          }}
        />
      </div>
      <div className="documents-toolbar">
        <div
          className="document-kind-tabs"
          role="tablist"
          aria-label="Types de documents"
        >
          {(
            [
              ["all", "Tous"],
              ["inputs", "Partagés"],
              ["outputs", "Créés"],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              role="tab"
              aria-selected={filter === value}
              onClick={() => setFilter(value)}
            >
              {label}
            </button>
          ))}
        </div>
        <label className="document-search">
          <SearchIcon className="size-4" aria-hidden="true" />
          <input
            type="search"
            aria-label="Rechercher un document"
            placeholder="Rechercher…"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
      </div>
      {(controller.error || outputsError) && (
        <div className="alert error" role="alert">
          {controller.error || outputsError}
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              controller.reload();
              reloadOutputs();
            }}
          >
            Actualiser
          </Button>
        </div>
      )}
      {controller.uploads
        .filter((upload) => upload.status !== "ready")
        .map((upload) => (
          <div className="upload-row" key={upload.id}>
            <FileTextIcon className="size-4" />
            <span>{upload.file.name}</span>
            {upload.status === "uploading" ? (
              <>
                <progress
                  max={100}
                  value={upload.percent}
                  aria-label={`Dépôt de ${upload.file.name}`}
                />
                <span>{upload.percent}%</span>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => upload.controller.abort()}
                >
                  Annuler
                </Button>
              </>
            ) : (
              <>
                <span role="status">{upload.error}</span>
                {upload.status !== "duplicate" && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => void controller.upload(upload.file, upload)}
                  >
                    Réessayer
                  </Button>
                )}
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => controller.dismissUpload(upload.id)}
                >
                  Fermer
                </Button>
              </>
            )}
          </div>
        ))}
      <ul className="document-library-list">
        {filter !== "outputs" &&
          documents.map((document) => (
            <li key={document.id}>
              <FileTextIcon
                className="document-file-icon size-5"
                aria-hidden="true"
              />
              <div className="document-library-name">
                <button onClick={() => setPreview(document)}>
                  {document.name}
                </button>
                <small>
                  {document.format.toUpperCase()} ·{" "}
                  {formatBytes(document.bytes)} ·{" "}
                  {new Date(document.created_at * 1000).toLocaleDateString(
                    "fr-FR",
                  )}
                </small>
                {document.error_code && (
                  <small className="document-error">
                    {extractionError(document.error_code)}
                  </small>
                )}
              </div>
              <span className={`document-status ${document.extraction_status}`}>
                {states[document.extraction_status]}
              </span>
              <div className="document-library-actions">
                <a
                  href={documentContentPath(document.id)}
                  download={document.name}
                  aria-label={`Télécharger ${document.name}`}
                  title="Télécharger"
                >
                  <DownloadIcon className="size-4" />
                </a>
                {canExtract && document.extraction_status === "failed" && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => void extract(document)}
                  >
                    Relancer
                  </Button>
                )}
                {!readOnly && (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={document.extraction_status !== "ready"}
                    onClick={() => {
                      if (
                        selected.length >= 20 &&
                        !selected.some((item) => item.id === document.id)
                      ) {
                        controller.setError(
                          "Un message peut référencer au maximum 20 documents.",
                        );
                        return;
                      }
                      if (!selected.some((item) => item.id === document.id))
                        onSelect([...selected, document]);
                      onReference(document);
                    }}
                  >
                    Référencer
                  </Button>
                )}
              </div>
            </li>
          ))}
        {filter !== "inputs" &&
          created.map((group) => {
            const item = group.current;
            return (
              <li key={group.key}>
                <FileTextIcon
                  className="document-file-icon size-5"
                  aria-hidden="true"
                />
                <div className="document-library-name">
                  <a href={item.url} download={item.name}>
                    {item.name}
                  </a>
                  <small>
                    {item.name.split(".").at(-1)?.toUpperCase()} ·{" "}
                    {formatBytes(item.bytes)}
                  </small>
                  <ArtifactSourceLink item={item} allOutputs={allOutputs} />
                  <ArtifactHistory group={group} allOutputs={allOutputs} />
                </div>
                <span className="document-status">Créé</span>
                <div className="document-library-actions">
                  <a
                    href={item.url}
                    download={item.name}
                    aria-label={`Télécharger ${item.name}`}
                    title="Télécharger"
                  >
                    <DownloadIcon className="size-4" aria-hidden="true" />
                  </a>
                </div>
              </li>
            );
          })}
      </ul>
      {(controller.loading || outputsLoading) && (
        <p role="status" className="quiet">
          Chargement…
        </p>
      )}
      {!controller.loading &&
        !outputsLoading &&
        !(filter !== "outputs" && documents.length) &&
        !(filter !== "inputs" && created.length) && (
          <p className="page-empty">
            {query
              ? "Aucun document correspondant."
              : "Aucun document dans cette conversation."}
          </p>
        )}
      {preview && (
        <DocumentPreview
          key={preview.id}
          api={api}
          document={preview}
          onClose={() => setPreview(null)}
        />
      )}
    </section>
  );
}
function DocumentPreview({
  api,
  document: doc,
  onClose,
}: {
  api: ProductClient;
  document: ConversationDocument;
  onClose: () => void;
}) {
  const [extraction, setExtraction] = useState<DocumentExtraction | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [reload, setReload] = useState(0);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    api
      .request<DocumentExtraction>(
        `/api/v1/documents/${encodeURIComponent(doc.id)}/extraction?offset=0&limit=50`,
        { signal: controller.signal },
      )
      .then((result) => {
        if (!controller.signal.aborted) setExtraction(result);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(message(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [api, doc.id, reload]);
  useEffect(() => {
    if (
      !["queued", "running"].includes(
        extraction?.status ?? doc.extraction_status,
      )
    )
      return;
    const timer = setTimeout(() => setReload((v) => v + 1), 3000);
    return () => clearTimeout(timer);
  }, [extraction?.status, doc.extraction_status, reload]);
  async function next() {
    if (extraction?.next_offset == null || loading) return;
    setLoading(true);
    try {
      const next = await api.request<DocumentExtraction>(
        `/api/v1/documents/${encodeURIComponent(doc.id)}/extraction?offset=${extraction.next_offset}&limit=50`,
      );
      if (alive.current)
        setExtraction({
          ...next,
          segments: [...extraction.segments, ...next.segments],
        });
    } catch (e) {
      if (alive.current) setError(message(e));
    } finally {
      if (alive.current) setLoading(false);
    }
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogPopup
        className="modal document-preview"
        aria-label={`Aperçu de ${doc.name}`}
      >
        <h2>{doc.name}</h2>
        <p>
          {formatBytes(doc.bytes)} · Version {doc.version} ·{" "}
          {states[extraction?.status ?? doc.extraction_status]}
        </p>
        {error && <p role="alert">{error}</p>}
        {extraction?.error_code && (
          <p role="alert">{extractionError(extraction.error_code)}</p>
        )}
        <Button
          variant="ghost"
          size="sm"
          disabled={loading}
          onClick={() => setReload((v) => v + 1)}
        >
          Actualiser l’extrait
        </Button>
        {extraction?.segments.map((segment, index) => (
          <article key={index}>
            <small>
              {Object.entries(segment.locator)
                .map(([key, value]) => `${key}: ${value}`)
                .join(" · ")}
            </small>
            <pre>{segment.text}</pre>
          </article>
        ))}
        {extraction?.truncated && (
          <p>Extrait limité ; le fichier original reste disponible.</p>
        )}
        {extraction?.next_offset != null && (
          <Button disabled={loading} onClick={() => void next()}>
            Lire la suite
          </Button>
        )}
        {loading && <p role="status">Chargement…</p>}
        <a href={documentContentPath(doc.id)} download={doc.name}>
          Télécharger l’original
        </a>
      </DialogPopup>
    </Dialog>
  );
}
