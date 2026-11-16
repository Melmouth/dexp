"""Run the installed backend with bounded, private, credential-redacted diagnostics."""

from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import sys
import threading


class PrivateLog(io.TextIOBase):
    def __init__(self, stream, secrets):
        self.stream = stream
        self.secrets = sorted(set(secrets), key=len, reverse=True)
        self.pending = ""
        self.lock = threading.RLock()
        self.tail = max([len(value) for value in self.secrets] + [1]) - 1

    @property
    def encoding(self):
        return "utf-8"

    def _write(self, value):
        for secret in self.secrets:
            value = value.replace(secret, "[redacted]")
        self.stream.write(value)
        self.stream.flush()

    def write(self, value):
        with self.lock:
            self.pending += value
            while "\n" in self.pending:
                line, self.pending = self.pending.split("\n", 1)
                self._write(line + "\n")
            if len(self.pending) > 1_000_000:
                # Keep enough overlap to redact credentials split across writes.
                end = len(self.pending) - self.tail
                for secret in self.secrets:
                    begin = max(0, end - len(secret) + 1)
                    found = self.pending.find(secret, begin)
                    if found >= 0 and found < end:
                        end = min(end, found)
                self._write(self.pending[:end])
                self.pending = self.pending[end:]
        return len(value)

    def flush(self):
        with self.lock:
            if self.pending:
                self._write(self.pending)
                self.pending = ""
            self.stream.flush()


@contextmanager
def private_diagnostics(root):
    from manager import safe_path

    root = safe_path(root)
    folder = root / "diagnostics"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = safe_path(folder / "backend.log")
    if path.exists() and path.stat().st_size > 10_000_000:
        previous = safe_path(folder / "backend.previous.log")
        os.replace(path, previous)
    secrets = []
    for name in ("deployment.json", "readers.json"):
        data = json.loads(safe_path(root / "secrets" / name).read_bytes())
        secrets.extend(value for value in data.values() if isinstance(value, str) and len(value) >= 16)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
        destination = PrivateLog(stream, secrets)
        oldout, olderr = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = destination
        try:
            yield path
        finally:
            destination.flush()
            sys.stdout, sys.stderr = oldout, olderr


def main():
    # This directory is part of the trusted admitted deployment bootstrap.
    sys.path.insert(0, str(Path(__file__).parent))
    root, config = sys.argv[1:]
    with private_diagnostics(Path(root)):
        try:
            from harness.product.demo import create_demo_app
            from harness.product.server import run_product_server

            app = create_demo_app(config)
            run_product_server(app, host="127.0.0.1", port=app.state.config.port)
            return 0
        except BaseException:
            import traceback

            traceback.print_exc()
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
