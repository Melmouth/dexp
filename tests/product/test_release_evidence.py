"""One current evidence inventory, with exact identity and private-state guards."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


VERSION = "1.2.3"
REPORTS = (
    "checks.json",
    "adversarial.json",
    "connectors.json",
    "installation.json",
    "frontend.json",
    "native.json",
    "postgres.json",
)


@pytest.fixture
def packaging(tmp_path, monkeypatch):
    location = Path(__file__).parents[2] / "tools/build_product_release.py"
    spec = importlib.util.spec_from_file_location("product_evidence_builder", location)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / "repository"
    root.mkdir()
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    monkeypatch.setattr(module, "ROOT", root)
    return module, root, bundle


def receipt(root, name, value):
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(value, ensure_ascii=False) + "\n")
    return target


def report_path(name):
    return (
        "product/qualification/current.json"
        if name == "summary.json"
        else f"dist/qualification/product/{VERSION}/{name}"
    )


def inventory(bundle):
    return json.loads((bundle / "qualification/index.json").read_text())


def test_only_fixed_current_receipts_are_copied_with_original_status_and_hash(packaging):
    module, root, bundle = packaging
    sources = {}
    for name in ("summary.json", *REPORTS):
        sources[name] = receipt(
            root,
            report_path(name),
            {
                "product_version": VERSION,
                "status": "incomplete"
                if name == "summary.json"
                else "failed"
                if name == "native.json"
                else "passed",
                "scope": "Synthetic fixture: " + name,
            },
        )
    # Private, obsolete and unreviewed paths must not even be opened.
    for name in (
        "dist/qualification/obsolete/checks.json",
        f"dist/qualification/product/{VERSION}/workers/auth.json",
        f"dist/qualification/product/{VERSION}/debug.json",
        "product/qualification/obsolete.json",
    ):
        receipt(root, name, {"access_token": "must-not-be-opened-or-distributed"})
    module._copy_qualification(bundle, VERSION)
    index = inventory(bundle)
    assert index["product_version"] == VERSION
    assert index["summary_present"] and index["missing_receipts"] == []
    assert index["status"] == "evidence_inventory_only" and index["qualification_inferred"] is False
    target = bundle / "qualification"
    assert {path.name for path in target.iterdir()} == {"index.json", "summary.json", *REPORTS}
    for entry in index["entries"]:
        name = Path(entry["path"]).name
        raw = sources[name].read_bytes()
        assert (bundle / entry["path"]).read_bytes() == raw
        assert entry["sha256"] == hashlib.sha256(raw).hexdigest()
        assert entry["declared_product_version"] == VERSION
        assert entry["declared_scope"] == "Synthetic fixture: " + name
        assert entry["qualification_inferred_by_packager"] is False
    statuses = {Path(entry["path"]).name: entry["declared_status"] for entry in index["entries"]}
    assert statuses["summary.json"] == "incomplete" and statuses["native.json"] == "failed"


def test_absence_is_explicit_without_inventing_reports_or_summary(packaging):
    module, root, bundle = packaging
    module._copy_qualification(bundle, VERSION)
    index = inventory(bundle)
    assert index["entries"] == [] and index["summary_present"] is False
    assert index["missing_receipts"] == ["summary.json", *REPORTS]
    assert not index["qualification_inferred"] and index["status"] == "evidence_inventory_only"
    assert {path.name for path in (bundle / "qualification").iterdir()} == {"index.json"}
    assert not (root / "product/qualification/current.json").exists()


@pytest.mark.parametrize("name", ["summary.json", *REPORTS])
@pytest.mark.parametrize("version", [None, "1.2.2", "1.2.4", "component-cli 9.0"])
def test_every_present_receipt_requires_exact_product_identity(packaging, name, version):
    module, root, bundle = packaging
    receipt(root, report_path(name), {"product_version": version, "status": "passed"})
    with pytest.raises(ValueError, match="exact product version"):
        module._copy_qualification(bundle, VERSION)


@pytest.mark.parametrize(
    "identity",
    [
        {"harness_version": VERSION},
        {"version": VERSION},
        {"product_version": VERSION, "version": "component-cli 9.0"},
    ],
)
def test_explicit_product_identity_supports_compatible_report_contracts(packaging, identity):
    module, root, bundle = packaging
    receipt(root, report_path("checks.json"), {**identity, "status": "passed"})
    module._copy_qualification(bundle, VERSION)
    assert inventory(bundle)["entries"][0]["declared_product_version"] == VERSION


@pytest.mark.parametrize(
    "identity",
    [
        {"product_version": VERSION, "harness_version": "1.2.2"},
        {"product_version": None, "version": VERSION},
        {"product_version": "invalid", "version": VERSION},
    ],
)
def test_ambiguous_product_identity_is_not_repaired_by_fallback(packaging, identity):
    module, root, bundle = packaging
    receipt(root, report_path("checks.json"), identity)
    with pytest.raises(ValueError, match="exact product version"):
        module._copy_qualification(bundle, VERSION)


@pytest.mark.parametrize("version", ["../../operator", "", "latest", None])
def test_qualification_version_cannot_select_an_arbitrary_directory(packaging, version):
    module, _, bundle = packaging
    with pytest.raises(ValueError, match="exact product version"):
        module._copy_qualification(bundle, version)


@pytest.mark.parametrize("name", ["summary.json", "checks.json"])
@pytest.mark.parametrize("parent", [False, True])
def test_receipts_cannot_follow_file_or_directory_symlinks(packaging, tmp_path, name, parent):
    module, root, bundle = packaging
    private = receipt(
        tmp_path, "operator/" + Path(report_path(name)).name, {"product_version": VERSION, "status": "passed"}
    )
    source = root / report_path(name)
    source.parent.parent.mkdir(parents=True)
    if parent:
        source.parent.symlink_to(private.parent, target_is_directory=True)
    else:
        source.parent.mkdir()
        source.symlink_to(private)
    with pytest.raises(ValueError, match="regular repository file"):
        module._copy_qualification(bundle, VERSION)


@pytest.mark.parametrize(
    "body",
    [
        '{"product_version":"1.2.3","password":"private-canary"}',
        '{"product_version":"1.2.3","nested":{"access_token":"private-canary"}}',
        '{"product_version":"1.2.3","secret":"private-canary"}',
        '{"product_version":"1.2.3","credentials":{"account":"private-canary"}}',
        '{"product_version":"1.2.3","oauth_token":"private-canary"}',
        '{"product_version":"1.2.3","private_key":"private-canary"}',
        '{"product_version":"1.2.3","source":"postgresql://user:private-canary@host/db"}',
        '{"product_version":"1.2.3","status":"passed","status":"failed"}',
        '{"product_version":"1.2.3","nested":{"ok":true,"ok":false}}',
        '{"product_version":"1.2.3","value":NaN}',
        '{"product_version":"1.2.3","value":Infinity}',
        '{"product_version":"1.2.3","value":-Infinity}',
        '{"product_version":"1.2.3","value":1e999}',
        "{not-json}",
        "[]",
        "null",
    ],
)
def test_secret_invalid_ambiguous_and_nonfinite_receipts_are_rejected(packaging, body):
    module, root, bundle = packaging
    source = root / report_path("checks.json")
    source.parent.mkdir(parents=True)
    source.write_text(body)
    with pytest.raises(ValueError):
        module._copy_qualification(bundle, VERSION)


def test_redacted_credential_flags_are_safe_metadata(packaging):
    module, root, bundle = packaging
    receipt(
        root,
        report_path("checks.json"),
        {
            "product_version": VERSION,
            "credentials": False,
            "token": "[REDACTED]",
            "password": None,
            "dsn": "",
            "oauth_token": [],
            "secret": {},
        },
    )
    module._copy_qualification(bundle, VERSION)
    assert len(inventory(bundle)["entries"]) == 1


def test_large_receipts_are_not_distributed(packaging):
    module, root, bundle = packaging
    receipt(root, report_path("checks.json"), {"product_version": VERSION, "debug": "x" * 2_000_000})
    with pytest.raises(ValueError, match="distribution limit"):
        module._copy_qualification(bundle, VERSION)


@pytest.mark.parametrize(
    "area, function, files, destination",
    [
        (
            "deployment",
            "_copy_deployment_artifacts",
            ("Dockerfile", "compose.example.yaml", "prepare_context.py", "healthcheck.py"),
            "product/deployment",
        ),
        (
            "connectors",
            "_copy_connector_templates",
            ("README.md", "trusted_backend.py"),
            "product/connectors",
        ),
        (
            "installers",
            "_copy_installers",
            ("install_server.py", "install-server.sh", "reboot-harness.bsh"),
            ".",
        ),
    ],
)
def test_reviewed_operator_artifacts_use_a_fixed_allowlist(packaging, area, function, files, destination):
    module, root, bundle = packaging
    folder = root / "product" / area
    folder.mkdir(parents=True)
    for name in (*files, "publisher.key", ".env", "credentials.json", "customer-state.sqlite3"):
        (folder / name).write_text("fixture operator artifact\n")
    getattr(module, function)(bundle)
    target = bundle / destination
    assert {path.name for path in target.iterdir()} == set(files)


@pytest.mark.parametrize(
    "area, function, name",
    [
        ("deployment", "_copy_deployment_artifacts", "Dockerfile"),
        ("connectors", "_copy_connector_templates", "README.md"),
        ("installers", "_copy_installers", "install_server.py"),
    ],
)
def test_operator_templates_cannot_follow_private_files(packaging, tmp_path, area, function, name):
    module, root, bundle = packaging
    folder = root / "product" / area
    folder.mkdir(parents=True)
    outside = tmp_path / "private-config"
    outside.write_text("operator-only fixture\n")
    (folder / name).symlink_to(outside)
    with pytest.raises(ValueError, match="regular repository file"):
        getattr(module, function)(bundle)


@pytest.mark.parametrize("name", ["install_server.py", "install-server.sh", "reboot-harness.bsh"])
def test_every_required_installer_must_exist(packaging, name):
    module, root, bundle = packaging
    folder = root / "product/installers"
    folder.mkdir(parents=True)
    for present in {"install_server.py", "install-server.sh", "reboot-harness.bsh"} - {name}:
        (folder / present).write_text("reviewed installer fixture\n")
    with pytest.raises(ValueError, match="Missing reviewed installer artifact"):
        module._copy_installers(bundle)


@pytest.mark.parametrize("name", ["install_server.py", "install-server.sh", "reboot-harness.bsh"])
@pytest.mark.parametrize("parent", [False, True])
def test_installer_entrypoints_cannot_alias_operator_state(packaging, tmp_path, name, parent):
    module, root, bundle = packaging
    folder = root / "product/installers"
    outside = tmp_path / "operator"
    outside.mkdir()
    for filename in ("install_server.py", "install-server.sh", "reboot-harness.bsh"):
        (outside / filename).write_text("private operator fixture\n")
    folder.parent.mkdir(parents=True)
    if parent:
        folder.symlink_to(outside, target_is_directory=True)
    else:
        folder.mkdir()
        for filename in {"install_server.py", "install-server.sh", "reboot-harness.bsh"} - {name}:
            (folder / filename).write_text("reviewed installer fixture\n")
        (folder / name).symlink_to(outside / name)
    with pytest.raises(ValueError, match="regular repository file"):
        module._copy_installers(bundle)


def test_only_required_product_documentation_is_distributed(packaging):
    module, root, bundle = packaging
    for name in module._PRODUCT_DOCS:
        source = root / "docs" / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("Required product guide\n")
    (root / "docs/private-planning.md").write_text("Do not distribute\n")
    module._copy_product_docs(bundle)
    assert {
        path.relative_to(bundle / "docs").as_posix()
        for path in (bundle / "docs").rglob("*")
        if path.is_file()
    } == set(module._PRODUCT_DOCS)


def test_missing_required_documentation_fails_packaging(packaging):
    module, root, bundle = packaging
    with pytest.raises(ValueError, match="Missing required product documentation"):
        module._copy_product_docs(bundle)


def test_product_documentation_cannot_follow_external_directories(packaging, tmp_path):
    module, root, bundle = packaging
    outside = tmp_path / "private-guides"
    outside.mkdir()
    (root / "docs").symlink_to(outside, target_is_directory=True)
    for name in module._PRODUCT_DOCS:
        source = outside / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("Private guide fixture\n")
    with pytest.raises(ValueError, match="regular repository file"):
        module._copy_product_docs(bundle)


def test_product_and_deployment_versions_agree():
    root = Path(__file__).parents[2]
    manifest = json.loads((root / "src/harness/product_manifest.json").read_text())
    deployment = json.loads((root / "product/deployment-contract.json").read_text())
    assert deployment["product_version"] == manifest["version"]
