import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  ZoomableImage,
  type ZoomableImageHandle,
} from "../components/chat/ZoomableImage";

/** Presentation only: the source is the already-sanitized Mermaid SVG snapshot. */
export function DiagramViewer({
  src,
  snapshot,
  onClose,
}: {
  src: string;
  snapshot: Blob;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const image = useRef<ZoomableImageHandle>(null);
  const [zoom, setZoom] = useState(1);
  const [error, setError] = useState("");
  const [exporting, setExporting] = useState(false);
  useEffect(() => {
    dialog.current?.showModal();
    dialog.current?.querySelector<HTMLElement>(".t3-zoomable-image")?.focus();
  }, []);

  const exportPng = async () => {
    setExporting(true);
    setError("");
    try {
      // A self-contained data URL keeps SVG foreignObject labels origin-clean in canvas.
      const svg = await snapshot.text();
      const source = new Image();
      source.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
      await source.decode();
      const scale = Math.min(
        2,
        4096 / source.naturalWidth,
        4096 / source.naturalHeight,
      );
      if (!Number.isFinite(scale) || scale <= 0)
        throw new Error("Invalid image dimensions");
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(source.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(source.naturalHeight * scale));
      const context = canvas.getContext("2d");
      if (!context) throw new Error("Canvas unavailable");
      context.drawImage(source, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise<Blob>((resolve, reject) =>
        canvas.toBlob(
          (value) =>
            value ? resolve(value) : reject(new Error("PNG unavailable")),
          "image/png",
        ),
      );
      const url = URL.createObjectURL(blob);
      const download = document.createElement("a");
      download.href = url;
      download.download = "diagramme.png";
      download.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setError("L’export PNG n’a pas abouti. Vous pouvez télécharger le SVG.");
    } finally {
      setExporting(false);
    }
  };

  return createPortal(
    <dialog
      ref={dialog}
      className="t3-diagram-dialog"
      aria-label="Diagramme agrandi"
      onClose={onClose}
      onClick={(event) => {
        if (event.target === event.currentTarget) dialog.current?.close();
      }}
    >
      <div className="t3-diagram-panel">
        <div className="t3-diagram-toolbar" aria-label="Commandes du diagramme">
          <strong>Diagramme</strong>
          <button
            onClick={() => image.current?.zoomOut()}
            aria-label="Réduire le diagramme"
            disabled={zoom <= 1}
          >
            −
          </button>
          <output aria-label="Niveau de zoom">
            {Math.round(zoom * 100)} %
          </output>
          <button
            onClick={() => image.current?.zoomIn()}
            aria-label="Zoomer dans le diagramme"
            disabled={zoom >= 8}
          >
            +
          </button>
          <button onClick={() => image.current?.fit()}>Ajuster</button>
          <a href={src} download="diagramme.svg">
            SVG
          </a>
          <button onClick={() => void exportPng()} disabled={exporting}>
            {exporting ? "Export…" : "PNG"}
          </button>
          <button
            onClick={() => dialog.current?.close()}
            aria-label="Fermer le diagramme"
          >
            Fermer
          </button>
        </div>
        <p className="t3-diagram-help">
          Molette ou pincement pour zoomer · glisser pour déplacer · +, −,
          flèches · 0 pour ajuster
        </p>
        {error && <p role="status">{error}</p>}
        <div className="t3-diagram-canvas">
          <ZoomableImage
            ref={image}
            src={src}
            name="Diagramme agrandi"
            mimeType="image/svg+xml"
            onZoomChange={setZoom}
            onError={() => setError("Le diagramme ne peut pas être affiché.")}
          />
        </div>
      </div>
    </dialog>,
    document.body,
  );
}
