import { useEffect, useRef, useState } from "react";
import {
  ServiceError,
  StalePresentationResponse,
  type ProductClient,
} from "../../../../../packages/harness-mode/client";
import {
  documentValidation,
  type ConversationDocument,
  type DocumentFormat,
  type DocumentList,
} from "../../../../../packages/harness-mode/documents";

export interface DocumentUpload {
  id: string;
  file: File;
  percent: number;
  status: "uploading" | "failed" | "cancelled" | "ready" | "duplicate";
  error?: string;
  controller: AbortController;
}
const message = (error: unknown) =>
  error instanceof Error ? error.message : "Le document est indisponible.";

export function useConversationDocuments({
  api,
  sessionId,
  actorId,
  canRead,
  canUpload,
  onAttach,
}: {
  api: ProductClient;
  sessionId?: string;
  actorId?: string;
  canRead: boolean;
  canUpload: boolean;
  onAttach: (document: ConversationDocument) => void;
}) {
  const [documents, setDocuments] = useState<ConversationDocument[]>([]);
  const [formats, setFormats] = useState<DocumentFormat[]>([]);
  const [uploads, setUploads] = useState<DocumentUpload[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadedScope, setLoadedScope] = useState("");
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const jobs = useRef(new Map<string, DocumentUpload>());
  const generation = useRef(0);
  const attachWhenReady = useRef(new Set<string>());
  const current = useRef({ sessionId, actorId, onAttach });
  current.current = { sessionId, actorId, onAttach };
  const reload = () => setRevision((value) => value + 1);

  useEffect(() => {
    generation.current++;
    for (const job of jobs.current.values()) job.controller.abort();
    jobs.current.clear();
    attachWhenReady.current.clear();
    setDocuments([]);
    setFormats([]);
    setLoading(false);
    setLoadedScope("");
    setUploads([]);
    setError("");
    return () => {
      generation.current++;
      for (const job of jobs.current.values()) job.controller.abort();
    };
  }, [sessionId, actorId, canRead]);

  useEffect(() => {
    if (!sessionId || !actorId || !canRead) return;
    const controller = new AbortController();
    const load = async () => {
      setLoading(true);
      try {
        let offset: number | null = 0;
        const items: ConversationDocument[] = [];
        while (offset !== null) {
          const page: DocumentList = await api.request(
            `/api/v1/sessions/${encodeURIComponent(sessionId)}/documents?limit=100&offset=${offset}`,
            { signal: controller.signal },
          );
          if (controller.signal.aborted) return;
          items.push(...page.documents);
          offset = page.next_offset;
          setDocuments([...items]);
          for (const document of page.documents) {
            if (
              attachWhenReady.current.has(document.id) &&
              document.extraction_status === "ready"
            ) {
              attachWhenReady.current.delete(document.id);
              current.current.onAttach(document);
            }
          }
        }
        if (!controller.signal.aborted)
          setLoadedScope(`${actorId}:${sessionId}`);
      } catch (error) {
        if (
          !controller.signal.aborted &&
          !(error instanceof StalePresentationResponse)
        )
          setError(message(error));
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    void load();
    return () => controller.abort();
  }, [api, sessionId, actorId, canRead, revision]);

  useEffect(() => {
    if (!actorId || !canRead) return;
    const controller = new AbortController();
    api
      .request<{ formats: DocumentFormat[] }>("/api/v1/document-formats", {
        signal: controller.signal,
      })
      .then((result) => {
        if (!controller.signal.aborted) setFormats(result.formats);
      })
      .catch((error) => {
        if (
          !controller.signal.aborted &&
          !(error instanceof StalePresentationResponse)
        )
          setError(message(error));
      });
    return () => controller.abort();
  }, [api, actorId, canRead]);

  const pendingExtraction = documents.some((document) =>
    ["queued", "running"].includes(document.extraction_status),
  );
  useEffect(() => {
    if (!pendingExtraction || loading) return;
    const timer = setTimeout(reload, 1500);
    return () => clearTimeout(timer);
  }, [pendingExtraction, loading, revision]);

  function update(job: DocumentUpload) {
    jobs.current.set(job.id, job);
    setUploads([...jobs.current.values()]);
  }
  async function upload(file: File, previous?: DocumentUpload) {
    if (!sessionId || !canUpload) return;
    const owner = { sessionId, actorId, generation: generation.current };
    const valid = () =>
      generation.current === owner.generation &&
      current.current.sessionId === owner.sessionId &&
      current.current.actorId === owner.actorId;
    let contract = formats;
    if (!contract.length) {
      try {
        contract = (
          await api.request<{ formats: DocumentFormat[] }>(
            "/api/v1/document-formats",
          )
        ).formats;
      } catch (error) {
        if (valid()) setError(message(error));
        return;
      }
    }
    if (!valid()) return;
    const validation = documentValidation(file, contract);
    if (validation) {
      setError(`${file.name} — ${validation}`);
      return;
    }
    const job: DocumentUpload = {
      id: previous?.id ?? crypto.randomUUID(),
      file,
      percent: 0,
      status: "uploading",
      controller: new AbortController(),
    };
    update(job);
    setError("");
    try {
      const { document } = await api.upload<{ document: ConversationDocument }>(
        `/api/v1/sessions/${encodeURIComponent(sessionId)}/documents?filename=${encodeURIComponent(file.name)}`,
        file,
        job.id,
        (percent) => {
          if (valid() && jobs.current.has(job.id))
            update({ ...jobs.current.get(job.id)!, percent });
        },
        job.controller.signal,
      );
      if (!valid()) return;
      jobs.current.delete(job.id);
      setUploads([...jobs.current.values()]);
      attachWhenReady.current.add(document.id);
      if (document.extraction_status === "ready") {
        attachWhenReady.current.delete(document.id);
        current.current.onAttach(document);
      }
      reload();
    } catch (error) {
      if (!valid()) return;
      if (
        error instanceof ServiceError &&
        error.code === "document_already_uploaded"
      ) {
        const document = (
          error.details as { document?: ConversationDocument } | undefined
        )?.document;
        update({
          ...job,
          // Duplicate feedback needs the name, while retries alone retain file bytes.
          file: new File([], file.name),
          percent: 100,
          status: "duplicate",
          error: "Ce document est déjà présent dans la conversation.",
        });
        if (document?.session_id === sessionId) {
          attachWhenReady.current.add(document.id);
          if (document.extraction_status === "ready") {
            attachWhenReady.current.delete(document.id);
            current.current.onAttach(document);
          }
        }
        reload();
      } else
        update({
          ...job,
          status: job.controller.signal.aborted ? "cancelled" : "failed",
          error: message(error),
        });
    }
  }
  return {
    documents,
    formats,
    uploads,
    loading,
    loaded: canRead && loadedScope === `${actorId}:${sessionId}`,
    error,
    reload,
    setError,
    upload,
    uploadFiles: (files: File[]) => {
      for (const file of files) void upload(file);
    },
    uploading: uploads.some((job) => job.status === "uploading"),
    preparing: documents.some(
      (document) =>
        attachWhenReady.current.has(document.id) &&
        document.extraction_status !== "ready",
    ),
    preparationError: documents
      .filter(
        (document) =>
          attachWhenReady.current.has(document.id) &&
          document.extraction_status === "failed",
      )
      .map(
        (document) =>
          `La lecture de « ${document.name} » a échoué. Relancez-la dans Documents ou retirez-le du message.`,
      )
      .join(" "),
    dismissErrors: () => {
      setError("");
      for (const document of documents)
        if (document.extraction_status === "failed")
          attachWhenReady.current.delete(document.id);
      for (const [id, job] of jobs.current)
        if (job.status !== "uploading") jobs.current.delete(id);
      setUploads([...jobs.current.values()]);
    },
    dismissUpload: (id: string) => {
      jobs.current.delete(id);
      setUploads([...jobs.current.values()]);
    },
  };
}
export type ConversationDocuments = ReturnType<typeof useConversationDocuments>;
