#!/usr/bin/env python3
"""Compose core, frontend, installers, notices and a publisher-signed inventory."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from harness.product_release import digest, product_manifest, sign_manifest, verify_bundle
from harness.product.documentation import BUNDLE_README, DOCUMENTATION_FILES


_QUALIFICATION_REPORTS = (
    "checks.json",
    "adversarial.json",
    "connectors.json",
    "installation.json",
    "frontend.json",
    "native.json",
    "postgres.json",
)
_CONNECTOR_FILES = ("README.md", "trusted_backend.py")
_INSTALLER_FILES = ("install_server.py", "install-server.sh", "reboot-harness.bsh")
_GATEWAY_FILES = (
    "install_gateway.py",
    "requirements.in",
    "requirements-litellm.txt",
    "manifest.json",
    "data-harness-gateway.service.example",
)
_DEPLOYMENT_FILES = ("Dockerfile", "compose.example.yaml", "prepare_context.py", "healthcheck.py")
_PRODUCT_DOCS = DOCUMENTATION_FILES
_SECRET_FIELDS = frozenset(
    (
        "password",
        "passwd",
        "apikey",
        "authorization",
        "accesstoken",
        "refreshtoken",
        "clientsecret",
        "bearertoken",
        "sessioncookie",
        "token",
        "secret",
        "dsn",
        "credentials",
        "cookie",
        "oauthtoken",
        "privatekey",
        "signingkey",
        "idtoken",
    )
)


def _regular_source(path: Path) -> bool:
    if not path.exists() and not path.is_symlink():
        return False
    if (
        not path.is_file()
        or path.is_symlink()
        or path.resolve() != path.absolute()
        or not path.resolve().is_relative_to(ROOT.resolve())
    ):
        raise ValueError("Release evidence must be a regular repository file")
    return True


def _receipt(path: Path) -> tuple[bytes, dict]:
    if path.stat().st_size > 2_000_000:
        raise ValueError("Qualification receipt exceeds distribution limit")
    raw = path.read_bytes()

    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("Duplicate qualification field")
            value[key] = item
        return value

    def finite(_):
        raise ValueError("Non-finite qualification value")

    value = json.loads(raw, object_pairs_hook=unique, parse_constant=finite)
    if not isinstance(value, dict):
        raise ValueError("Expected a structured qualification receipt")

    def check(item):
        if isinstance(item, dict):
            for key, field in item.items():
                if str(key).lower().replace("_", "").replace("-", "") in _SECRET_FIELDS and not (
                    field is None
                    or type(field) is bool
                    or field in ("", "[REDACTED]")
                    or field == {}
                    or field == []
                ):
                    raise ValueError("Private credential field in qualification receipt")
                check(field)
        elif isinstance(item, list):
            for entry in item:
                check(entry)
        elif isinstance(item, float) and not math.isfinite(item):
            raise ValueError("Non-finite qualification value")
        elif isinstance(item, str) and re.search(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@", item):
            raise ValueError("Private credential URL in qualification receipt")

    check(value)
    return raw, value


def _declared_product_version(value: dict) -> str | None:
    explicit = [value[key] for key in ("product_version", "harness_version") if key in value]
    versions = explicit or [value.get("version")]
    if (
        any(
            not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version)
            for version in versions
        )
        or len(set(versions)) != 1
    ):
        return None
    return versions[0]


def _copy_product_docs(bundle: Path) -> None:
    for name in _PRODUCT_DOCS:
        source = ROOT / "docs" / name
        if not _regular_source(source):
            raise ValueError(f"Missing required product documentation: docs/{name}")
        destination = bundle / "docs" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    (bundle / "README.md").write_text(BUNDLE_README, encoding='utf-8')


def _copy_deployment_artifacts(bundle: Path) -> None:
    """Ship reviewed deployment templates, never an operator's generated context."""
    target = bundle / "product/deployment"
    target.mkdir(parents=True, exist_ok=True)
    for name in _DEPLOYMENT_FILES:
        source = ROOT / "product/deployment" / name
        if not _regular_source(source):
            raise ValueError("Missing reviewed deployment artifact")
        shutil.copyfile(source, target / name)


