"""Process boundary for the bounded, offline document renderer."""

import json
import sys

from . import MAX_MARKDOWN_BYTES, PdfRenderError


def main() -> int:
    try:
        from .layout import build_pdf
        payload = json.loads(sys.stdin.buffer.read(2 * MAX_MARKDOWN_BYTES + 4096))
        result = build_pdf(**payload)
    except (ImportError, FileNotFoundError):
        sys.stdout.write("render_unavailable")
        return 2
    except PdfRenderError as exc:
        sys.stdout.write(exc.code)
        return 2
    except (ValueError, RecursionError):
        sys.stdout.write("render_failed")
        return 2
    sys.stdout.buffer.write(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
