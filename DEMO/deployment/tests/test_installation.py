"""Operator isolation and admission tests. No external services are started."""

import importlib.util
import io
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("demo_manager", ROOT / "DEMO/deployment/manager.py")
manager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manager)


def distribution(tmp_path):
    payload = tmp_path / "download"
    (payload / "deployment").mkdir(parents=True)
    shutil.copyfile(ROOT / "src/harness/product_release.py", payload / "deployment/product_bundle.py")
    (payload / "install.py").write_text('print("operator")')
    (payload / "payload").mkdir()
    (payload / "payload/product.zip").write_bytes(b"product archive fixture")
    manifest = {
        "product": "data-explorer-demo",
        "version": manager.VERSION,
        "product_archive_sha256": manager.digest(payload / "payload/product.zip"),
        "files": {
            path.relative_to(payload).as_posix(): manager.digest(path)
            for path in payload.rglob("*")
            if path.is_file()
        },
    }
    manager.atomic_json(payload / "demo-release.json", manifest)
    return payload, manifest


def test_qualification_is_explicit_and_staged_copy_survives_download_removal(tmp_path):
    payload, manifest = distribution(tmp_path)
    with pytest.raises(manager.DeploymentError, match="explicit"):
        manager.verify_distribution(payload)
    manager.verify_distribution(payload, qualification=True)
    staged = manager.stage_distribution(payload, tmp_path / "installed", manifest, None, True)
    shutil.rmtree(payload)
    manager.verify_distribution(staged, qualification=True)


@pytest.mark.parametrize("change", ["extra", "changed", "symlink", "duplicate", "nonfinite", "overflow"])
def test_distribution_rejects_unadmitted_files_and_ambiguous_json(tmp_path, change):
    payload, _ = distribution(tmp_path)
    if change == "extra":
        (payload / "publisher.key").write_text("operator secret")
    elif change == "changed":
        (payload / "install.py").write_text("changed")
    elif change == "symlink":
        (payload / "install.py").unlink()
        (payload / "install.py").symlink_to("/etc/passwd")
    else:
        value = (payload / "demo-release.json").read_text()
        addition = {
            "duplicate": '"version":"0.9.0",',
            "nonfinite": '"value":NaN,',
            "overflow": '"value":1e999,',
        }[change]
        (payload / "demo-release.json").write_text("{" + addition + value[1:])
    with pytest.raises((manager.DeploymentError, ValueError)):
        manager.verify_distribution(payload, qualification=True)


def test_instance_secrets_are_private_and_reinstallation_preserves_identifiers(tmp_path):
    payload = tmp_path / "payload"
    payload.mkdir()
    instance = manager.create_instance(tmp_path / "installed", payload, ["docker"], manager.VERSION, 8799)
    first = instance.secret_path.read_bytes()
    project = instance.state["project"]
    assert instance.root.stat().st_mode & 0o777 == 0o700
    for path in (instance.secret_path, instance.root / "secrets/compose.env", instance.root / manager.MARKER):
        assert path.stat().st_mode & 0o777 == 0o600
    again = manager.create_instance(instance.root, payload, ["unrelated"], manager.VERSION, 18000)
    assert again.secret_path.read_bytes() == first
    assert again.state["project"] == project and again.state["port"] == 8799
    assert len(set(instance.secrets.values())) == len(instance.secrets)


