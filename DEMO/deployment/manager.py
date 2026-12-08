"""Own one explicitly installed demo; never discover or stop unrelated services."""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path, PurePosixPath
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.error import URLError
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler

sys.dont_write_bytecode = True
VERSION = "0.9.0"
COMPANY = "Groupe Alizé — Achats"
WORKSPACE_ID = "atelier-achats"
POSTGRES_IMAGE = "postgres@sha256:e8a07d2c7579b038938cdba6c539e580e5001caf9ea203d397b5cc83e76bd938"
SQL_SOURCES = {"bronze": "bronze", "silver": "silver", "gold": "pbi_schema"}
PUBLIC_EXPORTS = ("metadata.bundle.json", "metadata.receipt.json")
MARKER = ".data-explorer-demo.json"


class DeploymentError(RuntimeError):
    pass


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def strict_json(raw):
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise DeploymentError("Duplicate deployment field")
            result[key] = value
        return result

    def nonfinite(_):
        raise DeploymentError("Invalid deployment number")

    def number(value):
        parsed = float(value)
        if not math.isfinite(parsed):
            raise DeploymentError("Invalid deployment number")
        return parsed

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=nonfinite, parse_float=number)


def safe_path(path):
    path = Path(path).expanduser().absolute()
    if any(part.is_symlink() for part in (path, *path.parents)) or path.resolve() != path:
        raise DeploymentError("Deployment paths must be direct paths without symlinks")
    return path


def atomic_json(path, value):
    private_write(path, json.dumps(value, ensure_ascii=False, indent=2).encode() + b"\n")


def private_write(path, raw):
    path = safe_path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def private_copy(source, destination, expected):
    """Stream large signed image archives without materializing them in RAM."""
    source = safe_path(source)
    destination = safe_path(destination)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".copy-", dir=destination.parent)
    try:
        os.fchmod(fd, 0o600)
        checksum = hashlib.sha256()
        with source.open("rb") as incoming, os.fdopen(fd, "wb") as outgoing:
            while chunk := incoming.read(1024 * 1024):
                checksum.update(chunk)
                outgoing.write(chunk)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        if checksum.hexdigest() != expected:
            raise DeploymentError("The distribution changed during admission")
        os.replace(name, destination)
    finally:
        Path(name).unlink(missing_ok=True)


