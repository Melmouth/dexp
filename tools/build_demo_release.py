#!/usr/bin/env python3
"""Build the separate Windows/WSL operator distribution; never expose its code as a source."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.9.0"
OPERATOR_FILES = (
    "install.py",
    "install.bsh",
    "start.bsh",
    "stop.bsh",
    "status.bsh",
    "health.bsh",
    "rollback.bsh",
    "reset-conversations.bsh",
    "compose.yaml",
    ".env.example",
    "install.ps1",
    "launch-desktop.ps1",
    "docker-ready.ps1",
    "README.md",
    "DEMO.md",
    "acceptance/scenarios.json",
    "acceptance/capabilities.json",
    "acceptance/run.py",
    "deployment/__init__.py",
    "deployment/manager.py",
    "deployment/native_reuse.py",
    "deployment/backend_runner.py",
    "deployment/image_artifacts.py",
    "deployment/catalog_readiness.py",
    "deployment/business_documents/glossaire-achats.md",
    "deployment/business_documents/identites-et-historisation.md",
    "deployment/business_documents/devises-et-rapprochements.md",
)


def direct(path):
    path = Path(path).absolute()
    if any(item.is_symlink() for item in (path, *path.parents)) or not path.is_file():
        raise ValueError("Only direct regular build inputs are admitted")
    return path


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verifier():
    spec = importlib.util.spec_from_file_location(
        "_demo_release_verifier", ROOT / "src/harness/product_release.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def portable_python(base, destination):
    """Package the standard library and admitted interpreter, never user site packages."""
    base = Path(base).resolve()
    binary = direct(base / "bin/python3.11")
    standard = base / "lib/python3.11"
    if not standard.is_dir():
        raise ValueError("A relocatable CPython3.11 distribution is required")
    selected = {"bin/python3.11": binary}
    for path in standard.rglob("*"):
        relative = path.relative_to(standard)
        if any(
            part
            in {
                "site-packages",
                "__pycache__",
                "test",
                "tests",
                "idlelib",
                "tkinter",
                "turtledemo",
                "ensurepip",
            }
            for part in relative.parts
        ):
            # ensurepip is added below: its bundled wheels are needed by venv.
            continue
        if path.is_file() and path.suffix not in {".pyc", ".pyo"}:
            selected[path.relative_to(base).as_posix()] = direct(path)
    for path in (standard / "ensurepip").rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            selected[path.relative_to(base).as_posix()] = direct(path)
    for path in (base / "lib").glob("libpython3.11*.so*"):
        if path.is_file():
            actual = path.resolve()
            if not actual.is_relative_to(base):
                raise ValueError("External Python shared library")
            selected[path.relative_to(base).as_posix()] = direct(actual)
    with tarfile.open(destination, "w:gz") as packed:
        for name, path in sorted(selected.items()):
            info = packed.gettarinfo(path, arcname=name)
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = 0
            info.mode = 0o700 if name.startswith("bin/") or info.mode & 0o111 else 0o600
            with path.open("rb") as stream:
                packed.addfile(info, stream)


def copy_desktop(source, destination):
    """Admit the complete closed Electron runtime, excluding profile/state files."""
    source = Path(source).absolute()
    names = {
        "data-harness.exe",
        "LICENSE.electron.txt",
        "LICENSES.chromium.html",
        "chrome_100_percent.pak",
        "chrome_200_percent.pak",
        "d3dcompiler_47.dll",
        "dxcompiler.dll",
        "dxil.dll",
        "ffmpeg.dll",
        "icudtl.dat",
        "libEGL.dll",
        "libGLESv2.dll",
        "resources.pak",
        "snapshot_blob.bin",
        "v8_context_snapshot.bin",
        "vk_swiftshader.dll",
        "vk_swiftshader_icd.json",
        "vulkan-1.dll",
    }
    required = {"data-harness.exe", "resources/app.asar", "icudtl.dat", "resources.pak"}
    selected = {}
    for name in names:
        path = source / name
        if path.exists():
            selected[name] = direct(path)
    for path in (source / "locales").glob("*.pak"):
        selected[path.relative_to(source).as_posix()] = direct(path)
    selected["resources/app.asar"] = direct(source / "resources/app.asar")
    for path in (source / "resources/notices").rglob("*"):
        if path.is_file() and path.suffix in {".json", ".txt", ".md", ".html"}:
            selected[path.relative_to(source).as_posix()] = direct(path)
    if not required <= selected.keys():
        raise ValueError("An unpacked complete Electron desktop runtime is required")
    for name, path in selected.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


def environment_sources(root):
    """Select deployable source code and native definitions, never runtime state."""
    names = {
        "Dockerfile",
        "requirements.lock",
        "requirements.in",
        "pyproject.toml",
        "demo_environment/exposure.sql",
        "semantic/export_metadata.py",
        "semantic/Procurement.pbip",
        "semantic/Procurement.SemanticModel/model.bim",
        "semantic/Procurement.SemanticModel/definition.pbism",
    }
    for pattern in (
        "demo_environment/**/*.py",
        "demo_environment/dbt/**/*.sql",
        "demo_environment/dbt/**/*.yml",
    ):
        names.update(path.relative_to(root).as_posix() for path in root.glob(pattern))
    return {name: direct(root / name) for name in sorted(names) if (root / name).exists()}


def copy_documentation(product, bundle):
    """Preserve canonical guide paths despite flattened operator entrypoints."""
    spec = importlib.util.spec_from_file_location(
        "_demo_documentation", ROOT / "src/harness/product/documentation.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Use the documentation of the embedded product, never another installed release.
    for name in module.DOCUMENTATION_FILES:
        target = bundle / "docs" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(direct(product / "docs" / name), target)
    template = bundle / "product/connectors/README.md"
    template.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(direct(product / "product/connectors/README.md"), template)
    for name in ("README.md", "DEMO.md", "acceptance/scenarios.json", "environment/README.md",
                 "environment/semantic/README.md", "environment/source-provenance.json"):
        target = bundle / "DEMO" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(direct(ROOT / "DEMO" / name), target)
    (bundle / "README.md").write_text(
        "# Data Explorer — Démonstration\n\n"
        "[Installation et exploitation](DEMO/README.md) · "
        "[Questions métier](DEMO/DEMO.md) · "
        "[Architecture](docs/ARCHITECTURE/README.md) · "
        "[Documentation produit](docs/README.md)\n\n"
        "Exécuter les commandes du guide depuis la racine de ce paquet, "
        "où se trouvent `install.ps1`, `install.py` et les scripts `.bsh`.\n",
        encoding="utf-8",
    )
    (bundle / "DEMO.md").write_text(
        "# Questions métier\n\n[Parcours de recette](DEMO/DEMO.md) · [Installation](README.md)\n",
        encoding="utf-8",
    )


def copy_native_template(source, destination):
    value = json.loads(direct(source).read_bytes())
    if (
        set(value.get("profiles", {})) != {"codex"}
        or value.get("accounts", [])
        or value.get("api_connections", [])
    ):
        raise ValueError("A native template must contain one credential-free Codex profile")
    profile = dict(value["profiles"]["codex"])
    destination.mkdir(parents=True, exist_ok=True)
    for field, name in (
        ("executable", "codex"),
        ("catalog", "models.json"),
        ("qualification", "qualification.json"),
    ):
        path = direct(profile[field])
        expected = profile[field + "_sha256"]
        if sha(path) != expected:
            raise ValueError("Native template artifact hash mismatch")
        shutil.copyfile(path, destination / name)
        profile[field] = name
    notices = value.get("notices", [])
    if not isinstance(notices, list):
        raise ValueError("Native notices must be an explicit file list")
    for index, path in enumerate(notices):
        shutil.copyfile(direct(path), destination / ("NOTICE-" + str(index) + ".txt"))
    (destination / "providers.json").write_text(
        json.dumps({"schema_version": 1, "profiles": {"codex": profile}, "accounts": []}, indent=2) + "\n"
    )


def build(
    product_archive,
    output,
    *,
    python_base=None,
    private_key=None,
    qualification=False,
    desktop=None,
    native_template=None,
    include_images=False,
    etl_image=None,
    docker_command=None,
):
    if not private_key and not qualification:
        raise ValueError("Supply a publisher key or explicitly select --qualification")
    helper = verifier()
    product_archive = direct(product_archive)
    with tempfile.TemporaryDirectory(prefix="data-explorer-demo-build-") as temp:
        temporary = Path(temp)
        bundle = temporary / "demo"
        bundle.mkdir()
        product = helper.extract_product_archive(product_archive, temporary / "product")
        # Product signatures are checked by its installer against the supplied
        # public key. Here, reject the wrong version even in engineering mode.
        manifest = json.loads((product / "product-release.json").read_text())
        if manifest.get("version") != VERSION or manifest.get("product") != "data-harness-product":
            raise ValueError("The demo requires the exact0.9.0 product archive")
        for name in OPERATOR_FILES:
            source = direct(ROOT / "DEMO" / name)
            target = bundle / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        for name, source in environment_sources(ROOT / "DEMO/environment").items():
            target = bundle / "environment" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        copy_documentation(product, bundle)
        shutil.copyfile(
            direct(ROOT / "src/harness/product_release.py"), bundle / "deployment/product_bundle.py"
        )
        (bundle / "payload").mkdir()
        shutil.copyfile(product_archive, bundle / "payload/product.zip")
        portable_python(python_base or sys.base_prefix, bundle / "payload/python.tar.gz")
        if desktop:
            copy_desktop(desktop, bundle / "payload/desktop")
        if native_template:
            copy_native_template(native_template, bundle / "payload/native")
        images = {}
        image_platform = None
        if include_images:
            if not etl_image:
                raise ValueError("The exact already-built pipeline image is required")
            spec = importlib.util.spec_from_file_location(
                "_demo_image_artifacts", ROOT / "DEMO/deployment/image_artifacts.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            saved = module.save_images(
                docker_command or ["docker"],
                etl_image,
                bundle / "payload/images",
                environment_sources(ROOT / "DEMO/environment"),
            )
            images = saved["images"]
            image_platform = saved["platform"]
        value = {
            "schema_version": 1,
            "product": "data-explorer-demo",
            "version": VERSION,
            "product_archive_sha256": sha(product_archive),
            "python": "CPython3.11-linux-x86_64",
            "desktop_bundled": bool(desktop),
            "native_engine_bundled": bool(native_template),
            "offline_pipeline": bool(images),
            "images": images,
            "qualified_image_platform": image_platform,
            "qualification": bool(qualification),
            "files": {
                path.relative_to(bundle).as_posix(): sha(path)
                for path in sorted(bundle.rglob("*"))
                if path.is_file()
            },
        }
        if private_key:
            value = helper.sign_manifest(value, direct(private_key))
        (bundle / "demo-release.json").write_text(
            json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        )
        output = Path(output).absolute()
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.exists():
            raise ValueError("Refusing to overwrite an existing distribution")
        with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as packed:
            for path in sorted(bundle.rglob("*")):
                if path.is_file():
                    packed.write(path, path.relative_to(bundle).as_posix())
    return {
        "archive": str(output),
        "sha256": sha(output),
        "version": VERSION,
        "qualification": bool(qualification),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product-archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--python-base", type=Path)
    parser.add_argument("--private-key", type=Path)
    parser.add_argument("--qualification", action="store_true")
    parser.add_argument("--desktop", type=Path)
    parser.add_argument("--native-template", type=Path)
    parser.add_argument("--include-images", action="store_true")
    parser.add_argument("--etl-image")
    parser.add_argument("--docker-command", default='["docker"]')
    args = parser.parse_args()
    print(
        json.dumps(
            build(
                args.product_archive,
                args.output,
                python_base=args.python_base,
                private_key=args.private_key,
                qualification=args.qualification,
                desktop=args.desktop,
                native_template=args.native_template,
                include_images=args.include_images,
                etl_image=args.etl_image,
                docker_command=json.loads(args.docker_command),
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