def _copy_connector_templates(bundle: Path) -> None:
    """Ship reviewed configuration instructions and trusted extension code only."""
    target = bundle / "product/connectors"
    target.mkdir(parents=True, exist_ok=True)
    for name in _CONNECTOR_FILES:
        source = ROOT / "product/connectors" / name
        if not _regular_source(source):
            raise ValueError("Missing reviewed connector template")
        shutil.copyfile(source, target / name)


def _copy_installers(bundle: Path) -> None:
    """Ship the reviewed entrypoints without collecting adjacent operator state."""
    for name in _INSTALLER_FILES:
        source = ROOT / "product/installers" / name
        if not _regular_source(source):
            raise ValueError("Missing reviewed installer artifact")
        shutil.copyfile(source, bundle / name)


def _copy_qualification(bundle: Path, version: str) -> None:
    """Inventory one exact product's fixed reports; never infer qualification."""
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Qualification requires an exact product version")
    entries, missing = [], []
    sources = [("summary.json", ROOT / "product/qualification/current.json")]
    sources.extend(
        (name, ROOT / "dist/qualification/product" / version / name) for name in _QUALIFICATION_REPORTS
    )
    target = bundle / "qualification"
    target.mkdir(parents=True, exist_ok=True)
    for name, source in sources:
        if not _regular_source(source):
            missing.append(name)
            continue
        raw, value = _receipt(source)
        declared = _declared_product_version(value)
        if declared != version:
            raise ValueError("Qualification receipt must declare the exact product version")
        destination = target / name
        destination.write_bytes(raw)
        entries.append(
            {
                "path": destination.relative_to(bundle).as_posix(),
                "source": source.relative_to(ROOT).as_posix(),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "kind": "summary" if name == "summary.json" else "report",
                "declared_product_version": declared,
                "declared_status": value.get("status", value.get("decision", value.get("passed"))),
                "declared_scope": value.get("scope"),
                "qualification_inferred_by_packager": False,
                "packager_verification": "content_integrity_only_no_test_execution_or_scope_approval",
            }
        )
    index = {
        "schema_version": 1,
        "product_version": version,
        "status": "evidence_inventory_only",
        "summary_present": any(entry["kind"] == "summary" for entry in entries),
        "qualification_inferred": False,
        "entries": entries,
        "missing_receipts": missing,
        "scope": "Only explicitly allowed reports for this exact product. Failed and absent checks remain declared.",
    }
    (target / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n")


def _source_tree(source: Path, target: Path) -> None:
    if not source.is_dir() or source.is_symlink():
        raise ValueError("Expected a regular frontend build directory")
    for path in source.rglob("*"):
        if path.is_symlink():
            raise ValueError("Symlink in frontend build")
        if path.is_file():
            if (
                path.name in {"auth.json", "credentials.json"}
                or path.name.startswith(".env")
                or path.suffix in {".db", ".sqlite", ".sqlite3"}
            ):
                raise ValueError("Private state in frontend build")
            destination = target / path.relative_to(source)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)