def test_product_config_exposes_only_business_metadata_and_scoped_reader_credentials(tmp_path, monkeypatch):
    payload = tmp_path / "payload"
    payload.mkdir()
    instance = manager.create_instance(tmp_path / "installed", payload, ["docker"], manager.VERSION, 8799)
    for name in manager.PUBLIC_EXPORTS:
        (instance.root / "pipeline/exports" / name).write_text("{}")
    (instance.root / "pipeline/control/oracle.json").write_text('{"private":true}')
    monkeypatch.setattr(
        instance,
        "endpoint",
        lambda service, port: ("127.0.0.1", 20000 + list(manager.SQL_SOURCES).index(service[:-3])),
    )
    monkeypatch.setattr(instance, "release", lambda: instance.root / "product/releases/admitted")
    instance.configure_product()
    from harness.config import Config
    from harness.product.config import ProductConfig

    config = Config.load(instance.root / "config/harness.toml")
    assert list(config.sources) == ["bronze", "silver", "gold", "etl"]
    assert config.sources["silver"]["schemas"] == "accessible"
    assert all(config.sources[name]["include_view_sql"] is True for name in manager.SQL_SOURCES)
    from types import SimpleNamespace

    assert config.authorization.mode == "required"
    automatic = {"legacy.etl_refresh_snapshot", "legacy.km_healthcheck", "legacy.usage_refresh_cache"}
    assert set(config.authorization.technical_capabilities) == automatic
    for name in automatic:
        assert not config.authorization.requires(
            SimpleNamespace(name=name, read_only=False, mutation_class="technical")
        )
        assert config.authorization.requires(
            SimpleNamespace(name=name, read_only=False, mutation_class="configuration")
        )
    for name in (
        "legacy.preprod_activate",
        "legacy.preprod_deactivate",
        "legacy.cost_set_carbon_intensity",
        "legacy.qualite_set_threshold",
    ):
        assert config.authorization.requires(
            SimpleNamespace(name=name, read_only=False, mutation_class="configuration")
        )

    product = ProductConfig.load(instance.root / "config/server.json")
    assert len(product.workspaces) == 1
    workspace = product.workspaces[0]
    assert workspace.id == manager.WORKSPACE_ID
    assert set(path.name for path in workspace.exposed_root.iterdir()) == set(manager.PUBLIC_EXPORTS) | {
        "documents"
    }
    environment = instance.product_environment()
    assert {key for key in environment if key.endswith("_DSN")} == {
        "DX_" + key.upper() + "_READER_DSN" for key in manager.SQL_SOURCES
    }
    assert not any(key.startswith("DEMO_") for key in environment)
    assert instance.secrets["operator_token"] not in json.dumps(environment)
    before = (instance.root / "config/providers.json").read_bytes()
    instance.configure_product()
    assert (instance.root / "config/providers.json").read_bytes() == before


def test_stop_never_signals_recycled_or_foreign_pid(tmp_path, monkeypatch):
    payload = tmp_path / "payload"
    payload.mkdir()
    instance = manager.create_instance(tmp_path / "installed", payload, ["docker"], manager.VERSION, 8799)
    manager.atomic_json(instance.root / "backend-process.json", {"pid": 12345, "identity": "old"})
    monkeypatch.setattr(manager, "process_identity", lambda pid: "other")
    monkeypatch.setattr(manager.os, "killpg", lambda *a: pytest.fail("foreign process signaled"))
    instance.stop_product()
    assert not (instance.root / "backend-process.json").exists()


@pytest.mark.parametrize("live_listener", [False, True])
def test_start_product_distinguishes_time_wait_from_a_live_listener(tmp_path, monkeypatch, live_listener):
    from types import SimpleNamespace

    payload = tmp_path / "payload"
    payload.mkdir()
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    address = listener.getsockname()
    listener.listen()
    try:
        if not live_listener:
            with socket.create_connection(address, timeout=2) as client:
                peer, _ = listener.accept()
                peer.close()  # The server actively closes, leaving its port in TIME_WAIT.
                assert client.recv(1) == b""
            listener.close()
            with socket.socket() as plain_probe, pytest.raises(OSError):
                plain_probe.bind(address)
        instance = manager.create_instance(
            tmp_path / "installed", payload, ["docker"], manager.VERSION, address[1]
        )
        calls = []
        monkeypatch.setattr(instance, "python", lambda: "/fixture/python")
        monkeypatch.setattr(instance, "server_path", lambda: instance.root / "server.json")
        monkeypatch.setattr(instance, "product_environment", lambda: {})
        monkeypatch.setattr(manager, "process_identity", lambda pid: {
            "start_ticks": "fixture-owned",
            "command_sha256": manager.hashlib.sha256(
                b"\0".join(manager.os.fsencode(str(value)) for value in calls[0][0]) + b"\0"
            ).hexdigest(),
        })
        monkeypatch.setattr(manager, "health", lambda *args: True)
        monkeypatch.setattr(instance, "wait_catalog_ready", lambda **kwargs: None)

        def launch(*args, **kwargs):
            calls.append(args)
            return SimpleNamespace(pid=98765, poll=lambda: None)

        monkeypatch.setattr(manager.subprocess, "Popen", launch)
        if live_listener:
            with pytest.raises(manager.DeploymentError, match="port is already owned"):
                instance.start_product()
            assert not calls
        else:
            instance.start_product()
            assert len(calls) == 1
    finally:
        listener.close()