def run(command, *, environment=None, timeout=180, capture=False):
    # Never print commands, subprocess bodies, DSNs or authentication material.
    result = subprocess.run(
        [str(part) for part in command],
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    if result.returncode:
        raise DeploymentError("A deployment command failed; existing services and accounts were preserved")
    if capture:
        if len(result.stdout) > 4_000_000:
            raise DeploymentError("Deployment response exceeds its supported bound")
        return result.stdout.decode("utf-8").strip()
    return None


def load_verifier():
    # The currently executing bootstrap is obtained through the operator's
    # trusted channel. --payload is unadmitted data until verification ends.
    path = Path(__file__).with_name("product_bundle.py")
    if not path.is_file():
        path = Path(__file__).resolve().parents[2] / "src/harness/product_release.py"
    path = safe_path(path)
    spec = importlib.util.spec_from_file_location("_demo_publisher_verifier", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify_distribution(payload, public_key=None, *, qualification=False):
    payload = safe_path(payload)
    verifier = load_verifier()
    manifest_path = payload / "demo-release.json"
    if not manifest_path.is_file():
        raise DeploymentError("Build or obtain the complete demo distribution before installation")
    manifest = strict_json(manifest_path.read_bytes())
    if (
        not isinstance(manifest, dict)
        or manifest.get("product") != "data-explorer-demo"
        or manifest.get("version") != VERSION
    ):
        raise DeploymentError("Unexpected demo distribution identity")
    signature = manifest.get("signature")
    if signature is None:
        if not qualification:
            raise DeploymentError("An unsigned demo requires explicit --qualification")
    else:
        if not isinstance(signature, dict) or public_key is None or signature.get("algorithm") != "Ed25519":
            raise DeploymentError("A trusted Ed25519 publisher key is required")
        unsigned = {key: value for key, value in manifest.items() if key != "signature"}
        verifier._verify_ed25519(
            safe_path(public_key),
            base64.b64decode(signature["value"], validate=True),
            verifier._canonical(unsigned),
        )
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise DeploymentError("The demo file inventory is missing")
    actual = set()
    for path in payload.rglob("*"):
        safe_path(path)
        if path.is_file() and path != manifest_path:
            actual.add(path.relative_to(payload).as_posix())
    if actual != set(files):
        raise DeploymentError("Unlisted or missing demo distribution file")
    for name, expected in files.items():
        if (
            not isinstance(name, str)
            or "\\" in name
            or ":" in name
            or not isinstance(expected, str)
            or len(expected) != 64
        ):
            raise DeploymentError("Invalid demo artifact identity")
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name:
            raise DeploymentError("Unsafe demo distribution member")
        if digest(safe_path(payload / name)) != expected:
            raise DeploymentError("Demo distribution integrity check failed")
    archive_identity = manifest.get("product_archive_sha256")
    if (
        not isinstance(archive_identity, str)
        or len(archive_identity) != 64
        or archive_identity != files.get("payload/product.zip")
    ):
        raise DeploymentError("The admitted product archive identity is inconsistent")
    return manifest, verifier


def stage_distribution(payload, root, manifest, public_key, qualification):
    target = root / "distributions" / digest(payload / "demo-release.json")
    if not target.exists():
        target.mkdir(mode=0o700, parents=True)
        try:
            for name, expected in manifest["files"].items():
                source = safe_path(payload / name)
                private_copy(source, target / name, expected)
            private_write(target / "demo-release.json", (payload / "demo-release.json").read_bytes())
        except BaseException:
            shutil.rmtree(target)
            raise
    verify_distribution(target, public_key, qualification=qualification)
    # The private installation ancestor remains0700. Docker COPY preserves
    # these static source modes for its non-root runtime; credentials are
    # generated elsewhere and never enter this source-only directory.
    environment = target / "environment"
    if environment.is_dir():
        environment.chmod(0o755)
        for path in environment.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
    return target


def image_tools():
    spec = importlib.util.spec_from_file_location(
        "_demo_image_artifacts", Path(__file__).with_name("image_artifacts.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def update_compose_environment(root, values):
    path = root / "secrets/compose.env"
    lines = path.read_text().splitlines()
    raw = (
        "\n".join(
            line.partition("=")[0] + "=" + json.dumps(values[line.partition("=")[0]])
            if line.partition("=")[0] in values
            else line
            for line in lines
        )
        + "\n"
    )
    private_write(path, raw.encode())


@contextmanager
def instance_lock(root):
    import fcntl

    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = safe_path(root / ".deployment.lock")
    with path.open("a+") as lock:
        os.chmod(path, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DeploymentError("Another operation owns this demo installation") from None
        yield


def extract_python(archive, target):
    if (target / "bin/python3.11").is_file():
        return target / "bin/python3.11"
    temporary = Path(tempfile.mkdtemp(prefix=".python-", dir=target.parent))
    try:
        with tarfile.open(archive, "r:gz") as packed:
            members = packed.getmembers()
            if len({member.name for member in members}) != len(members):
                raise DeploymentError("Duplicate portable Python archive member")
            if sum(item.size for item in members) > 1_000_000_000:
                raise DeploymentError("Portable Python archive is too large")
            for member in members:
                path = PurePosixPath(member.name)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or "\\" in member.name
                    or path.as_posix() != member.name
                    or not (member.isfile() or member.isdir())
                ):
                    raise DeploymentError("Unsafe portable Python archive member")
                destination = temporary.joinpath(*path.parts)
                if member.isdir():
                    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
                else:
                    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with packed.extractfile(member) as source, destination.open("wb") as output:
                        shutil.copyfileobj(source, output)
                    destination.chmod(0o700 if member.mode & 0o111 else 0o600)
        if not (temporary / "bin/python3.11").is_file():
            raise DeploymentError("Portable CPython 3.11 is missing")
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return target / "bin/python3.11"


def clean_environment():
    allowed = ("PATH", "HOME", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR", "WSL_INTEROP", "WSL_DISTRO_NAME")
    return {
        **{key: os.environ[key] for key in allowed if key in os.environ},
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def process_identity(pid):
    try:
        path = Path("/proc") / str(pid)
        stat = (path / "stat").read_text().rpartition(")")[2].split()
        if stat[0] == "Z":
            return None
        return {
            "start_ticks": stat[19],
            "command_sha256": hashlib.sha256((path / "cmdline").read_bytes()).hexdigest(),
        }
    except (OSError, IndexError):
        return None


def launched_identity(process, command):
    """Admit our exec only after /proc exposes its final argument vector."""
    expected = hashlib.sha256(b"\0".join(os.fsencode(str(value)) for value in command) + b"\0").hexdigest()
    deadline = time.monotonic() + 5
    while process.poll() is None:
        identity = process_identity(process.pid)
        if isinstance(identity, dict) and identity.get("command_sha256") == expected:
            return identity
        if time.monotonic() >= deadline:
            # Popen still owns this unreaped child, independently of the
            # not-yet-admitted /proc identity. Never discover another PID.
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            break
        time.sleep(0.01)
    raise DeploymentError("The demo backend executable identity could not be admitted")


def health(url, version):
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = build_opener(ProxyHandler({}), NoRedirect())
    values = {}
    for path in ("/health/ready", "/api/v1/about", "/api/v1/status"):
        with opener.open(url + path, timeout=3) as response:
            raw = response.read(100_001)
            if response.status != 200 or len(raw) > 100_000:
                raise DeploymentError("The demo backend returned an invalid health response")
            values[path] = strict_json(raw)
    if (
        values["/health/ready"].get("status") != "ready"
        or values["/api/v1/about"].get("version") != version
        or values["/api/v1/status"].get("deployment_mode") != "private_local_demo"
    ):
        raise DeploymentError("The requested port does not serve this admitted demo product")
    return True


class DemoInstallation:
    def __init__(self, root):
        self.root = safe_path(root)
        marker = self.root / MARKER
        if not marker.is_file():
            raise DeploymentError("This directory is not an installed Data Explorer demo")
        self.state = strict_json(marker.read_bytes())
        if self.state.get("product") != "data-explorer-demo" or self.state.get("owner_uid") != os.getuid():
            raise DeploymentError("The demo belongs to another local owner")
        self.payload = safe_path(self.state["payload"])
        self.secret_path = self.root / "secrets/deployment.json"
        self.secrets = strict_json(self.secret_path.read_bytes())
        self.docker = self.state["docker_command"]

    def save(self):
        atomic_json(self.root / MARKER, self.state)

    def compose(self, *arguments, capture=False, timeout=300):
        command = [
            *self.docker,
            "compose",
            "--project-name",
            self.state["project"],
            "--project-directory",
            self.payload,
            "--env-file",
            self.root / "secrets/compose.env",
            "-f",
            self.payload / "compose.yaml",
            *arguments,
        ]
        return run(command, timeout=timeout, capture=capture, environment=clean_environment())

    def endpoint(self, service, port):
        value = self.compose("port", service, str(port), capture=True).splitlines()
        if len(value) != 1 or not value[0].startswith("127.0.0.1:"):
            raise DeploymentError("A demo service was not confined to loopback")
        number = int(value[0].rpartition(":")[2])
        return "127.0.0.1", number

    def operator(self, path="/operator/status", *, method="GET"):
        host, port = self.endpoint("etl", 8787)
        request = Request(
            f"http://{host}:{port}" + path,
            method=method,
            headers={"Authorization": "Bearer " + self.secrets["operator_token"]},
        )
        with build_opener(ProxyHandler({})).open(request, timeout=30) as response:
            raw = response.read(4_000_001)
        if len(raw) > 4_000_000:
            raise DeploymentError("The pipeline status response is too large")
        return strict_json(raw)

    def verify_pipeline_head(self, status):
        if not isinstance(status, dict) or status.get("cycle") != 20 or status.get("status") != "ready":
            raise DeploymentError("The fixed twenty-cycle delivery is incomplete")
        try:
            receipt = self.operator("/operator/metadata/head")
            checked = datetime.fromisoformat(receipt["head_checked_at"])
            expires = datetime.fromisoformat(receipt["expires_at"])
            now = datetime.now(timezone.utc)
            if (
                checked.tzinfo is None
                or expires.tzinfo is None
                or not -60 <= (now - checked).total_seconds() <= 900
                or not now < expires
            ):
                raise ValueError("The source head is not current")
            actual = digest(safe_path(self.root / "pipeline/exports/metadata.bundle.json"))
            if receipt.get("artifacts") != {"metadata.bundle.json": actual}:
                raise ValueError("The source head does not bind its delivered bytes")
        except (OSError, ValueError, KeyError, TypeError):
            raise DeploymentError(
                "The current SQL publication and metadata delivery could not be verified"
            ) from None
        return True

    def python(self):
        pointer = strict_json((self.root / "product/runtime/current.json").read_bytes())
        relative = PurePosixPath(pointer["python"])
        if relative.is_absolute() or ".." in relative.parts:
            raise DeploymentError("Unsafe installed runtime pointer")
        return self.root / "product/runtime" / relative

    def release(self):
        pointer = strict_json((self.root / "product/current-product.json").read_bytes())
        name = pointer["release"]
        if not isinstance(name, str) or Path(name).name != name:
            raise DeploymentError("Unsafe installed release pointer")
        return self.root / "product/releases" / name

    def config_root(self):
        return safe_path(self.state.get("config_root", self.root / "config"))

    def server_path(self):
        return safe_path(self.state.get("server_path", self.config_root() / "server.json"))

    def prepare_native_reuse(self, source, account_id):
        if any((self.config_root() / "state/business").glob("*")):
            raise DeploymentError(
                "Select native reuse before the first catalog initialization; existing knowledge was preserved"
            )
        raw = run(
            [
                self.python(),
                "-I",
                "-B",
                self.payload / "deployment/native_reuse.py",
                "--inspect",
                safe_path(source),
                account_id,
                WORKSPACE_ID,
            ],
            environment=clean_environment(),
            capture=True,
        )
        selected = strict_json(raw)
        oldroot = safe_path(Path(selected["native_workers_root"]).parent)
        config = oldroot / "deployments" / self.state["project"]
        server = oldroot / ("server-" + self.state["project"] + "-" + VERSION + ".json")
        if not self.state.get("native_reuse") and (config.exists() or server.exists()):
            raise DeploymentError("Native reuse destination already exists; nothing was overwritten")
        config.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state.update(
            config_root=str(config),
            server_path=str(server),
            native_reuse={"source": str(safe_path(source)), "account_id": account_id, "applied": False},
        )
        self.save()
        return {
            "status": "native_reuse_selected",
            "credentials_copied": False,
            "server_config": str(server),
            "product_state": str(config / "state/product"),
        }

    def native_template_profiles(self):
        template = self.payload / "payload/native/providers.json"
        if not template.is_file():
            return {}
        config = self.config_root()
        value = strict_json(safe_path(template).read_bytes())
        profiles = value["profiles"]
        native = config / "native"
        for source in template.parent.iterdir():
            if source.name == "providers.json":
                continue
            target = native / source.name
            private_write(target, safe_path(source).read_bytes())
            if source.name == "codex":
                target.chmod(0o700)
        for profile in profiles.values():
            for key in ("executable", "catalog", "qualification"):
                name = profile[key]
                if not isinstance(name, str) or Path(name).name != name:
                    raise DeploymentError("Unsafe native template artifact")
                profile[key] = str(native / name)
        return profiles

    def configure_product(self):
        config = self.config_root()
        config.mkdir(mode=0o700, parents=True, exist_ok=True)
        business = config / "business_docs"
        business.mkdir(mode=0o700, parents=True, exist_ok=True)
        documents = business / "documents"
        documents.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name in ("glossaire-achats.md", "identites-et-historisation.md", "devises-et-rapprochements.md"):
            source = self.payload / "deployment/business_documents" / name
            if source.is_file():
                destination = documents / name
                if not destination.exists():
                    private_write(destination, safe_path(source).read_bytes())
        for name in PUBLIC_EXPORTS:
            source = safe_path(self.root / "pipeline/exports" / name)
            if not source.is_file():
                raise DeploymentError("The complete public metadata delivery is missing")
            private_write(business / name, source.read_bytes())
        readers = {}
        declarations = []
        for alias, schema in SQL_SOURCES.items():
            host, port = self.endpoint(alias + "-db", 5432)
            variable = "DX_" + alias.upper() + "_READER_DSN"
            readers[variable] = (
                f"postgresql://dx_reader:{self.secrets[alias + '_reader_password']}@{host}:{port}/{alias}"
            )
            declarations.append(
                f'[sources.{alias}]\ndriver="postgres"\nlocation="{variable}"\nschema="{schema}"\n'
                + 'schemas="accessible"\ntemporal_timezone="UTC"\ninclude_view_sql=true\n'
            )
        private_write(self.root / "secrets/readers.json", json.dumps(readers).encode())
        harness = (
            '[harness]\nname="Groupe Alizé — Achats"\nstate="state/business"\n'
            'compatibility=true\nbootstrap_catalog=false\ngrants=["read","legacy","legacy.write","data.write"]\n'
            '[harness.authorization]\nmode="required"\n'
            'technical_capabilities=["legacy.etl_refresh_snapshot","legacy.km_healthcheck","legacy.usage_refresh_cache"]\n\n'
            + "\n".join(declarations)
            + '\n[sources.etl]\ndriver="composite"\nlocation="business_docs/metadata.bundle.json"\n'
        )
        private_write(config / "harness.toml", harness.encode())
        providers = config / "providers.json"
        if not providers.exists():
            profiles = {}
            template = self.payload / "payload/native/providers.json"
            if template.is_file() and not self.state.get("native_reuse"):
                profiles = self.native_template_profiles()
            atomic_json(
                providers,
                {
                    "schema_version": 1,
                    "profiles": profiles,
                    "accounts": [],
                    "workers_root": str(config / "state/native-workers"),
                },
            )
        server = {
            "state": str(config / "state/product"),
            "host": "127.0.0.1",
            "port": self.state["port"],
            "allowed_hosts": ["localhost", "127.0.0.1"],
            "allowed_origins": [self.state["backend_url"]],
            "issuer": "https://private-local-demo.invalid",
            "authentication_mode": "local",
            "provider_config": str(providers),
            "static_root": str(self.release() / "web"),
            "catalog_refresh": {
                "interval_seconds": 60,
                "policies": [
                    {
                        "workspace_id": WORKSPACE_ID,
                        "connector": alias,
                        "interval_seconds": 600,
                        "max_duration_seconds": 120,
                        "max_age_seconds": 900,
                        **(
                            {
                                "delivery_contract": "current_delivery",
                                "delivery_location": str(self.root / "pipeline/exports/metadata.bundle.json"),
                                "delivery_receipt": str(self.root / "pipeline/exports/metadata.receipt.json"),
                            }
                            if alias == "etl"
                            else {"delivery_contract": "live_observation"}
                        ),
                    }
                    for alias in ("bronze", "silver", "gold", "etl")
                ],
            },
            "workspaces": [
                {
                    "id": WORKSPACE_ID,
                    "label": COMPANY,
                    "config_path": str(config / "harness.toml"),
                    "exposed_root": str(business),
                    "documents_root": str(documents),
                    "conversation_files_root": str(config / "state/conversation-files"),
                    "groups": ["demo-users"],
                    "capabilities": ["read", "legacy", "legacy.write"],
                    "sources": ["bronze", "silver", "gold", "etl"],
                    "profile": "business-remote",
                    "policy_version": "1",
                }
            ],
        }
        atomic_json(self.server_path(), server)
        atomic_json(
            self.root / "config/desktop-profile.json",
            {
                "server_url": self.state["backend_url"],
                "external_link_origins": [
                    "https://auth.openai.com",
                    "https://chatgpt.com",
                    "https://auth0.openai.com",
                ],
            },
        )

    def product_environment(self):
        values = strict_json((self.root / "secrets/readers.json").read_bytes())
        if set(values) != {"DX_" + name.upper() + "_READER_DSN" for name in SQL_SOURCES}:
            raise DeploymentError("Unexpected source credential scope")
        return {**clean_environment(), **values}

    def catalog_status(self, *, timeout=10, require_backend=True):
        try:
            result = strict_json(run([
                self.python(), "-I", "-B", Path(__file__).with_name("catalog_readiness.py"), self.root,
                *([] if require_backend else ["--prestart"]),
            ], environment=self.product_environment(), timeout=timeout, capture=True))
            if (not isinstance(result, dict) or type(result.get("ready")) is not bool
                    or result.get("total_sources") != 4 or type(result.get("fresh_sources")) is not int
                    or not 0 <= result["fresh_sources"] <= 4
                    or result["ready"] != (result["fresh_sources"] == 4)
                    or not isinstance(result.get("sources"), dict)
                    or set(result.get("sources", {})) != {*SQL_SOURCES, "etl"}
                    or any(type(value) is not bool for value in result["sources"].values())
                    or sum(result["sources"].values()) != result["fresh_sources"]):
                raise ValueError("Invalid catalogue readiness response")
            return result
        except (OSError, ValueError, DeploymentError, subprocess.SubprocessError):
            return {"ready": False, "fresh_sources": 0, "total_sources": 4,
                    "reason": "catalog_evidence_unavailable"}

    def wait_catalog_ready(self, *, timeout=900):
        if not 0 < timeout <= 900:
            raise DeploymentError("Catalogue admission deadline must be within900 seconds")
        deadline = time.monotonic() + timeout
        previous = None
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DeploymentError("Catalogue admission timed out; inspect status.bsh; backend preserved")
            result = self.catalog_status(timeout=min(10, remaining))
            progress = result["fresh_sources"]
            if progress != previous:
                print(f"Catalogue admission: {progress}/4 sources current.", file=sys.stderr, flush=True)
                previous = progress
            if result["ready"]:
                return result
            time.sleep(min(5, max(0, deadline - time.monotonic())))

    def start_product(self):
        record = self.root / "backend-process.json"
        if record.is_file():
            previous = strict_json(record.read_bytes())
            if process_identity(previous["pid"]) == previous["identity"]:
                health(self.state["backend_url"], self.state["version"])
                self.wait_catalog_ready()
                return
            record.unlink()
        with socket.socket() as probe:
            # Match the server's bind semantics: a completed connection may
            # remain in TIME_WAIT after our owned backend has stopped. This
            # still refuses a live listener and never signals its process.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", self.state["port"]))
            except OSError:
                raise DeploymentError(
                    "The requested product port is already owned; no process was stopped"
                ) from None
        command = [
            self.python(),
            "-I",
            "-B",
            self.payload / "deployment/backend_runner.py",
            self.root,
            self.server_path(),
        ]
        process = subprocess.Popen(
            [str(part) for part in command],
            env=self.product_environment(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        identity = launched_identity(process, command)
        atomic_json(record, {"pid": process.pid, "identity": identity})
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if process.poll() is not None:
                record.unlink(missing_ok=True)
                raise DeploymentError(
                    "backend_start_failed; private operator diagnostic: "
                    + str(self.root / "diagnostics/backend.log")
                )
            try:
                transport_ready = health(self.state["backend_url"], self.state["version"])
            except (OSError, ValueError, DeploymentError):
                transport_ready = False
            if transport_ready:
                self.wait_catalog_ready()
                return
            time.sleep(0.2)
        self.stop_product()
        raise DeploymentError(
            "backend_readiness_timeout; private operator diagnostic: "
            + str(self.root / "diagnostics/backend.log")
        )

    def stop_product(self):
        path = self.root / "backend-process.json"
        if not path.is_file():
            return
        record = strict_json(path.read_bytes())
        if process_identity(record["pid"]) == record["identity"]:
            os.killpg(record["pid"], signal.SIGTERM)
            deadline = time.monotonic() + 15
            while process_identity(record["pid"]) == record["identity"] and time.monotonic() < deadline:
                time.sleep(0.1)
            if process_identity(record["pid"]) == record["identity"]:
                os.killpg(record["pid"], signal.SIGKILL)
        path.unlink(missing_ok=True)

    def prepare_product_identity(self):
        """Explicit install only: backup retained state, migrate, then seed once."""
        server=strict_json(self.server_path().read_bytes())
        product_state=safe_path(server['state'])
        existing=(product_state/'product.sqlite3').exists()
        command=[self.python(), "-I", "-B", "-m", "harness.product_cli"]
        environment=self.product_environment()
        operation={'status':'preparing','existing_product_state':existing}
        self.state['identity_upgrade']=operation
        self.save()
        try:
            if existing:
                backup=self.root/'backups'/('identity-upgrade-'+time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())+'-'+secrets.token_hex(3))
                operation['backup']=str(backup)
                self.save()
                run([*command,'backup','--config',self.server_path(),'--output',backup,'--quiescent'],
                    environment=environment,timeout=300)
                operation['status']='backed_up'
                self.save()
            run([*command,'migrate-state','--config',self.server_path()],environment=environment,timeout=300)
            operation['status']='migrated'
            self.save()
            run([*command,'bootstrap-demo-accounts','--config',self.server_path(),
                 '--quiescent','--confirm-private-demo'],environment=environment,timeout=180)
            operation['status']='ready'
            self.save()
        except BaseException:
            operation['status']='failed'
            self.save()
            raise

    def start(self, *, initialize=False):
        print("Starting the three isolated source databases.", file=sys.stderr, flush=True)
        run(
            [*self.docker, "version", "--format", "{{.Server.Version}}"],
            timeout=20,
            environment=clean_environment(),
        )
        if self.state.get("images"):
            module = image_tools()
            try:
                aliases = module.ensure_images(self.docker, self.payload, self.state["images"])
            except module.ImageArtifactError as error:
                raise DeploymentError(str(error)) from None
            update_compose_environment(
                self.root, {"DX_POSTGRES_IMAGE": aliases["postgres"], "DX_ETL_IMAGE": aliases["etl"]}
            )
        self.compose("config", "--quiet")
        self.compose(
            "up", "-d", "--wait", "--wait-timeout", "180", "bronze-db", "silver-db", "gold-db", timeout=240
        )
        if initialize and not self.state.get("images"):
            print("Building the reviewed pipeline image.", file=sys.stderr, flush=True)
            self.compose("build", "etl", timeout=1200)
        self.compose("up", "-d", "etl", timeout=180)
        deadline = time.monotonic() + 90
        while True:
            try:
                status = self.operator()
                break
            except (OSError, ValueError, DeploymentError):
                if time.monotonic() >= deadline:
                    raise DeploymentError("The private pipeline did not become ready") from None
                time.sleep(0.5)
        if initialize and not self.state.get("cycles_initialized"):
            print(
                "Computing twenty deterministic monthly cycles; this can take several minutes.",
                file=sys.stderr,
                flush=True,
            )
            self.compose("run", "--rm", "--no-deps", "etl", "run", "--cycles", "20", timeout=3600)
            status = self.operator()
        self.verify_pipeline_head(status)
        self.state["cycles_initialized"] = True
        self.save()
        record = self.root / "backend-process.json"
        if record.is_file():
            previous = strict_json(record.read_bytes())
            if process_identity(previous["pid"]) == previous["identity"]:
                health(self.state["backend_url"], self.state["version"])
                self.wait_catalog_ready()
                return self.status()
        self.configure_product()
        if initialize:
            self.prepare_product_identity()
        reuse = self.state.get("native_reuse")
        if reuse and not reuse.get("applied"):
            run(
                [
                    self.python(),
                    "-I",
                    "-B",
                    self.payload / "deployment/native_reuse.py",
                    reuse["source"],
                    reuse["account_id"],
                    self.server_path(),
                    self.config_root() / "providers.json",
                    WORKSPACE_ID,
                ],
                environment=clean_environment(),
                capture=True,
            )
            profiles = self.native_template_profiles()
            if profiles:
                provider_path = self.config_root() / "providers.json"
                value = strict_json(provider_path.read_bytes())
                value["profiles"].update(profiles)
                value.pop("frontend_catalog", None)
                atomic_json(provider_path, value)
            reuse["applied"] = True
            self.save()
        # Explicit installation/start authorizes collection of these local
        # generated sources, separately from merely importing product modules.
        if self.catalog_status(require_backend=False)["ready"]:
            print("Reusing the four current admitted source catalogs.", file=sys.stderr, flush=True)
        else:
            print("Admitting the four source catalogs before backend readiness.", file=sys.stderr, flush=True)
            run(
                [
                    self.python(), "-I", "-B", "-c",
                    "from pathlib import Path; from harness.product_admin import initialize_catalog; "
                    "import sys; initialize_catalog(Path(sys.argv[1]),sys.argv[2],confirm_source_access=True)",
                    self.server_path(), WORKSPACE_ID,
                ],
                environment=self.product_environment(), timeout=180,
            )
        self.start_product()
        self.state["phase"] = "running"
        self.save()
        return {
            "status": "running",
            "version": self.state["version"],
            "backend_url": self.state["backend_url"],
            "workspace": COMPANY,
            "workspace_id": WORKSPACE_ID,
            "visible_sources": ["bronze", "silver", "gold", "etl"],
            "pipeline_status": {
                key: status[key] for key in ("cycle", "status", "date", "period") if key in status
            },
        }

    def stop(self):
        self.stop_product()
        self.compose("stop", timeout=120)
        self.state["phase"] = "stopped"
        self.save()
        return {"status": "stopped", "data_volumes_preserved": True, "native_accounts_preserved": True}

    def status(self):
        backend = False
        try:
            backend = health(self.state["backend_url"], self.state["version"])
        except (OSError, ValueError, DeploymentError):
            pass
        pipeline = None
        pipeline_ready = False
        try:
            current = self.operator()
            pipeline = {
                key: current[key] for key in ("cycle", "status", "maximum_cycles", "period") if key in current
            }
            pipeline_ready = self.verify_pipeline_head(current)
        except (OSError, ValueError, DeploymentError, subprocess.SubprocessError):
            pass
        catalog = self.catalog_status()
        return {
            "status": "running"
            if backend and pipeline_ready and catalog["ready"]
            else "initializing_catalog"
            if backend and pipeline_ready
            else "stopped"
            if self.state.get("phase") == "stopped"
            else "unavailable",
            "version": self.state["version"],
            "backend_url": self.state["backend_url"],
            "project": self.state["project"],
            "phase": self.state.get("phase", "installed"),
            "product_ready": backend,
            "pipeline": pipeline,
            "pipeline_ready": pipeline_ready,
            "catalog_ready": catalog["ready"],
            "catalog": catalog,
            "cycles_initialized": self.state.get("cycles_initialized", False),
            "sources": ["bronze", "silver", "gold", "etl"],
            "server_config": str(self.server_path()),
            "product_state": str(self.config_root() / "state/product"),
            "business_state": str(self.config_root() / "state/business"),
            "shared_documents": str(self.config_root() / "business_docs/documents"),
            "native_reuse_applied": bool(self.state.get("native_reuse", {}).get("applied")),
        }

    def reset(self, *, apply=False):
        if not apply:
            return {
                "status": "confirmation_required",
                "scope": ["conversations", "knowledge", "relations"],
                "preserved": [
                    "three_source_databases",
                    "twenty_cycles",
                    "product_accounts_and_permissions",
                    "native_accounts",
                    "shared_documents",
                ],
            }
        self.stop_product()
        launcher = self.root / "product/runtime/bin/harness-product"
        subject = run(
            [
                self.python(),
                "-I",
                "-c",
                "from harness.product.demo import DEMO_ISSUER,demo_subject; from harness.product.auth import user_identifier; print(user_identifier(DEMO_ISSUER,demo_subject()))",
            ],
            environment=clean_environment(),
            capture=True,
        )
        backup = (
            self.root
            / "backups"
            / ("reset-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(3))
        )
        environment = {**self.product_environment(), "HARNESS_PRODUCT_BIN": str(launcher)}
        key = "demo-reset-" + secrets.token_hex(16)
        request_path = (
            self.root / "operations" / ("reset-" + hashlib.sha256(key.encode()).hexdigest() + ".json")
        )
        atomic_json(
            request_path,
            {
                "operation": "knowledge.reset",
                "config": str(self.server_path()),
                "workspace_id": WORKSPACE_ID,
                "operator_id": subject,
                "idempotency_key": key,
                "backup": str(backup),
                "scope": ["conversations", "knowledge", "relations"],
                "status": "requested",
            },
        )
        self.state["last_reset_request"] = str(request_path)
        self.state["phase"] = "maintenance"
        self.save()
        run(
            [
                "/bin/bash",
                self.release() / "reboot-harness.bsh",
                "--config",
                self.server_path(),
                "--workspace",
                WORKSPACE_ID,
                "--apply",
                "--operator",
                subject,
                "--key",
                key,
                "--backup",
                backup,
            ],
            environment=environment,
            timeout=120,
        )
        self.start_product()
        self.state["phase"] = "running"
        self.save()
        return {
            "status": "reset",
            "scope": ["conversations", "knowledge", "relations"],
            "pipeline_rebuilt": False,
            "product_accounts_preserved": True,
            "native_accounts_preserved": True,
            "shared_documents_preserved": True,
        }


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def create_instance(root, payload, docker, version, port):
    root = safe_path(root)
    existing = root / MARKER
    if existing.is_file():
        return DemoInstallation(root)
    if root == payload or root in payload.parents or payload in root.parents:
        raise DeploymentError("The mutable installation must be outside its distribution directory")
    if root.exists() and any(path.name != ".deployment.lock" for path in root.iterdir()):
        raise DeploymentError("The install directory is not empty or owned by this demo")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    root.chmod(0o700)
    identity = secrets.token_hex(8)
    state = {
        "schema_version": 1,
        "product": "data-explorer-demo",
        "version": version,
        "owner_uid": os.getuid(),
        "payload": str(payload),
        "project": "dx-demo-" + identity,
        "docker_command": docker,
        "port": port,
        "backend_url": f"http://127.0.0.1:{port}",
        "phase": "created",
    }
    values = {
        name: secrets.token_urlsafe(36)
        for name in (
            "source_token",
            "operator_token",
            "bronze_password",
            "silver_password",
            "gold_password",
            "bronze_reader_password",
            "silver_reader_password",
            "gold_reader_password",
        )
    }
    allocated = {port}
    for name in ("bronze", "silver", "gold", "etl"):
        selected = free_port()
        while selected in allocated:
            selected = free_port()
        values[name + "_port"] = selected
        allocated.add(selected)
    for folder in ("secrets", "pipeline/control", "pipeline/exports", "config", "backups", "cache"):
        (root / folder).mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_json(root / "secrets/deployment.json", values)
    environment = {
        "DX_POSTGRES_IMAGE": POSTGRES_IMAGE,
        "DX_ETL_IMAGE": "data-explorer-environment:" + identity,
        "DX_ENVIRONMENT_DIR": str(payload / "environment"),
        "DX_PIPELINE_STATE_DIR": str(root / "pipeline/control"),
        "DX_EXPORTS_DIR": str(root / "pipeline/exports"),
        "DX_UID": str(os.getuid()),
        "DX_GID": str(os.getgid()),
    }
    for alias in SQL_SOURCES:
        prefix = "DX_" + alias.upper()
        environment[prefix + "_PASSWORD"] = values[alias + "_password"]
        environment[prefix + "_READER_PASSWORD"] = values[alias + "_reader_password"]
        environment[prefix + "_PORT"] = str(values[alias + "_port"])
        environment[prefix + "_OWNER_DSN"] = (
            f"postgresql://dx_owner:{values[alias + '_password']}@{alias}-db:5432/{alias}"
        )
        environment[prefix + "_INTERNAL_READER_DSN"] = (
            f"postgresql://dx_reader:{values[alias + '_reader_password']}@{alias}-db:5432/{alias}"
        )
    environment.update(
        DX_ETL_PORT=str(values["etl_port"]),
        DX_SOURCE_TOKEN=values["source_token"],
        DX_OPERATOR_TOKEN=values["operator_token"],
    )
    raw = "".join(key + "=" + json.dumps(value) + "\n" for key, value in environment.items())
    private_write(root / "secrets/compose.env", raw.encode())
    atomic_json(existing, state)
    return DemoInstallation(root)


def install(args):
    payload = safe_path(args.payload)
    manifest, verifier = verify_distribution(payload, args.public_key, qualification=args.qualification)
    print(
        "Distribution integrity verified; installing the private offline product runtime.",
        file=sys.stderr,
        flush=True,
    )
    root = safe_path(args.root)
    docker = strict_json(args.docker_command)
    if (
        not isinstance(docker, list)
        or not docker
        or any(not isinstance(item, str) or not item for item in docker)
    ):
        raise DeploymentError("Docker command must be a nonempty JSON argv list")
    run([*docker, "version", "--format", "{{.Server.Version}}"], timeout=20, environment=clean_environment())
    if (
        root.exists()
        and not (root / MARKER).is_file()
        and any(path.name != ".deployment.lock" for path in root.iterdir())
    ):
        raise DeploymentError("The install directory is not empty or owned by this demo")
    with instance_lock(root):
        instance = create_instance(root, payload, docker, manifest["version"], args.port)
        payload = stage_distribution(payload, root, manifest, args.public_key, args.qualification)
        instance.payload = payload
        instance.state["payload"] = str(payload)
        instance.state["qualification"] = args.qualification
        instance.state["images"] = manifest.get("images", {})
        if instance.state["images"]:
            module = image_tools()
            try:
                aliases = module.ensure_images(instance.docker, payload, instance.state["images"])
            except module.ImageArtifactError as error:
                raise DeploymentError(str(error)) from None
            update_compose_environment(
                root, {"DX_POSTGRES_IMAGE": aliases["postgres"], "DX_ETL_IMAGE": aliases["etl"]}
            )
        if args.public_key:
            private_write(root / "trust/publisher.pem", safe_path(args.public_key).read_bytes())
        instance.save()
        envfile = root / "secrets/compose.env"
        lines = envfile.read_text().splitlines()
        private_write(
            envfile,
            (
                "\n".join(
                    "DX_ENVIRONMENT_DIR=" + json.dumps(str(payload / "environment"))
                    if line.startswith("DX_ENVIRONMENT_DIR=")
                    else line
                    for line in lines
                )
                + "\n"
            ).encode(),
        )
        for name in ("start", "stop", "status", "health", "rollback", "reset-conversations"):
            launcher = root / (name + ".bsh")
            private_write(
                launcher,
                (
                    "#!/usr/bin/env bash\nset -euo pipefail\nexec "
                    + __import__("shlex").quote(str(root / "python/bin/python3.11"))
                    + " "
                    + __import__("shlex").quote(str(payload / "install.py"))
                    + " "
                    + ("reset" if name == "reset-conversations" else name)
                    + " --root "
                    + __import__("shlex").quote(str(root))
                    + ' "$@"\n'
                ).encode(),
            )
            launcher.chmod(0o700)
        python_dir = root / "python"
        python = extract_python(payload / "payload/python.tar.gz", python_dir)
        if Path(sys.base_prefix).resolve() != python_dir.resolve():
            # Locks are non-inheritable, so the admitted interpreter can take
            # ownership itself. No global Python or existing user environment changes.
            os.execve(
                str(python),
                [str(python), "-I", str(payload / "install.py"), *sys.argv[1:]],
                clean_environment(),
            )
        # Product admission happens before any pipeline/source service starts.
        admitted = root / "cache" / ("product-" + manifest["product_archive_sha256"])
        if not admitted.exists():
            bundle = verifier.extract_product_archive(payload / "payload/product.zip", admitted)
        else:
            bundle = (
                admitted
                if (admitted / "product-release.json").is_file()
                else next(path for path in admitted.iterdir() if (path / "product-release.json").is_file())
            )
        product = verifier.verify_bundle(bundle, args.public_key, qualification=args.qualification)
        if product["version"] != VERSION:
            raise DeploymentError("The demo requires the exact admitted product version")
        instance.stop_product()
        before = {
            name: strict_json((root / name).read_bytes())
            for name in ("product/current-product.json", "product/runtime/current.json")
            if (root / name).is_file()
        }
        command = [
            python,
            bundle / "install_server.py",
            "--bundle",
            bundle,
            "--prefix",
            root / "product",
            "--workspace",
            root / "config",
            "--state-schema",
            str(product["state_schema"]),
            "--offline",
        ]
        if args.qualification:
            command.append("--qualification")
        if args.public_key:
            command.extend(["--public-key", safe_path(args.public_key)])
        run(command, timeout=1200, environment=clean_environment())
        if before and any(strict_json((root / name).read_bytes()) != old for name, old in before.items()):
            instance.state["previous_pointers"] = before
        instance.state.update(
            payload=str(payload),
            version=product["version"],
            phase="installed",
            archive_sha256=manifest["product_archive_sha256"],
        )
        instance.save()
        if args.source_providers or args.account_id:
            if not args.apply or not args.source_providers or not args.account_id:
                raise DeploymentError("Native reuse requires --apply and the exact source/account")
            instance.prepare_native_reuse(args.source_providers, args.account_id)
        result = instance.start(initialize=True)
        result.update(
            native_credentials_imported=False,
            native_account_reused=bool(instance.state.get("native_reuse", {}).get("applied")),
            native_next_step=(
                "Existing native account binding preserved; verify it in the console"
                if instance.state.get("native_reuse", {}).get("applied")
                else "Connect the native account through its official provider flow"
            ),
        )
        return result


def rollback(instance):
    previous = instance.state.get("previous_pointers")
    if not previous or set(previous) != {"product/current-product.json", "product/runtime/current.json"}:
        raise DeploymentError("No previous admitted runtime is available for this demo")
    candidate = previous["product/current-product.json"]
    name = candidate.get("release")
    if not isinstance(name, str) or Path(name).name != name:
        raise DeploymentError("Invalid prior release pointer")
    verifier = load_verifier()
    public_key = instance.root / "trust/publisher.pem"
    manifest = verifier.verify_bundle(
        safe_path(instance.root / "product/releases" / name),
        public_key if public_key.is_file() else None,
        qualification=instance.state.get("qualification", False),
    )
    if manifest["state_schema"] != candidate.get("state_schema"):
        raise DeploymentError("Rollback requires the compatible admitted state schema")
    runtime = PurePosixPath(previous["product/runtime/current.json"]["python"])
    if (
        runtime.is_absolute()
        or ".." in runtime.parts
        or not (instance.root / "product/runtime" / runtime).is_file()
    ):
        raise DeploymentError("The prior runtime is unavailable")
    # The public state_schema remains v1 across additive Alembic revisions.
    # Compare the actual persisted revision before stopping the working server.
    candidate_python=instance.root/'product/runtime'/runtime
    candidate_head=run([str(candidate_python),'-I','-B','-c',
        'from harness.persistence.revisions import HEAD; print(HEAD)'],
        environment=instance.product_environment(),timeout=30,capture=True).strip()
    server=strict_json(instance.server_path().read_bytes())
    database=safe_path(Path(server['state'])/'product.sqlite3')
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as db:
        row=db.execute('SELECT version_num FROM alembic_version').fetchone()
    if row is None or row[0]!=candidate_head:
        raise DeploymentError('Rollback runtime is incompatible with the persisted Alembic revision; '
                              'restore the verified pre-upgrade backup with its matching runtime')
    instance.stop_product()
    for name, value in previous.items():
        atomic_json(instance.root / name, value)
    instance.state["phase"] = "rolled_back"
    instance.state["version"] = manifest["version"]
    instance.save()
    instance.configure_product()
    instance.start_product()
    return {"status": "rolled_back", "source_databases_preserved": True, "native_accounts_preserved": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=("install", "start", "stop", "status", "health", "ready", "reset", "rollback", "reuse-native"),
    )
    parser.add_argument("--root", type=Path, default=Path.home() / ".local/share/data-explorer-demo")
    parser.add_argument("--payload", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--public-key", type=Path)
    parser.add_argument("--qualification", action="store_true")
    parser.add_argument("--port", type=int, default=8799)
    parser.add_argument("--docker-command", default='["docker"]')
    parser.add_argument(
        "--apply", action="store_true", help="Confirm reset of conversations, annotations and relations only"
    )
    parser.add_argument("--source-providers", type=Path)
    parser.add_argument("--account-id")
    parser.add_argument("--ready-timeout", type=float, default=900)
    args = parser.parse_args(argv)
    try:
        if os.name == "nt" or not sys.platform.startswith("linux"):
            raise DeploymentError("Run this installation inside the selected WSL2 Linux distribution")
        if not 1024 <= args.port <= 65535:
            raise DeploymentError("The product port must be an unprivileged valid TCP port")
        if args.command == "install":
            result = install(args)
        elif args.command in {"status", "health", "ready"}:
            # Read-only admission must remain observable while an installer
            # owns the mutation lock and waits for the natural scheduler.
            instance = DemoInstallation(args.root)
            if args.command == "ready":
                instance.wait_catalog_ready(timeout=args.ready_timeout)
            result = instance.status()
            if args.command in {"health", "ready"} and not (
                    result["product_ready"] and result.get("pipeline_ready") and result.get("catalog_ready")):
                raise DeploymentError("The installed product catalogue is not yet admitted")
        else:
            instance = DemoInstallation(args.root)
            with instance_lock(instance.root):
                if args.command == "start":
                    result = instance.start()
                elif args.command == "stop":
                    result = instance.stop()
                elif args.command == "reset":
                    result = instance.reset(apply=args.apply)
                elif args.command == "rollback":
                    result = rollback(instance)
                elif args.command == "reuse-native":
                    if not args.apply or not args.source_providers or not args.account_id:
                        raise DeploymentError(
                            "Reuse requires --apply, --source-providers and the exact --account-id"
                        )
                    result = instance.prepare_native_reuse(args.source_providers, args.account_id)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (DeploymentError, OSError, ValueError, subprocess.SubprocessError) as error:
        # No raw subprocess output, paths containing secrets or credential values.
        message = str(error) if isinstance(error, DeploymentError) else type(error).__name__
        print("Demo operation failed: " + message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
