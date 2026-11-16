"""Render Pele's static SVG in a browser-free, resource-bounded pipeline."""

from __future__ import annotations

import gzip
import json
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from xml.etree import ElementTree as ET

import quickjs
from resvg_py import svg_to_bytes

from . import ASSETS, PdfRenderError


SVG_NS = "http://www.w3.org/2000/svg"
FONT_FILES = tuple(str(path) for path in sorted(ASSETS.glob("*.ttf")))
MAX_DIAGRAMS = 16
MAX_TOTAL_PIXELS = 64_000_000
_MAX_SVG_BYTES = 1_048_576
_MAX_SOURCE_BYTES = 64_000
_DPI_SCALE = 3  # Three raster pixels per PDF point.
_SVG_TAGS = frozenset((
    "svg", "g", "title", "desc", "defs", "marker", "clipPath", "linearGradient", "radialGradient",
    "stop", "circle", "ellipse", "rect", "path", "polygon", "polyline", "line", "text", "tspan",
))
_STYLE_PROPERTIES = frozenset((
    "fill", "fill-opacity", "fill-rule", "stroke", "stroke-opacity", "stroke-width", "stroke-linecap",
    "stroke-linejoin", "stroke-dasharray", "stroke-dashoffset", "stroke-miterlimit", "opacity", "color",
    "font-family", "font-size", "font-weight", "font-style", "text-anchor", "dominant-baseline",
    "alignment-baseline", "text-decoration", "letter-spacing", "word-spacing", "stop-color", "stop-opacity",
    "rx", "ry", "display", "visibility", "direction", "paint-order", "clip-path", "clip-rule",
    "marker-start", "marker-mid", "marker-end",
))
_ATTRIBUTES = _STYLE_PROPERTIES | frozenset((
    "x", "y", "x1", "x2", "y1", "y2", "dx", "dy", "cx", "cy", "fx", "fy", "r", "d", "points",
    "width", "height", "viewBox", "preserveAspectRatio", "transform", "id", "refX", "refY", "orient",
    "markerWidth", "markerHeight", "markerUnits", "gradientUnits", "gradientTransform", "offset",
    "clipPathUnits", "{http://www.w3.org/XML/1998/namespace}space",
))
_VARIABLE = re.compile(r"var\((--[\w-]+)(?:,\s*([^()]+))?\)")
_LOCAL_URL = re.compile(r"url\(#[\w.-]+\)")
_VALUE = re.compile(r"[\w\s#.,%()+\-'/:]*\Z")
_RENDER = """JSON.stringify((() => {
    try {
        return pele.render(markdown, {
            links: false, images: false, responsive: false,
            fontFamily: 'DejaVu Sans', fontFamilyMono: 'DejaVu Sans Mono',
            maxEdges: 300, limit: 64000, outputLimit: 1048576,
        });
    } catch (error) {
        return {error: error.code || 'syntax'};
    }
})())"""


@dataclass(frozen=True, slots=True)
class Panel:
    png: bytes
    width: float
    height: float


@lru_cache(maxsize=1)
def _engine() -> str:
    return gzip.decompress((ASSETS / "pele.global.js.gz").read_bytes()).decode("utf-8")


def _render_svg(markdown: str, palette: dict[str, str] | None = None) -> tuple[ET.Element, float, float]:
    if len(markdown.encode("utf-8")) > _MAX_SOURCE_BYTES:
        raise PdfRenderError("diagram_too_large")
    context = quickjs.Context()
    context.set_memory_limit(48 * 1024 * 1024)
    context.set_time_limit(1.5)
    context.set_max_stack_size(1024 * 1024)
    try:
        context.eval(_engine())
        context.set("markdown", markdown)
        result = json.loads(context.eval(_RENDER))
    except quickjs.JSException:
        raise PdfRenderError("diagram_too_large") from None
    if "error" in result:
        code = {"unsupported-diagram": "diagram_unsupported", "limit": "diagram_too_large"}
        raise PdfRenderError(code.get(result["error"], "diagram_invalid"))
    width, height, svg = result["width"], result["height"], result["svg"]
    if not (0 < width <= 10000 and 0 < height <= 10000) or len(svg.encode("utf-8")) > _MAX_SVG_BYTES:
        raise PdfRenderError("diagram_too_large")
    return _static_svg(svg, palette), width, height


