"""Explicit, content-addressed Docker image admission for the standalone operator bundle."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile

POSTGRES = "postgres@sha256:e8a07d2c7579b038938cdba6c539e580e5001caf9ea203d397b5cc83e76bd938"
MIN_ENGINE = (29, 0)
MIN_COMPOSE = (2, 40)


class ImageArtifactError(ValueError):
    pass


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def docker(command, *arguments, capture=False, optional=False):
    result = subprocess.run(
        [*command, *map(str, arguments)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=1200,
    )
    if result.returncode:
        if optional and result.returncode == 1:
            expected = str(arguments[-1])
            message = result.stderr.decode("utf-8", errors="replace").strip()
            if message in {
                "Error response from daemon: No such image: " + expected,
                "Error: No such image: " + expected,
            }:
                return None
        raise ImageArtifactError("A Docker image admission operation failed")
    return result.stdout.decode().strip() if capture else None


def version(value):
    match = re.match(r"^v?(\d+)\.(\d+)", value)
    if not match:
        raise ImageArtifactError("The Docker component version could not be determined")
    return tuple(map(int, match.groups()))


def require_platform(command):
    machine = os.uname().machine.lower()
    if machine not in {"x86_64", "amd64"}:
        raise ImageArtifactError("This distribution requires x86-64 WSL2 Linux; ARM hosts are not qualified")
    value = docker(
        command, "info", "--format", "{{.OSType}}|{{.Architecture}}|{{.ServerVersion}}", capture=True
    )
    parts = value.split("|")
    if len(parts) != 3 or parts[0] != "linux" or parts[1] not in {"x86_64", "amd64"}:
        raise ImageArtifactError("The admitted images require a Linux amd64 Docker engine")
    if version(parts[2]) < MIN_ENGINE:
        raise ImageArtifactError("This image archive requires Docker Engine29 or newer")
    compose = docker(command, "compose", "version", "--short", capture=True)
    if version(compose) < MIN_COMPOSE:
        raise ImageArtifactError("This distribution requires Docker Compose2.40 or newer")
    return {"os": "linux", "architecture": "amd64", "engine": parts[2], "compose": compose}


def inspect(command, reference, *, optional=False):
    raw = docker(command, "image", "inspect", reference, capture=True, optional=optional)
    if raw is None:
        return None
    values = json.loads(raw)
    if not isinstance(values, list) or len(values) != 1:
        raise ImageArtifactError("Ambiguous Docker image identity")
    value = values[0]
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", value.get("Id", "")):
        raise ImageArtifactError("Invalid Docker image ID")
    if value.get("Os") != "linux" or value.get("Architecture") != "amd64":
        raise ImageArtifactError("Only the qualified Linux amd64 images may be delivered")
    return value


def archive_contract(path, descriptor):
    """Inspect Docker's compatibility manifest without extracting any layer."""
    if sha(path) != descriptor["sha256"]:
        raise ImageArtifactError("The Docker image archive hash changed")
    with tarfile.open(path, "r:") as packed:
        members = packed.getmembers()
        if len({entry.name for entry in members}) != len(members):
            raise ImageArtifactError("Duplicate Docker archive member")
        for entry in members:
            name = PurePosixPath(entry.name)
            if (
                name.is_absolute()
                or ".." in name.parts
                or "\\" in entry.name
                or not (entry.isfile() or entry.isdir())
            ):
                raise ImageArtifactError("Unsafe Docker archive member")
        member = packed.getmember("manifest.json")
        if not member.isfile() or member.size > 65536:
            raise ImageArtifactError("Invalid Docker save manifest")
        value = json.load(packed.extractfile(member))
        if (
            not isinstance(value, list)
            or len(value) != 1
            or value[0].get("RepoTags") != [descriptor["reference"]]
        ):
            raise ImageArtifactError("Only the declared private Docker image alias may be loaded")
        name = value[0].get("Config", "")
        relative = PurePosixPath(name)
        if not name or relative.is_absolute() or ".." in relative.parts or "\\" in name:
            raise ImageArtifactError("Invalid image configuration path")
        configuration = packed.getmember(name)
        if not configuration.isfile() or configuration.size > 4_000_000:
            raise ImageArtifactError("Invalid image configuration artifact")
        data = packed.extractfile(configuration).read()
        config_id = "sha256:" + hashlib.sha256(data).hexdigest()
        config = json.loads(data)
        if config.get("architecture") != "amd64" or config.get("os") != "linux":
            raise ImageArtifactError("The saved image configuration has an incompatible platform")
        if config_id != descriptor["id"] or "index.json" in packed.getnames():
            if "index.json" not in packed.getnames():
                raise ImageArtifactError("Docker image ID does not match its signed archive")
            if "oci-layout" not in packed.getnames():
                raise ImageArtifactError("An OCI archive requires its explicit layout marker")
            layout = packed.getmember("oci-layout")
            if (
                not layout.isfile()
                or layout.size > 4096
                or json.load(packed.extractfile(layout)) != {"imageLayoutVersion": "1.0.0"}
            ):
                raise ImageArtifactError("Unsupported OCI image layout")
            # Containerd image stores identify an OCI index, rather than its
            # selected config. Bind that exact root and the selected amd64 node.
            index_member = packed.getmember("index.json")
            if not index_member.isfile() or index_member.size > 65536:
                raise ImageArtifactError("Invalid OCI archive index")
            index = json.load(packed.extractfile(index_member))
            roots = index.get("manifests", [])
            if len(roots) != 1 or roots[0].get("digest") != descriptor["id"]:
                raise ImageArtifactError("Docker image ID does not match its signed archive")
            annotations = roots[0].get("annotations", {})
            allowed = {descriptor["reference"], "docker.io/library/" + descriptor["reference"]}
            if annotations.get("io.containerd.image.name") not in allowed or annotations.get(
                "org.opencontainers.image.ref.name"
            ) not in allowed | {descriptor["reference"].rpartition(":")[2]}:
                raise ImageArtifactError("Unapproved OCI image alias")
            visited = set()

            def reaches_config(identity):
                if (
                    identity in visited
                    or len(visited) >= 16
                    or not re.fullmatch(r"sha256:[0-9a-f]{64}", identity)
                ):
                    raise ImageArtifactError("Invalid OCI image graph")
                visited.add(identity)
                entry = packed.getmember("blobs/sha256/" + identity.partition(":")[2])
                if not entry.isfile() or entry.size > 4_000_000:
                    raise ImageArtifactError("Invalid OCI image metadata")
                raw = packed.extractfile(entry).read()
                if "sha256:" + hashlib.sha256(raw).hexdigest() != identity:
                    raise ImageArtifactError("OCI image metadata hash mismatch")
                node = json.loads(raw)
                if "config" in node:
                    return node["config"].get("digest") == config_id
                candidates = [
                    child
                    for child in node.get("manifests", [])
                    if child.get("platform", {}).get("os") == "linux"
                    and child.get("platform", {}).get("architecture") == "amd64"
                ]
                return len(candidates) == 1 and reaches_config(candidates[0]["digest"])

            if not reaches_config(descriptor["id"]):
                raise ImageArtifactError("The OCI root does not bind the saved amd64 configuration")