def test_backend_import_does_not_mutate_the_admitted_distribution(tmp_path, monkeypatch):
    payload, manifest = distribution(tmp_path)
    deployment = payload / "deployment"
    shutil.copyfile(ROOT / "DEMO/deployment/manager.py", deployment / "manager.py")
    (deployment / "backend_runner.py").write_text(
        "import sys,time\nfrom pathlib import Path\n"
        "sys.path.insert(0,str(Path(__file__).parent))\nimport manager\n"
        "Path(sys.argv[1],'import.done').write_text('ready')\ntime.sleep(60)\n"
    )
    manifest["files"] = {
        path.relative_to(payload).as_posix(): manager.digest(path)
        for path in payload.rglob("*")
        if path.is_file() and path.name != "demo-release.json"
    }
    manager.atomic_json(payload / "demo-release.json", manifest)
    instance = manager.create_instance(
        tmp_path / "installed", payload, ["docker"], manager.VERSION, manager.free_port()
    )
    monkeypatch.setattr(instance, "python", lambda: sys.executable)
    monkeypatch.setattr(instance, "server_path", lambda: instance.root / "server.json")
    monkeypatch.setattr(instance, "product_environment", manager.clean_environment)
    monkeypatch.setattr(manager, "health", lambda *args: (instance.root / "import.done").is_file())
    monkeypatch.setattr(instance, "wait_catalog_ready", lambda **kwargs: None)
    spawned = []
    original = subprocess.Popen

    def launch(*args, **kwargs):
        process = original(*args, **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr(manager.subprocess, "Popen", launch)
    try:
        instance.start_product()
        assert (instance.root / "import.done").is_file()
        record = manager.strict_json((instance.root / "backend-process.json").read_bytes())
        assert record["identity"] == manager.process_identity(record["pid"])
        manager.verify_distribution(payload, qualification=True)
        assert not list(payload.rglob("*.pyc"))
    finally:
        instance.stop_product()
        for process in spawned:
            process.wait(timeout=2)


def test_launch_waits_for_exec_argv_instead_of_admitting_empty_cmdline(monkeypatch):
    from types import SimpleNamespace

    command = ["/fixture/python", "-I", "-B", "/fixture/backend_runner.py"]
    expected = manager.hashlib.sha256(b"\0".join(manager.os.fsencode(x) for x in command) + b"\0").hexdigest()
    identities = iter([
        {"start_ticks": "123", "command_sha256": manager.hashlib.sha256(b"").hexdigest()},
        {"start_ticks": "123", "command_sha256": expected},
    ])
    monkeypatch.setattr(manager, "process_identity", lambda pid: next(identities))
    process = SimpleNamespace(pid=12345, poll=lambda: None)
    assert manager.launched_identity(process, command) == {"start_ticks": "123", "command_sha256": expected}


@pytest.mark.parametrize("stubborn", [False, True])
def test_unadmitted_exec_is_bounded_and_reaps_only_its_launched_child(monkeypatch, stubborn):
    from types import SimpleNamespace

    times = iter([0, 6])
    actions = []
    monkeypatch.setattr(manager, "time", SimpleNamespace(monotonic=lambda: next(times)))
    monkeypatch.setattr(manager, "process_identity", lambda pid: None)

    def wait(timeout):
        actions.append("wait")
        if stubborn and "kill" not in actions:
            raise subprocess.TimeoutExpired("fixture-child", timeout)

    child = SimpleNamespace(pid=12345, poll=lambda: None,
        terminate=lambda: actions.append("terminate"), kill=lambda: actions.append("kill"), wait=wait)
    with pytest.raises(manager.DeploymentError, match="identity could not be admitted"):
        manager.launched_identity(child, ["/fixture/python"])
    assert actions == (["terminate", "wait", "kill", "wait"] if stubborn else ["terminate", "wait"])


def test_reset_requires_confirmation_without_touching_pipeline_or_accounts(tmp_path, monkeypatch):
    payload = tmp_path / "payload"
    payload.mkdir()
    instance = manager.create_instance(tmp_path / "installed", payload, ["docker"], manager.VERSION, 8799)
    monkeypatch.setattr(instance, "stop_product", lambda: pytest.fail("unconfirmed reset stopped backend"))
    preview = instance.reset()
    assert preview["status"] == "confirmation_required"
    assert "twenty_cycles" in preview["preserved"] and "native_accounts" in preview["preserved"]
    with pytest.raises(manager.DeploymentError, match="previous"):
        manager.rollback(instance)


def test_rollback_refuses_newer_identity_schema_before_stopping(tmp_path,monkeypatch):
    import sqlite3
    from types import SimpleNamespace
    root=tmp_path/'installed';root.mkdir()
    runtime=root/'product/runtime/old/bin/python';runtime.parent.mkdir(parents=True);runtime.touch()
    state=root/'state';state.mkdir()
    with sqlite3.connect(state/'product.sqlite3') as db:
        db.execute('CREATE TABLE alembic_version(version_num TEXT)')
        db.execute("INSERT INTO alembic_version VALUES('0008_product_identity')")
    server=root/'server.json';server.write_text(json.dumps({'state':str(state)}))
    instance=SimpleNamespace(root=root,state={'previous_pointers':{
        'product/current-product.json':{'release':'old','state_schema':1},
        'product/runtime/current.json':{'python':'old/bin/python'}}},
        server_path=lambda:server,product_environment=lambda:{},
        stop_product=lambda:pytest.fail('rollback stopped a compatible running installation'))
    monkeypatch.setattr(manager,'load_verifier',lambda:SimpleNamespace(verify_bundle=lambda *a,**kw:{'state_schema':1}))
    monkeypatch.setattr(manager,'run',lambda *a,**kw:'0007_previous')
    with pytest.raises(manager.DeploymentError,match='Alembic revision'):
        manager.rollback(instance)
    assert not (root/'product/current-product.json').exists()


@pytest.mark.parametrize(
    "name,kind", [("../escape", "file"), ("bin/python3.11", "symlink"), ("bin/python3.11", "duplicate")]
)
def test_portable_python_rejects_escape_links_and_duplicate_members(tmp_path, name, kind):
    archive = tmp_path / "python.tar.gz"
    with tarfile.open(archive, "w:gz") as packed:
        member = tarfile.TarInfo(name)
        if kind == "symlink":
            member.type = tarfile.SYMTYPE
            member.linkname = "/usr/bin/python3"
        else:
            member.size = 3
        packed.addfile(member, None if kind == "symlink" else io.BytesIO(b"abc"))
        if kind == "duplicate":
            packed.addfile(member, io.BytesIO(b"abc"))
    with pytest.raises(manager.DeploymentError):
        manager.extract_python(archive, tmp_path / "runtime")
    assert not (tmp_path / "escape").exists()


def test_start_is_idempotent_with_live_owned_backend(tmp_path, monkeypatch):
    payload = tmp_path / "payload"
    payload.mkdir()
    instance = manager.create_instance(tmp_path / "installed", payload, ["docker"], manager.VERSION, 8799)
    instance.state["cycles_initialized"] = True
    monkeypatch.setattr(instance, "catalog_status", lambda **kwargs: {
        "ready": True, "fresh_sources": 4, "total_sources": 4})
    manager.atomic_json(instance.root / "backend-process.json", {"pid": 12345, "identity": "owned"})
    commands = []
    monkeypatch.setattr(manager, "run", lambda *a, **kw: None)
    monkeypatch.setattr(instance, "compose", lambda *a, **kw: commands.append(a))
    artifact = instance.root / "pipeline/exports/metadata.bundle.json"
    artifact.write_text("{}")
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    receipt = {
        "head_checked_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=900)).isoformat(),
        "artifacts": {"metadata.bundle.json": manager.digest(artifact)},
    }
    monkeypatch.setattr(
        instance,
        "operator",
        lambda path="/operator/status": (
            receipt if path.endswith("/head") else {"cycle": 20, "status": "ready"}
        ),
    )
    monkeypatch.setattr(
        instance, "configure_product", lambda: pytest.fail("live backend configuration rewritten")
    )
    monkeypatch.setattr(manager, "process_identity", lambda pid: "owned")
    monkeypatch.setattr(manager, "health", lambda *a: True)
    assert instance.start()["product_ready"]
    assert not any(command[0] in ("run", "build", "down") for command in commands)


def test_packager_selects_dbt_tests_and_rejects_adjacent_secret_state(tmp_path):
    spec = importlib.util.spec_from_file_location("demo_builder", ROOT / "tools/build_demo_release.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    sources = tmp_path / "environment"
    for name in (
        "Dockerfile",
        "demo_environment/__init__.py",
        "demo_environment/dbt/gold/tests/check.sql",
        ".env",
        "publisher.key",
        "demo_environment/customer-state.sqlite3",
        "demo_environment/secrets.json",
    ):
        p = sources / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("content")
    selected = builder.environment_sources(sources)
    assert "demo_environment/dbt/gold/tests/check.sql" in selected
    assert set(selected) == {
        "Dockerfile",
        "demo_environment/__init__.py",
        "demo_environment/dbt/gold/tests/check.sql",
    }
    (sources / "demo_environment/alias.py").symlink_to("/etc/passwd")
    with pytest.raises(ValueError, match="direct"):
        builder.environment_sources(sources)


def test_operator_bundle_roundtrip_preserves_both_recipes_and_exact_prompt_bytes(tmp_path,monkeypatch):
    from types import SimpleNamespace

    spec=importlib.util.spec_from_file_location('demo_builder_roundtrip',ROOT/'tools/build_demo_release.py')
    builder=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    archive=tmp_path/'product.zip'
    product={'version':builder.VERSION,'product':'data-harness-product'}
    with zipfile.ZipFile(archive,'w') as packed:
        packed.writestr('product-release.json',json.dumps(product))
    def extracted(source,destination):
        destination.mkdir()
        (destination/'product-release.json').write_text(json.dumps(product))
        from harness.product.documentation import DOCUMENTATION_FILES
        for name in DOCUMENTATION_FILES:
            target=destination/'docs'/name
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(ROOT/'docs'/name,target)
        template=destination/'product/connectors/README.md'
        template.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(ROOT/'product/connectors/README.md',template)
        return destination
    # Core admission and interpreter packaging have independent tests. Here
    # exercise the actual operator allowlist, ZIP and distribution verifier.
    monkeypatch.setattr(builder,'verifier',lambda:SimpleNamespace(extract_product_archive=extracted))
    monkeypatch.setattr(builder,'portable_python',lambda source,destination:destination.write_bytes(b'interpreter-fixture'))
    output=tmp_path/'operator.zip'
    receipt=builder.build(archive,output,qualification=True)
    unpacked=tmp_path/'unpacked'
    with zipfile.ZipFile(output) as packed:
        for name in ('acceptance/scenarios.json','acceptance/capabilities.json','acceptance/run.py'):
            assert packed.read(name)==(ROOT/'DEMO'/name).read_bytes()
        assert packed.read('DEMO/DEMO.md')==(ROOT/'DEMO/DEMO.md').read_bytes()
        packed.extractall(unpacked)
    manifest,_=manager.verify_distribution(unpacked,qualification=True)
    assert receipt['sha256']==manager.digest(output)
    assert manifest['files']['acceptance/capabilities.json']==manager.digest(ROOT/'DEMO/acceptance/capabilities.json')
    simple=json.loads((unpacked/'acceptance/scenarios.json').read_text())
    technical=json.loads((unpacked/'acceptance/capabilities.json').read_text())
    assert all(not question['expected_tools'] for person in simple['personas'] for question in person['questions'])
    assert len({name for person in technical['personas'] for question in person['questions']
                for name in question['expected_tools']})==77


def test_native_reuse_only_reads_metadata_and_rejects_another_user_scope(tmp_path, monkeypatch):
    from harness.product.providers import ProviderAccount, ProviderManager
    from dataclasses import asdict
    import hashlib

    spec = importlib.util.spec_from_file_location("reuse", ROOT / "DEMO/deployment/native_reuse.py")
    reuse = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reuse)
    root = tmp_path / "workers"
    root.mkdir(mode=0o700)
    source = tmp_path / "providers.json"
    manager.atomic_json(
        source,
        {
            "schema_version": 1,
            "profiles": {"codex": {"state": "private_local_demo"}},
            "workers_root": str(root),
        },
    )
    account = ProviderAccount(
        "localuser",
        "atelier-achats",
        "codex",
        "nativeaccount",
        "Mon compte",
        "a" * 64,
        connection_status="connected",
    )
    manager.atomic_json(root / "provider-accounts.json", [asdict(account)])
    home = (
        root
        / hashlib.sha256(
            json.dumps(["localuser", "atelier-achats", "codex", "nativeaccount"], ensure_ascii=False).encode()
        ).hexdigest()
    )
    for name in ("", ".codex", ".claude", "workspace"):
        (home / name).mkdir(parents=True, exist_ok=True, mode=0o700)
    auth = home / ".codex/auth.json"
    auth.write_text("CREDENTIAL_SENTINEL")
    monkeypatch.setattr(ProviderManager, "from_file", lambda _: type("P", (), {"workers_root": root})())
    real = Path.read_bytes

    def guarded(path):
        assert path != auth, "Credential contents were read"
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", guarded)
    manifest, metadata = reuse.prepare(source, "nativeaccount", "atelier-achats", "localuser")
    assert manifest["workers_root"] == str(root) and metadata == asdict(account)
    assert "CREDENTIAL_SENTINEL" not in json.dumps([manifest, metadata])
    with pytest.raises(ValueError, match="exact current"):
        reuse.prepare(source, "nativeaccount", "atelier-achats", "otheruser")


def test_native_reuse_relocates_only_new_state_beneath_existing_private_demo(tmp_path, monkeypatch):
    payload = tmp_path / "payload"
    payload.mkdir()
    instance = manager.create_instance(tmp_path / "installed", payload, ["docker"], manager.VERSION, 8799)
    old = tmp_path / "old"
    old.mkdir(mode=0o700)
    workers = old / "workers"
    workers.mkdir(mode=0o700)
    credential = workers / "auth.json"
    credential.write_text("leave untouched")
    source = old / "providers.json"
    source.write_text("{}")
    before = credential.read_bytes()
    monkeypatch.setattr(instance, "python", lambda: Path("/private/python"))
    monkeypatch.setattr(manager, "run", lambda *a, **kw: json.dumps({"native_workers_root": str(workers)}))
    result = instance.prepare_native_reuse(source, "account")
    assert result["credentials_copied"] is False
    assert instance.server_path().parent == old
    assert instance.config_root().is_relative_to(old / "deployments")
    assert instance.config_root() != workers and credential.read_bytes() == before
    assert not (workers / "workspace").exists()
    # A normal invocation after real business state exists cannot silently move it.
    business = instance.config_root() / "state/business"
    business.mkdir(parents=True)
    (business / "journal.sqlite3").write_bytes(b"knowledge")
    with pytest.raises(manager.DeploymentError, match="before the first catalog"):
        instance.prepare_native_reuse(source, "account")
    assert (business / "journal.sqlite3").read_bytes() == b"knowledge"


def test_unadmitted_payload_cannot_select_or_execute_its_own_verifier(tmp_path):
    hostile = tmp_path / "hostile"
    (hostile / "deployment").mkdir(parents=True)
    sentinel = tmp_path / "executed"
    (hostile / "deployment/product_bundle.py").write_text(
        "from pathlib import Path\nPath(" + repr(str(sentinel)) + ').write_text("ran")\n'
    )
    with pytest.raises(manager.DeploymentError, match="complete demo distribution"):
        manager.verify_distribution(hostile, qualification=True)
    assert not sentinel.exists()


def test_creation_is_inside_an_exclusive_deployment_lock(tmp_path):
    root = tmp_path / "install"
    payload = tmp_path / "payload"
    payload.mkdir()
    with manager.instance_lock(root):
        instance = manager.create_instance(root, payload, ["docker"], manager.VERSION, 8799)
        before = instance.secret_path.read_bytes()
        with pytest.raises(manager.DeploymentError, match="Another operation"):
            with manager.instance_lock(root):
                pytest.fail("Concurrent owner entered")
        assert instance.secret_path.read_bytes() == before
    with manager.instance_lock(root):
        again = manager.create_instance(root, payload, ["docker"], manager.VERSION, 8799)
        assert again.secret_path.read_bytes() == before


def test_private_backend_diagnostics_redact_split_credentials_and_reject_symlink(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("backend", ROOT / "DEMO/deployment/backend_runner.py")
    backend = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backend)
    monkeypatch.setitem(__import__("sys").modules, "manager", manager)
    secret = "generated_credential_ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    (tmp_path / "secrets").mkdir()
    manager.atomic_json(tmp_path / "secrets/deployment.json", {"token": secret})
    manager.atomic_json(
        tmp_path / "secrets/readers.json",
        {"dsn": "postgresql://dx_reader:" + secret + "@127.0.0.1:5432/gold"},
    )
    import sys

    with backend.private_diagnostics(tmp_path):
        sys.stderr.write("failure " + secret[:12])
        sys.stderr.write(secret[12:] + "\n")
        print("postgresql://dx_reader:" + secret + "@127.0.0.1:5432/gold")
    log = tmp_path / "diagnostics/backend.log"
    assert log.stat().st_mode & 0o777 == 0o600
    assert secret not in log.read_text() and "[redacted]" in log.read_text()
    log.unlink()
    log.symlink_to(tmp_path / "outside")
    with pytest.raises(manager.DeploymentError):
        with backend.private_diagnostics(tmp_path):
            pytest.fail("symlink accepted")


def test_admitted_pipeline_source_modes_support_non_root_docker_copy(tmp_path):
    payload, manifest = distribution(tmp_path)
    source = payload / "environment/demo_environment/__init__.py"
    source.parent.mkdir(parents=True)
    source.write_text("VALUE=1\n")
    source.chmod(0o600)
    manifest["files"][source.relative_to(payload).as_posix()] = manager.digest(source)
    manager.atomic_json(payload / "demo-release.json", manifest)
    staged = manager.stage_distribution(payload, tmp_path / "installed", manifest, None, True)
    assert (staged / "environment/demo_environment").stat().st_mode & 0o777 == 0o755
    assert (staged / "environment/demo_environment/__init__.py").stat().st_mode & 0o777 == 0o644
    assert staged.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    "status,head",
    [
        ({"cycle": 7, "status": "failed"}, {}),
        ({"cycle": 20, "status": "ready"}, {}),
        (
            {"cycle": 20, "status": "ready"},
            {
                "head_checked_at": "2020-01-01T00:00:00+00:00",
                "expires_at": "2020-01-01T00:15:00+00:00",
                "artifacts": {},
            },
        ),
    ],
)
def test_health_refuses_persisted_counters_without_verified_current_publication(
    tmp_path, monkeypatch, status, head
):
    payload = tmp_path / "payload"
    payload.mkdir()
    instance = manager.create_instance(tmp_path / "installed", payload, ["docker"], manager.VERSION, 8799)
    monkeypatch.setattr(manager, "health", lambda *a: True)
    monkeypatch.setattr(
        instance, "operator", lambda path="/operator/status": head if path.endswith("/head") else status
    )
    result = instance.status()
    assert (
        result["product_ready"] is True
        and result["pipeline_ready"] is False
        and result["status"] == "unavailable"
    )
    monkeypatch.setattr(manager, "DemoInstallation", lambda *a: instance)
    assert manager.main(["health", "--root", str(instance.root)]) == 1


