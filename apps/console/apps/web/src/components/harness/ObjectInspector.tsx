import { useEffect, useRef, useState } from "react";
import { Button } from "../ui/button";
import { Dialog, DialogPopup } from "../ui/dialog";
import {
  ServiceError,
  type ProductClient,
} from "../../../../../packages/harness-mode/client";
import { categoryLabel } from "../../../../../packages/harness-mode/presentation";
import type {
  ObjectReference,
  ObjectSample,
} from "../../../../../packages/harness-mode/object-references";
const failure = (e: unknown) =>
  e instanceof Error ? e.message : "La source est indisponible.";
const cell = (value: unknown) =>
  value == null
    ? "—"
    : typeof value === "object"
      ? JSON.stringify(value)
      : String(value);
const observed = (value: number | string) =>
  new Date(typeof value === "number" ? value * 1000 : value).toLocaleString(
    "fr-FR",
  );
export function ObjectInspector({
  api,
  path,
  onClose,
}: {
  api: ProductClient;
  path: string;
  onClose: () => void;
}) {
  const [reference, setReference] = useState<ObjectReference | null>(null);
  const [sample, setSample] = useState<ObjectSample | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [sampleBusy, setSampleBusy] = useState(false);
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
    setReference(null);
    setSample(null);
    setError("");
    setLoading(true);
    api
      .request<{ reference: ObjectReference }>(path, {
        signal: controller.signal,
      })
      .then((data) => {
        if (!controller.signal.aborted) setReference(data.reference);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(failure(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [api, path, reload]);
  async function loadSample() {
    if (!reference || sampleBusy) return;
    setSampleBusy(true);
    setError("");
    try {
      const result = await api.request<ObjectSample>(
        `/api/v1/object-references/${encodeURIComponent(reference.id)}/sample`,
        { method: "POST", body: JSON.stringify({ limit: 20 }) },
      );
      if (alive.current) setSample(result);
    } catch (e) {
      if (alive.current) {
        setSample(null);
        setError(failure(e));
        if (e instanceof ServiceError && [401, 403, 404].includes(e.status))
          setReference(null);
      }
    } finally {
      if (alive.current) setSampleBusy(false);
    }
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogPopup className="modal object-inspector" aria-label="Source citée">
        <h2>{reference?.name ?? "Source citée"}</h2>
        {loading && <p role="status">Chargement…</p>}
        {error && (
          <div className="alert error" role="alert">
            {error}
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setReload((v) => v + 1)}
            >
              Actualiser
            </Button>
          </div>
        )}
        {reference && (
          <>
            <p className="scope-label">
              {reference.kind} · {reference.source}
              {reference.namespace ? ` · ${reference.namespace}` : ""}
            </p>
            {reference.description && (
              <p className="preserve-whitespace">{reference.description}</p>
            )}
            {reference.comment && (
              <section>
                <h3>Commentaire en base</h3>
                <p className="preserve-whitespace">{reference.comment}</p>
              </section>
            )}
            {reference.observed_at && (
              <p className="scope-label">
                Observation du {observed(reference.observed_at)}
              </p>
            )}
            {reference.current_status && (
              <p className="scope-label">
                État actuel :{" "}
                {(
                  {
                    active: "Actif",
                    inactive: "Inactif",
                    unavailable: "Indisponible",
                    deleted: "Supprimé",
                  } as Record<string, string>
                )[reference.current_status] ?? reference.current_status}
                {reference.current_observed_at
                  ? ` · Observé le ${observed(reference.current_observed_at)}`
                  : ""}
              </p>
            )}
            {reference.annotation_counts && (
              <div className="record-status">
                {Object.entries(reference.annotation_counts).map(
                  ([category, count]) => (
                    <span key={category}>
                      {categoryLabel(category)} : {count}
                    </span>
                  ),
                )}
              </div>
            )}
            {!!reference.annotations?.length && (
              <section>
                <h3>Annotations autorisées</h3>
                {reference.annotations.map((note) => (
                  <details key={note.id} className="source-annotation">
                    <summary>
                      {categoryLabel(note.category ?? note.kind ?? "tip")}
                    </summary>
                    <p className="preserve-whitespace">
                      {note.content ?? note.text}
                    </p>
                    {note.certification_status && (
                      <small>
                        {note.certification_status === "certified"
                          ? "Certifiée"
                          : "Non certifiée"}
                      </small>
                    )}
                  </details>
                ))}
              </section>
            )}
            {!!reference.columns?.length && (
              <section>
                <h3>Colonnes</h3>
                <div className="table-scroll">
                  <table className="product-table">
                    <thead>
                      <tr>
                        <th>Nom</th>
                        <th>Type</th>
                        <th>Commentaire</th>
                      </tr>
                    </thead>
                    <tbody>
                      {reference.columns.map((column, i) => (
                        <tr key={i}>
                          <td>
                            {typeof column === "string" ? column : column.name}
                          </td>
                          <td>
                            {typeof column === "string"
                              ? "—"
                              : (column.type ?? "—")}
                          </td>
                          <td>
                            {typeof column === "string"
                              ? "—"
                              : (column.comment ?? column.description ?? "—")}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}
            <section>
              <h3>Échantillon</h3>
              {reference.sample_available ? (
                <Button
                  variant="outline"
                  disabled={sampleBusy}
                  onClick={() => void loadSample()}
                >
                  {sampleBusy
                    ? "Chargement…"
                    : sample
                      ? "Actualiser l’échantillon"
                      : "Afficher un échantillon"}
                </Button>
              ) : (
                <p className="scope-label">
                  Aucun échantillon disponible avec cette source et vos droits
                  actuels.
                </p>
              )}
              {sample && (
                <>
                  <div className="table-scroll">
                    <table className="product-table">
                      <thead>
                        <tr>
                          {sample.columns.map((column, i) => (
                            <th key={i}>
                              {typeof column === "string"
                                ? column
                                : column.name}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {sample.rows.map((row, i) => (
                          <tr key={i}>
                            {sample.columns.map((column, index) => (
                              <td key={index}>
                                {cell(
                                  Array.isArray(row)
                                    ? row[index]
                                    : row[
                                        typeof column === "string"
                                          ? column
                                          : column.name
                                      ],
                                )}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <p className="scope-label">
                    {sample.rows.length} ligne(s)
                    {sample.truncated ? " · Échantillon limité" : ""}
                    {sample.observed_at
                      ? ` · ${observed(sample.observed_at)}`
                      : ""}
                  </p>
                </>
              )}
            </section>
          </>
        )}
      </DialogPopup>
    </Dialog>
  );
}
