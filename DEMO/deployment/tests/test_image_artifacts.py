"""Offline image identity, compatibility and private-alias admission. No daemon calls."""

import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("demo_images", ROOT / "DEMO/deployment/image_artifacts.py")
images = importlib.util.module_from_spec(spec)
spec.loader.exec_module(images)


def archive(tmp_path, kind="postgres", *, tags=None, duplicate=False):
    raw = b'{"os":"linux","architecture":"amd64"}'
    identity = "sha256:" + hashlib.sha256(raw).hexdigest()
    alias = "data-explorer-demo-" + kind + ":" + identity.partition(":")[2]
    path = tmp_path / "payload/images" / (kind + ".tar")
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest = json.dumps([{"Config": "config.json", "RepoTags": tags or [alias], "Layers": []}]).encode()
    with tarfile.open(path, "w") as packed:
        for name, data in (("config.json", raw), ("manifest.json", manifest)):
            member = tarfile.TarInfo(name)
            member.size = len(data)
            packed.addfile(member, io.BytesIO(data))
        if duplicate:
            member = tarfile.TarInfo("manifest.json")
            member.size = len(manifest)
            packed.addfile(member, io.BytesIO(manifest))
    return path, {
        "id": identity,
        "reference": alias,
        "archive": "payload/images/" + kind + ".tar",
        "sha256": images.sha(path),
        "os": "linux",
        "architecture": "amd64",
    }


def test_docker_archive_binds_config_image_id_and_only_private_alias(tmp_path):
    path, value = archive(tmp_path)
    images.archive_contract(path, value)
    value["id"] = "sha256:" + "0" * 64
    with pytest.raises(images.ImageArtifactError, match="image ID"):
        images.archive_contract(path, value)


@pytest.mark.parametrize("tags", [["postgres:16"], ["data-explorer-demo-postgres:any", "postgres:16"], []])
def test_global_or_additional_image_tags_are_refused(tmp_path, tags):
    path, value = archive(tmp_path, tags=tags if tags else ["postgres:latest"])
    with pytest.raises(images.ImageArtifactError, match="private Docker"):
        images.archive_contract(path, value)


def test_duplicate_outer_archive_manifest_is_refused(tmp_path):
    path, value = archive(tmp_path, duplicate=True)
    with pytest.raises(images.ImageArtifactError, match="Duplicate"):
        images.archive_contract(path, value)


def test_existing_private_alias_collision_never_loads_or_retags(tmp_path, monkeypatch):
    _, pg = archive(tmp_path)
    _, etl = archive(tmp_path, "etl")
    monkeypatch.setattr(images, "require_platform", lambda command: None)
    monkeypatch.setattr(images, "inspect", lambda *a, **kw: {"Id": "sha256:" + "0" * 64})
    monkeypatch.setattr(images, "docker", lambda *a, **kw: pytest.fail("Image cache mutation attempted"))
    with pytest.raises(images.ImageArtifactError, match="must not be overwritten"):
        images.ensure_images(["docker"], tmp_path, {"postgres": pg, "etl": etl})


def test_cached_exact_image_ids_need_no_load_pull_or_build(tmp_path, monkeypatch):
    _, pg = archive(tmp_path)
    _, etl = archive(tmp_path, "etl")
    monkeypatch.setattr(images, "require_platform", lambda command: None)
    monkeypatch.setattr(images, "inspect", lambda command, reference, **kw: {"Id": pg["id"]})
    monkeypatch.setattr(images, "docker", lambda *a, **kw: pytest.fail("Network or image mutation attempted"))
    aliases = images.ensure_images(["docker"], tmp_path, {"postgres": pg, "etl": etl})
    assert aliases == {"postgres": pg["reference"], "etl": etl["reference"]}


def test_cold_image_cache_loads_only_two_hash_bound_archives(tmp_path, monkeypatch):
    _, pg = archive(tmp_path)
    _, etl = archive(tmp_path, "etl")
    loaded = set()
    calls = []
    monkeypatch.setattr(images, "require_platform", lambda command: None)
    monkeypatch.setattr(
        images, "inspect", lambda command, reference, **kw: {"Id": pg["id"]} if reference in loaded else None
    )

    def docker(command, *arguments, **kw):
        assert arguments[:2] == ("load", "--input")
        kind = Path(arguments[2]).stem
        loaded.add({"postgres": pg, "etl": etl}[kind]["reference"])
        calls.append(arguments)

    monkeypatch.setattr(images, "docker", docker)
    images.ensure_images(["docker"], tmp_path, {"postgres": pg, "etl": etl})
    assert len(calls) == 2 and all(call[0] == "load" for call in calls)


def test_arm_host_refused_before_daemon_access(monkeypatch):
    monkeypatch.setattr(images.os, "uname", lambda: SimpleNamespace(machine="aarch64"))
    monkeypatch.setattr(images, "docker", lambda *a, **kw: pytest.fail("Incompatible host contacted daemon"))
    with pytest.raises(images.ImageArtifactError, match="x86-64"):
        images.require_platform(["docker"])