def test_start_checks_live_head_before_reusing_owned_backend(tmp_path, monkeypatch):
    payload = tmp_path / "payload"
    payload.mkdir()
    instance = manager.create_instance(tmp_path / "installed", payload, ["docker"], manager.VERSION, 8799)
    instance.state["cycles_initialized"] = True
    manager.atomic_json(instance.root / "backend-process.json", {"pid": 12345, "identity": "owned"})
    monkeypatch.setattr(manager, "run", lambda *a, **kw: None)
    monkeypatch.setattr(instance, "compose", lambda *a, **kw: None)

    def operator(path="/operator/status"):
        if path.endswith("/head"):
            raise OSError("UndefinedTable")
        return {"cycle": 20, "status": "ready", "metadata_delivery": {"status": "unavailable"}}

    monkeypatch.setattr(instance, "operator", operator)
    monkeypatch.setattr(
        instance, "configure_product", lambda: pytest.fail("Source failure proceeded into configuration")
    )
    monkeypatch.setattr(manager, "health", lambda *a: True)
    with pytest.raises(manager.DeploymentError, match="could not be verified"):
        instance.start()


@pytest.mark.parametrize('initialize',[False,True])
def test_only_explicit_install_bootstraps_local_accounts(tmp_path,monkeypatch,initialize):
    payload=tmp_path/'payload';payload.mkdir()
    instance=manager.create_instance(tmp_path/'installed',payload,['docker'],manager.VERSION,8799)
    instance.state['cycles_initialized']=True
    commands=[]
    monkeypatch.setattr(manager,'run',lambda command,**kwargs:commands.append([str(part) for part in command]))
    monkeypatch.setattr(instance,'compose',lambda *args,**kwargs:None)
    monkeypatch.setattr(instance,'operator',lambda:{'cycle':20,'status':'ready'})
    monkeypatch.setattr(instance,'verify_pipeline_head',lambda status:None)
    monkeypatch.setattr(instance,'configure_product',lambda:manager.atomic_json(instance.server_path(),{'state':str(instance.root/'config/state/product')}))
    monkeypatch.setattr(instance,'catalog_status',lambda **kwargs:{'ready':True})
    monkeypatch.setattr(instance,'python',lambda:Path('/private/runtime/python'))
    monkeypatch.setattr(instance,'product_environment',lambda:{})
    monkeypatch.setattr(instance,'start_product',lambda:None)
    assert instance.start(initialize=initialize)['status']=='running'
    bootstrap=[command for command in commands if 'bootstrap-demo-accounts' in command]
    assert len(bootstrap)==int(initialize)
    if bootstrap:
        assert '--confirm-private-demo' in bootstrap[0] and '--quiescent' in bootstrap[0]
        assert '1234' not in ' '.join(bootstrap[0])