def _declarations(style: str) -> dict[str, str]:
    return {name.strip(): value.strip() for part in style.split(";") if ":" in part
            for name, value in [part.split(":", 1)]}


def _static_svg(svg: str, palette: dict[str, str] | None = None) -> ET.Element:
    # Only Pele's emitted geometry and presentation attributes reach resvg.
    # XML entities, external images, CSS and active DOM elements are excluded.
    if "<!" in svg:
        raise PdfRenderError("diagram_unsupported")
    try:
        source = ET.fromstring(svg)
    except ET.ParseError:
        raise PdfRenderError("diagram_unsupported") from None
    if source.tag != f"{{{SVG_NS}}}svg":
        raise PdfRenderError("diagram_unsupported")

    variables = dict(palette or {})
    variables.update({name: value for name, value in _declarations(source.get("style", "")).items()
                      if name.startswith("--_")})

    def value_for(value: str) -> str | None:
        for _ in range(4):
            if "var(" not in value:
                break
            value = _VARIABLE.sub(lambda match: variables.get(match[1], match[2] or ""), value)
        if _LOCAL_URL.fullmatch(value):
            return value
        if "url" in value.lower() or "var(" in value or not _VALUE.fullmatch(value):
            return None
        return value

    for element in source.iter():
        if not element.tag.startswith(f"{{{SVG_NS}}}") or element.tag.split("}", 1)[1] not in _SVG_TAGS:
            raise PdfRenderError("diagram_unsupported")
        if re.search(r"\bpele-shape-image\w*\b", element.get("class", "")):
            raise PdfRenderError("diagram_unsupported")
        attrs = {name: value for name, value in element.attrib.items() if name in _ATTRIBUTES}
        attrs.update({name: value for name, value in _declarations(element.get("style", "")).items()
                      if name in _STYLE_PROPERTIES})
        element.attrib.clear()
        element.attrib.update({name: parsed for name, value in attrs.items()
                               if (parsed := value_for(value)) is not None})
    source.set("font-family", "DejaVu Sans")
    source.set("font-size", "16")
    return source


def _image(source: ET.Element, width_pt: float, height_pt: float, pixel_budget: int) -> tuple[Panel, int]:
    pixels_w, pixels_h = math.ceil(width_pt * _DPI_SCALE), math.ceil(height_pt * _DPI_SCALE)
    used = pixels_w * pixels_h
    if used > pixel_budget:
        raise PdfRenderError("diagram_too_large")
    source.set("width", str(pixels_w))
    source.set("height", str(pixels_h))
    svg = ET.tostring(source, encoding="unicode")
    try:
        png = svg_to_bytes(svg_string=svg, background="#ffffff", skip_system_fonts=True,
                           font_files=list(FONT_FILES), font_family="DejaVu Sans",
                           sans_serif_family="DejaVu Sans", monospace_family="DejaVu Sans Mono")
    except (ValueError, RuntimeError):
        raise PdfRenderError("diagram_unsupported") from None
    return Panel(png, width_pt, height_pt), used


def render_diagram(markdown: str, portrait: tuple[float, float], landscape: tuple[float, float],
                   pixel_budget: int, *, palette: dict[str, str] | None = None) -> tuple[Panel, int, bool]:
    """Fit the complete graph on the page orientation that gives it most space."""
    source, width, height = _render_svg(markdown, palette)
    # A small gutter preserves edge strokes and arrowheads at the SVG boundary.
    gutter = 6
    source.set("viewBox", f"{-gutter} {-gutter} {width + 2*gutter} {height + 2*gutter}")
    width += 2 * gutter
    height += 2 * gutter
    portrait_scale = min(portrait[0] / width, portrait[1] / height)
    landscape_scale = min(landscape[0] / width, landscape[1] / height)
    horizontal = landscape_scale > portrait_scale * 1.05
    scale = landscape_scale if horizontal else portrait_scale
    panel, used = _image(source, width * scale, height * scale, pixel_budget)
    return panel, used, horizontal


def render_panels(markdown: str, width_pt: float, height_pt: float, pixel_budget: int) -> tuple[list[Panel], int]:
    """Bounded static rendering for callers that supply a fixed viewport."""
    panel, used, _ = render_diagram(markdown, (width_pt, height_pt), (width_pt, height_pt), pixel_budget)
    return [panel], used