def save_images(command, etl_reference, destination, environment_sources):
    platform = require_platform(command)
    destination = Path(destination)
    destination.mkdir(parents=True)
    descriptors = {}
    for kind, reference in (("postgres", POSTGRES), ("etl", etl_reference)):
        value = inspect(command, reference)
        entries = value.get("Config", {}).get("Env", [])
        allowed_env = (
            {"PATH", "GOSU_VERSION", "LANG", "PG_MAJOR", "PG_VERSION", "PGDATA"}
            if kind == "postgres"
            else {
                "PATH",
                "LANG",
                "GPG_KEY",
                "PYTHON_VERSION",
                "PYTHON_SHA256",
                "PYTHONDONTWRITEBYTECODE",
                "PYTHONUNBUFFERED",
                "DBT_SEND_ANONYMOUS_USAGE_STATS",
                "DO_NOT_TRACK",
            }
        )
        keys = [entry.partition("=")[0] for entry in entries]
        if len(keys) != len(set(keys)) or set(keys) != allowed_env:
            raise ImageArtifactError("Only the pinned public base image environment is allowed")
        if any(
            entry.partition("=")[0].startswith(("DEMO_", "DX_"))
            or entry.partition("=")[0]
            in {"PGPASSWORD", "POSTGRES_PASSWORD", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
            for entry in entries
        ):
            raise ImageArtifactError("Runtime credentials must never be baked into a delivered image")
        if kind == "etl":
            config = value.get("Config", {})
            if (
                config.get("WorkingDir") != "/app"
                or config.get("Entrypoint") != ["python", "-m", "demo_environment"]
                or config.get("Cmd") != ["serve", "--host", "0.0.0.0", "--port", "8787"]
            ):
                raise ImageArtifactError("Unexpected pipeline image execution contract")
            if value.get("Config", {}).get("Volumes"):
                raise ImageArtifactError("The pipeline image must not declare an implicit state volume")
            # A stopped inspection container never runs the generator or any source.
            container = docker(command, "create", "--entrypoint", "/bin/true", value["Id"], capture=True)
            import tempfile

            try:
                with tempfile.TemporaryFile() as stream:
                    result = subprocess.run(
                        [*command, "cp", container + ":/app", "-"],
                        stdin=subprocess.DEVNULL,
                        stdout=stream,
                        stderr=subprocess.PIPE,
                        timeout=1200,
                    )
                    if result.returncode:
                        raise ImageArtifactError("Pipeline image source inspection failed")
                    stream.seek(0)
                    with tarfile.open(fileobj=stream, mode="r:") as packed:
                        found = {}
                        for entry in packed.getmembers():
                            name = PurePosixPath(entry.name)
                            if name.is_absolute() or ".." in name.parts:
                                raise ImageArtifactError("Unsafe pipeline image source path")
                            if entry.issym() or entry.islnk():
                                raise ImageArtifactError("Pipeline source aliases are forbidden")
                            if entry.isfile():
                                if name.suffix in {
                                    ".sqlite",
                                    ".sqlite3",
                                    ".db",
                                    ".pem",
                                    ".key",
                                } or name.name in {
                                    ".env",
                                    "auth.json",
                                    "credentials.json",
                                    "metadata.bundle.json",
                                }:
                                    raise ImageArtifactError(
                                        "Private runtime state was found in the pipeline image"
                                    )
                                relative = "/".join(name.parts[1:])
                                if relative in environment_sources:
                                    if relative in found:
                                        raise ImageArtifactError("Duplicate pipeline source member")
                                    found[relative] = hashlib.file_digest(
                                        packed.extractfile(entry), "sha256"
                                    ).hexdigest()
                        for name, source in environment_sources.items():
                            if name != "Dockerfile" and found.get(name) != sha(source):
                                raise ImageArtifactError(
                                    "The pipeline image does not contain the exact delivered source code"
                                )
            finally:
                docker(command, "rm", container)
        alias = "data-explorer-demo-" + kind + ":" + value["Id"].partition(":")[2]
        existing = inspect(command, alias, optional=True)
        if existing is not None and existing["Id"] != value["Id"]:
            raise ImageArtifactError("An existing private Docker alias has another image identity")
        if existing is None:
            docker(command, "tag", value["Id"], alias)
        archive = destination / (kind + ".tar")
        with archive.open("wb") as stream:
            result = subprocess.run(
                [*command, "save", alias],
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.PIPE,
                timeout=1200,
            )
            if result.returncode:
                raise ImageArtifactError("Docker image export failed")
        descriptor = {
            "id": value["Id"],
            "reference": alias,
            "archive": "payload/images/" + archive.name,
            "sha256": sha(archive),
            "os": "linux",
            "architecture": "amd64",
        }
        archive_contract(archive, descriptor)
        descriptors[kind] = descriptor
    return {"platform": platform, "images": descriptors}


def ensure_images(command, payload, descriptors):
    require_platform(command)
    if set(descriptors) != {"postgres", "etl"}:
        raise ImageArtifactError("Both fixed source images must be declared")
    aliases = {}
    pending = []
    for kind in ("postgres", "etl"):
        value = descriptors[kind]
        if (
            not isinstance(value, dict)
            or set(value) != {"id", "reference", "archive", "sha256", "os", "architecture"}
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", value.get("id", ""))
            or not re.fullmatch(r"[0-9a-f]{64}", value.get("sha256", ""))
            or value.get("os") != "linux"
            or value.get("architecture") != "amd64"
        ):
            raise ImageArtifactError("Invalid admitted image descriptor")
        expected = "data-explorer-demo-" + kind + ":" + value["id"].partition(":")[2]
        if value["reference"] != expected:
            raise ImageArtifactError("Unapproved Docker image alias")
        existing = inspect(command, expected, optional=True)
        if existing is not None and existing["Id"] != value["id"]:
            raise ImageArtifactError("An existing private Docker alias must not be overwritten")
        if existing is None:
            name = value["archive"]
            if name != "payload/images/" + kind + ".tar":
                raise ImageArtifactError("Only the two fixed image archives may be loaded")
            relative = PurePosixPath(name)
            if (
                relative.is_absolute()
                or ".." in relative.parts
                or relative.parts[:2] != ("payload", "images")
            ):
                raise ImageArtifactError("Unsafe Docker image archive path")
            path = Path(payload) / relative
            if path.is_symlink():
                raise ImageArtifactError("Image archive aliases are forbidden")
            archive_contract(path, value)
            pending.append((path, expected, value["id"]))
        aliases[kind] = expected
    # No load/tag side effect until both descriptors, collisions and archives
    # have passed their independent admission checks.
    for path, expected, identity in pending:
        docker(command, "load", "--input", path)
        if inspect(command, expected)["Id"] != identity:
            raise ImageArtifactError("Loaded image identity is not the admitted image")
    return aliases