@pytest.mark.parametrize(
    "info,compose,message",
    [
        ("linux|x86_64|28.3.0", "2.40.3", "Engine29"),
        ("windows|x86_64|29.1.3", "2.40.3", "Linux amd64"),
        ("linux|x86_64|29.1.3", "2.39.0", "Compose2.40"),
    ],
)
def test_incompatible_engine_or_compose_has_an_explicit_error(monkeypatch, info, compose, message):
    monkeypatch.setattr(images.os, "uname", lambda: SimpleNamespace(machine="x86_64"))
    monkeypatch.setattr(images, "docker", lambda command, *args, **kw: info if args[0] == "info" else compose)
    with pytest.raises(images.ImageArtifactError, match=message):
        images.require_platform(["docker"])


def test_second_alias_collision_is_detected_before_first_load(tmp_path, monkeypatch):
    _, pg = archive(tmp_path)
    _, etl = archive(tmp_path, "etl")
    monkeypatch.setattr(images, "require_platform", lambda command: None)
    monkeypatch.setattr(
        images,
        "inspect",
        lambda command, reference, **kw: (
            {"Id": "sha256:" + "0" * 64} if reference == etl["reference"] else None
        ),
    )
    monkeypatch.setattr(
        images, "docker", lambda *a, **kw: pytest.fail("First archive loaded before second alias admission")
    )
    with pytest.raises(images.ImageArtifactError, match="must not be overwritten"):
        images.ensure_images(["docker"], tmp_path, {"postgres": pg, "etl": etl})


def oci_archive(tmp_path, *, layout=True, global_alias=False):
    config = b'{"os":"linux","architecture":"amd64"}'
    cid = "sha256:" + hashlib.sha256(config).hexdigest()
    manifest = json.dumps({"schemaVersion": 2, "config": {"digest": cid}}).encode()
    mid = "sha256:" + hashlib.sha256(manifest).hexdigest()
    index = json.dumps(
        {
            "schemaVersion": 2,
            "manifests": [{"digest": mid, "platform": {"os": "linux", "architecture": "amd64"}}],
        }
    ).encode()
    root = "sha256:" + hashlib.sha256(index).hexdigest()
    alias = "data-explorer-demo-postgres:" + root.partition(":")[2]
    blobs = {cid: config, mid: manifest, root: index}
    entries = {("blobs/sha256/" + key.partition(":")[2]): value for key, value in blobs.items()}
    entries["manifest.json"] = json.dumps(
        [{"Config": "blobs/sha256/" + cid.partition(":")[2], "RepoTags": [alias], "Layers": []}]
    ).encode()
    entries["index.json"] = json.dumps(
        {
            "manifests": [
                {
                    "digest": root,
                    "annotations": {
                        "io.containerd.image.name": (
                            "postgres:16" if global_alias else "docker.io/library/" + alias
                        ),
                        "org.opencontainers.image.ref.name": root.partition(":")[2],
                    },
                }
            ]
        }
    ).encode()
    if layout:
        entries["oci-layout"] = b'{"imageLayoutVersion":"1.0.0"}'
    path = tmp_path / "oci.tar"
    with tarfile.open(path, "w") as packed:
        for name, data in entries.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            packed.addfile(member, io.BytesIO(data))
    return path, {"id": root, "reference": alias, "sha256": images.sha(path)}


def test_oci_root_binds_amd64_config_and_requires_layout_marker(tmp_path):
    path, value = oci_archive(tmp_path)
    images.archive_contract(path, value)
    path, value = oci_archive(tmp_path, layout=False)
    with pytest.raises(images.ImageArtifactError, match="layout marker"):
        images.archive_contract(path, value)


def test_oci_annotations_cannot_load_a_global_alias(tmp_path):
    path, value = oci_archive(tmp_path, global_alias=True)
    with pytest.raises(images.ImageArtifactError, match="OCI image alias"):
        images.archive_contract(path, value)


@pytest.mark.parametrize(
    "message",
    [
        b"authorization denied",
        b"Cannot connect to the Docker daemon",
        b"Error response from daemon: internal server error",
    ],
)
def test_optional_image_lookup_does_not_turn_transport_or_auth_failure_into_absence(monkeypatch, message):
    monkeypatch.setattr(
        images.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stdout=b"", stderr=message)
    )
    with pytest.raises(images.ImageArtifactError):
        images.inspect(["docker"], "private:reference", optional=True)


def test_optional_image_lookup_accepts_only_explicit_exact_no_such_image(monkeypatch):
    monkeypatch.setattr(
        images.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            returncode=1,
            stdout=b"[]",
            stderr=b"Error response from daemon: No such image: private:reference\n",
        ),
    )
    assert images.inspect(["docker"], "private:reference", optional=True) is None
    with pytest.raises(images.ImageArtifactError):
        images.inspect(["docker"], "another:reference", optional=True)
