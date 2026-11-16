import {
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
  type Ref,
} from "react";
import { flushSync } from "react-dom";

const MAX_ZOOM = 8;
type Point = { x: number; y: number };
export interface ZoomableImageHandle {
  pan: (key: string) => boolean;
  zoomIn: () => void;
  zoomOut: () => void;
  fit: () => void;
}

/** T3's scroll-based image viewer, with dimensions and image decoding owned by presentation. */
export function ZoomableImage({
  src,
  name,
  mimeType,
  onError,
  onZoomChange,
  ref,
}: {
  src: string;
  name: string;
  mimeType?: string;
  onError: () => void;
  onZoomChange?: (zoom: number) => void;
  ref?: Ref<ZoomableImageHandle>;
}) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const [naturalSize, setNaturalSize] = useState({ width: 0, height: 0 });
  const [viewerSize, setViewerSize] = useState({ width: 1, height: 1 });
  const [zoom, setZoom] = useState(1);
  const zoomRef = useRef(1);
  const pointers = useRef(new Map<number, Point>());
  const dragRef = useRef<{
    x: number;
    y: number;
    left: number;
    top: number;
  } | null>(null);
  const pinchRef = useRef<{
    distance: number;
    zoom: number;
    center: Point;
  } | null>(null);
  const suppressClickRef = useRef(false);
  const [dragging, setDragging] = useState(false);
  const fit = Math.min(
    mimeType === "image/svg+xml" ? Infinity : 1,
    Math.max(1, viewerSize.width - 32) / (naturalSize.width || 1),
    Math.max(1, viewerSize.height - 32) / (naturalSize.height || 1),
  );
  const baseWidth = naturalSize.width * fit,
    baseHeight = naturalSize.height * fit;
  const width = baseWidth * zoom,
    height = baseHeight * zoom;

  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    const update = () => {
      const bounds = viewport.getBoundingClientRect();
      setViewerSize((previous) =>
        previous.width === bounds.width && previous.height === bounds.height
          ? previous
          : { width: bounds.width, height: bounds.height },
      );
    };
    update();
    const observer = new ResizeObserver(update);
    observer.observe(viewport);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    zoomRef.current = 1;
    setZoom(1);
    viewportRef.current?.scrollTo(0, 0);
  }, [viewerSize.width, viewerSize.height, src]);
  useEffect(() => onZoomChange?.(zoom), [zoom, onZoomChange]);

  const changeZoom = (next: number, point?: Point) => {
    const viewport = viewportRef.current;
    const clamped = Math.min(MAX_ZOOM, Math.max(1, next));
    const previous = zoomRef.current;
    if (!viewport || previous === clamped) return;
    const bounds = viewport.getBoundingClientRect();
    const x = point ? point.x - bounds.left : viewport.clientWidth / 2;
    const y = point ? point.y - bounds.top : viewport.clientHeight / 2;
    // Include the centering gutter when the image is smaller than the viewport.
    const anchorX =
      (viewport.scrollLeft +
        x -
        Math.max(0, (viewerSize.width - baseWidth * previous) / 2)) /
      previous;
    const anchorY =
      (viewport.scrollTop +
        y -
        Math.max(0, (viewerSize.height - baseHeight * previous) / 2)) /
      previous;
    zoomRef.current = clamped;
    flushSync(() => setZoom(clamped));
    viewport.scrollLeft =
      anchorX * clamped -
      x +
      Math.max(0, (viewerSize.width - baseWidth * clamped) / 2);
    viewport.scrollTop =
      anchorY * clamped -
      y +
      Math.max(0, (viewerSize.height - baseHeight * clamped) / 2);
  };
  const zoomAction = useRef(changeZoom);
  zoomAction.current = changeZoom;
  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    const wheel = (event: WheelEvent) => {
      if (event.deltaY === 0) return;
      event.preventDefault();
      const delta =
        event.deltaY *
        (event.deltaMode === 1
          ? 16
          : event.deltaMode === 2
            ? viewport.clientHeight
            : 1);
      zoomAction.current(
        zoomRef.current * Math.exp(-delta * (event.ctrlKey ? 0.01 : 0.002)),
        { x: event.clientX, y: event.clientY },
      );
    };
    viewport.addEventListener("wheel", wheel, { passive: false });
    return () => viewport.removeEventListener("wheel", wheel);
  }, []);

  const pan = (key: string) => {
    const viewport = viewportRef.current;
    if (!viewport || zoomRef.current <= 1) return false;
    const delta = {
      ArrowLeft: [-40, 0],
      ArrowRight: [40, 0],
      ArrowUp: [0, -40],
      ArrowDown: [0, 40],
    }[key];
    if (!delta) return false;
    viewport.scrollBy(delta[0]!, delta[1]!);
    return true;
  };
  useImperativeHandle(ref, () => ({
    pan,
    zoomIn: () => changeZoom(zoomRef.current * 1.5),
    zoomOut: () => changeZoom(zoomRef.current / 1.5),
    fit: () => changeZoom(1),
  }));
  const pinch = () => {
    const [a, b] = [...pointers.current.values()];
    return a && b
      ? {
          distance: Math.hypot(a.x - b.x, a.y - b.y),
          center: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
        }
      : null;
  };
  const beginDrag = () => {
    const point = [...pointers.current.values()][0],
      viewport = viewportRef.current;
    dragRef.current =
      point && viewport
        ? { ...point, left: viewport.scrollLeft, top: viewport.scrollTop }
        : null;
  };
  const release = (pointerId: number) => {
    pointers.current.delete(pointerId);
    pinchRef.current = null;
    beginDrag();
    setDragging(pointers.current.size > 0);
  };
  return (
    <div
      ref={viewportRef}
      role="region"
      aria-label={`${name}, image zoomable`}
      aria-description="Molette ou pincement pour zoomer, glisser pour déplacer. Touches plus, moins, flèches et 0 pour ajuster."
      tabIndex={0}
      className="t3-zoomable-image"
      data-zoom={zoom}
      style={{
        width: "100%",
        height: "100%",
        minHeight: 0,
        overflow: "auto",
        touchAction: "none",
        overscrollBehavior: "contain",
        cursor: zoom > 1 ? (dragging ? "grabbing" : "grab") : "zoom-in",
      }}
      onClick={(event) => {
        if (suppressClickRef.current || event.detail > 1) return;
        changeZoom(zoomRef.current > 1 ? 1 : 2, {
          x: event.clientX,
          y: event.clientY,
        });
      }}
      onKeyDown={(event) => {
        if (event.ctrlKey || event.metaKey || event.altKey) return;
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          if (!event.repeat) changeZoom(zoomRef.current > 1 ? 1 : 2);
        } else if (event.key === "+" || event.key === "=") {
          event.preventDefault();
          changeZoom(zoomRef.current * 1.5);
        } else if (event.key === "-") {
          event.preventDefault();
          changeZoom(zoomRef.current / 1.5);
        } else if (event.key === "0") {
          event.preventDefault();
          changeZoom(1);
        } else if (pan(event.key)) event.preventDefault();
      }}
      onPointerDown={(event) => {
        if (event.button !== 0) return;
        if (pointers.current.size === 0) suppressClickRef.current = false;
        pointers.current.set(event.pointerId, {
          x: event.clientX,
          y: event.clientY,
        });
        event.currentTarget.setPointerCapture(event.pointerId);
        const current = pinch();
        if (current) {
          pinchRef.current = { ...current, zoom: zoomRef.current };
          suppressClickRef.current = true;
        } else beginDrag();
        setDragging(true);
      }}
      onPointerMove={(event) => {
        if (!pointers.current.has(event.pointerId)) return;
        pointers.current.set(event.pointerId, {
          x: event.clientX,
          y: event.clientY,
        });
        const current = pinch(),
          initial = pinchRef.current;
        if (current && initial) {
          if (initial.distance > 0)
            changeZoom(
              (initial.zoom * current.distance) / initial.distance,
              initial.center,
            );
          event.currentTarget.scrollLeft -= current.center.x - initial.center.x;
          event.currentTarget.scrollTop -= current.center.y - initial.center.y;
          pinchRef.current = { ...current, zoom: zoomRef.current };
        } else if (dragRef.current && zoomRef.current > 1) {
          const drag = dragRef.current;
          if (Math.hypot(event.clientX - drag.x, event.clientY - drag.y) > 4)
            suppressClickRef.current = true;
          event.currentTarget.scrollLeft = drag.left - (event.clientX - drag.x);
          event.currentTarget.scrollTop = drag.top - (event.clientY - drag.y);
        }
      }}
      onPointerUp={(event) => {
        release(event.pointerId);
        if (event.currentTarget.hasPointerCapture(event.pointerId))
          event.currentTarget.releasePointerCapture(event.pointerId);
      }}
      onPointerCancel={(event) => release(event.pointerId)}
      onLostPointerCapture={(event) => {
        if (pointers.current.has(event.pointerId)) release(event.pointerId);
      }}
    >
      <div
        style={{
          width: Math.max(width, viewerSize.width),
          height: Math.max(height, viewerSize.height),
          display: "grid",
          placeItems: "center",
        }}
      >
        <img
          src={src}
          alt={name}
          draggable={false}
          className="block max-w-none select-none"
          style={{
            width: width || undefined,
            height: height || undefined,
            maxWidth: "none",
          }}
          onLoad={(event) =>
            setNaturalSize({
              width: event.currentTarget.naturalWidth,
              height: event.currentTarget.naturalHeight,
            })
          }
          onError={onError}
        />
      </div>
      <span className="sr-only" aria-live="polite">
        {Math.round(zoom * 100)} %
      </span>
    </div>
  );
}