def build(
    output: Path,
    web: Path,
    *,
    desktop: list[Path] = (),
    private_key: Path | None = None,
    public_key: Path | None = None,
    offline: bool = False,
) -> Path:
    if not (web / "index.html").is_file():
        raise ValueError("Build the shared frontend first; index.html is required")
    if (private_key is None) != (public_key is None):
        raise ValueError("Provide both Ed25519 publisher private and trusted public keys")
    specification = importlib.util.spec_from_file_location(
        "_product_core_builder", ROOT / "tools/build_release.py"
    )
    builder = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(builder)
    output = output.absolute()
    with tempfile.TemporaryDirectory(prefix="harness-product-build-") as temporary:
        temporary = Path(temporary)
        dependency_manifest = ROOT / "dist/product-wheelhouse.json"
        if not dependency_manifest.is_file() or dependency_manifest.is_symlink():
            raise ValueError("Full product dependencies are missing; prepare the product wheel cache")
        dependency_cache = json.loads(dependency_manifest.read_text())
        if dependency_cache.get("schema_version") != 1 or dependency_cache.get("profile") != "product":
            raise ValueError("A full product dependency cache is required")
        dependencies = Path(dependency_cache["wheelhouse"])
        observed = {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in dependencies.iterdir()
            if path.is_file() and not path.is_symlink()
        }
        if observed != dependency_cache.get("wheel_hashes"):
            raise ValueError("The product dependency cache differs from its manifest")
        core_archive = builder.build_release(
            ROOT, temporary / "core-archives", wheelhouse=dependencies, offline=offline
        )
        bundle = temporary / "bundle"
        bundle.mkdir()
        with zipfile.ZipFile(core_archive) as zipped:
            members = zipped.namelist()
            top = members[0].split("/")[0]
            for name in members:
                if name.endswith("/"):
                    continue
                relative = Path(name).relative_to(top)
                if relative.is_absolute() or ".." in relative.parts:
                    raise ValueError("Invalid generated core archive")
                target = bundle / "core" / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zipped.read(name))
        _source_tree(web, bundle / "web")
        for artifact in desktop:
            if not artifact.is_file() or artifact.is_symlink():
                raise ValueError("Expected a real built desktop artifact")
            target = bundle / "desktop" / artifact.name
            if target.exists():
                raise ValueError("Duplicate desktop artifact filename")
            target.parent.mkdir(exist_ok=True)
            shutil.copyfile(artifact, target)
        _copy_installers(bundle)
        examples = bundle / "product"
        examples.mkdir()
        for name in (
            "server-config.example.json",
            "providers.example.json",
            "desktop-profile.example.json",
            "workspace.example.toml",
            "ingress.example.conf",
            "data-harness.service.example",
            "server-config.collaborative.example.json",
            "providers-api.example.json",
            "deployment-contract.json",
        ):
            shutil.copyfile(ROOT / "product" / name, examples / name)
        (examples / "gateway").mkdir()
        for name in _GATEWAY_FILES:
            source = ROOT / "product/gateway" / name
            if not _regular_source(source):
                raise ValueError("Missing optional gateway deployment artifact")
            shutil.copyfile(source, examples / "gateway" / name)
        _copy_deployment_artifacts(bundle)
        _copy_connector_templates(bundle)
        _source_tree(ROOT / "product/schemas", examples / "schemas")
        shutil.copyfile(ROOT / "src/harness/product_release.py", bundle / "product_bundle.py")
        shutil.copyfile(ROOT / "src/harness/product_manifest.json", bundle / "product_manifest.json")
        _copy_product_docs(bundle)
        manifest = product_manifest()
        _copy_qualification(bundle, manifest["version"])
        notices = bundle / "notices"
        notices.mkdir()
        for path in (ROOT / "apps/console").glob("*LICENSE*"):
            if path.is_file():
                shutil.copyfile(path, notices / ("T3-" + path.name))
        upstream = ROOT / "apps/console/UPSTREAM.md"
        if upstream.exists():
            shutil.copyfile(upstream, notices / "T3-UPSTREAM.md")
        dependency_notices = ROOT / "apps/console/dist/notices"
        if dependency_notices.exists():
            _source_tree(dependency_notices, notices / "frontend-dependencies")
        # SPDX file inventory is reproducible and tied to the exact bundle. It
        # does not invent dependency license grants or replace license review.
        locked_runtime = "\n".join(
            (bundle / "core" / name).read_text()
            for name in ("requirements-data-mcp-product.txt", "requirements-data-mcp-product-artifacts.txt")
        )
        runtime_names = {
            m.group(1).lower().replace("_", "-")
            for m in re.finditer(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?==", locked_runtime, re.MULTILINE)
        }
        namespace = hashlib.sha256(
            json.dumps(
                {
                    p.relative_to(bundle).as_posix(): digest(p)
                    for p in sorted(bundle.rglob("*"))
                    if p.is_file()
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        sbom = {
            "spdxVersion": "SPDX-2.3",
            "dataLicense": "CC0-1.0",
            "SPDXID": "SPDXRef-DOCUMENT",
            "name": "data-harness-product",
            "documentNamespace": "https://data-harness.invalid/spdx/" + namespace,
            "creationInfo": {
                "creators": ["Tool: build_product_release.py"],
                "created": "2026-11-06T00:00:00Z",
            },
            "packages": [
                {
                    "SPDXID": "SPDXRef-Package-"
                    + hashlib.sha256((p["name"] + p["version"]).encode()).hexdigest()[:24],
                    "name": p["name"],
                    "versionInfo": p["version"],
                    "downloadLocation": "NOASSERTION",
                    "licenseConcluded": "NOASSERTION",
                    "licenseDeclared": "NOASSERTION",
                    "filesAnalyzed": False,
                    "externalRefs": [
                        {
                            "referenceCategory": "PACKAGE-MANAGER",
                            "referenceType": "purl",
                            "referenceLocator": "pkg:pypi/" + p["name"] + "@" + p["version"],
                        }
                    ],
                }
                for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"]
                if p.get("source", {}).get("registry")
                and p["name"].lower().replace("_", "-") in runtime_names
            ],
            "files": [
                {
                    "SPDXID": "SPDXRef-File-"
                    + hashlib.sha256(p.relative_to(bundle).as_posix().encode()).hexdigest()[:24],
                    "fileName": "./" + p.relative_to(bundle).as_posix(),
                    "checksums": [{"algorithm": "SHA256", "checksumValue": digest(p)}],
                    "licenseConcluded": "NOASSERTION",
                    "copyrightText": "NOASSERTION",
                }
                for p in sorted(bundle.rglob("*"))
                if p.is_file()
            ],
        }
        (bundle / "sbom.spdx.json").write_text(json.dumps(sbom, indent=2) + "\n")
        value = {
            **product_manifest(),
            "files": {
                p.relative_to(bundle).as_posix(): digest(p) for p in sorted(bundle.rglob("*")) if p.is_file()
            },
            "artifacts": {"server": True, "web": True, "desktop_files": [p.name for p in desktop]},
            "signed": private_key is not None,
        }
        if private_key:
            value = sign_manifest(value, private_key)
        (bundle / "product-release.json").write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
        verify_bundle(bundle, public_key, qualification=private_key is None)
        identity = digest(bundle / "product-release.json")[:16]
        output.mkdir(parents=True, exist_ok=True)
        archive = output / ("data-harness-product-" + value["version"] + "-" + identity + ".zip")
        if archive.exists():
            raise ValueError("Refusing to overwrite a release artifact")
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as zipped:
            for path in sorted(bundle.rglob("*")):
                if path.is_file():
                    entry = zipfile.ZipInfo(
                        path.relative_to(bundle).as_posix(), date_time=(2026, 11, 6, 0, 0, 0)
                    )
                    entry.compress_type = zipfile.ZIP_DEFLATED
                    entry.external_attr = 0o100644 << 16
                    zipped.writestr(entry, path.read_bytes())
        return archive


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/product-releases")
    parser.add_argument("--web", type=Path, default=ROOT / "apps/console/dist/web")
    parser.add_argument("--desktop-artifact", type=Path, action="append", default=[])
    parser.add_argument("--private-key", type=Path)
    parser.add_argument("--public-key", type=Path)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args(argv)
    try:
        archive = build(
            args.output,
            args.web,
            desktop=args.desktop_artifact,
            private_key=args.private_key,
            public_key=args.public_key,
            offline=args.offline,
        )
        print(
            json.dumps(
                {
                    "archive": str(archive),
                    "sha256": digest(archive),
                    "publisher_signed": args.private_key is not None,
                }
            )
        )
        return 0
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print("Product build failed: " + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