@pytest.mark.parametrize('failure',[None,'backup','migrate-state'])
def test_upgrade_backs_up_before_migration_and_never_seeds_after_failure(tmp_path,monkeypatch,failure):
    payload=tmp_path/'payload';payload.mkdir()
    instance=manager.create_instance(tmp_path/'installed',payload,['docker'],manager.VERSION,8799)
    state=instance.root/'config/state/product';state.mkdir(parents=True)
    (state/'product.sqlite3').write_bytes(b'existing protected authority')
    manager.atomic_json(instance.server_path(),{'state':str(state)})
    monkeypatch.setattr(instance,'python',lambda:Path('/private/runtime/python'))
    monkeypatch.setattr(instance,'product_environment',lambda:{})
    commands=[]
    def run(command,**kwargs):
        operation=command[5]
        commands.append(operation)
        if operation==failure:raise manager.DeploymentError('fixture operation failed')
    monkeypatch.setattr(manager,'run',run)
    if failure:
        with pytest.raises(manager.DeploymentError):instance.prepare_product_identity()
        assert commands==(['backup'] if failure=='backup' else ['backup','migrate-state'])
        assert instance.state['identity_upgrade']['status']=='failed'
    else:
        instance.prepare_product_identity()
        assert commands==['backup','migrate-state','bootstrap-demo-accounts']
        assert instance.state['identity_upgrade']['status']=='ready'
    assert str(instance.root/'backups') in instance.state['identity_upgrade']['backup']
    assert (state/'product.sqlite3').read_bytes()==b'existing protected authority'
