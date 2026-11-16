from __future__ import annotations

import json
import importlib.util
import os
from pathlib import Path
import sqlite3
import zipfile

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from harness.product_release import (
    ProductReleaseError, activate_bundle, backup_config_state, backup_state, digest, extract_product_archive,
    product_manifest, restore_state, sign_manifest, verify_bundle,
)


@pytest.fixture
def keys(tmp_path):
    key = Ed25519PrivateKey.generate()
    private, public = tmp_path / 'publisher.pem', tmp_path / 'publisher.pub'
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                          serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    public.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                    serialization.PublicFormat.SubjectPublicKeyInfo))
    return private, public


def bundle(tmp_path, keys=None, version='0.4.0'):
    root = tmp_path / ('bundle-' + version)
    root.mkdir()
    artifact = root / 'web' / 'index.html'
    artifact.parent.mkdir()
    artifact.write_text('<!doctype html><title>Harnais</title>')
    value = {**product_manifest(), 'version': version, 'files': {'web/index.html': digest(artifact)}}
    if keys:
        value = sign_manifest(value, keys[0])
    (root / 'product-release.json').write_text(json.dumps(value))
    return root


def test_public_product_identity_has_a_display_name_without_changing_installation_identity():
    manifest = product_manifest()
    assert manifest['display_name'] == 'Data Explorer'
    assert manifest['product'] == 'data-harness-product'


def test_publisher_signature_and_tamper_rejected_before_install(tmp_path, keys):
    source = bundle(tmp_path, keys)
    assert verify_bundle(source, keys[1])['version'] == '0.4.0'
    (source / 'web/index.html').write_text('modified')
    prefix = tmp_path / 'installation'
    with pytest.raises(ProductReleaseError, match='integrity'):
        activate_bundle(source, prefix, public_key=keys[1])
    assert not prefix.exists()


def test_unsigned_requires_explicit_qualification_and_no_unlisted_file(tmp_path):
    source = bundle(tmp_path)
    with pytest.raises(ProductReleaseError, match='Unsigned'):
        verify_bundle(source)
    assert verify_bundle(source, qualification=True)
    (source / 'unlisted').write_text('extra')
    with pytest.raises(ProductReleaseError, match='Unlisted'):
        verify_bundle(source, qualification=True)


def test_wrong_key_cannot_authorize_an_artifact(tmp_path, keys):
    source = bundle(tmp_path, keys)
    wrong = Ed25519PrivateKey.generate().public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    other = tmp_path / 'wrong.pub'; other.write_bytes(wrong)
    with pytest.raises(ProductReleaseError, match='signature'):
        verify_bundle(source, other)


def test_modified_manifest_cannot_reuse_signature(tmp_path, keys):
    source = bundle(tmp_path, keys)
    path = source / 'product-release.json'
    value = json.loads(path.read_text()); value['state_schema'] = 99
    path.write_text(json.dumps(value))
    with pytest.raises(ProductReleaseError, match='signature'):
        verify_bundle(source, keys[1])


def test_activation_is_idempotent_and_schema_change_preserves_current(tmp_path, keys):
    source = bundle(tmp_path, keys)
    prefix = tmp_path / 'installation'
    first = activate_bundle(source, prefix, public_key=keys[1])
    assert activate_bundle(source, prefix, public_key=keys[1]) == first
    before = (prefix / 'current-product.json').read_bytes()
    later = bundle(tmp_path, keys, version='0.5.0')
    with pytest.raises(ProductReleaseError, match='migration'):
        activate_bundle(later, prefix, public_key=keys[1], current_state_schema=2)
    assert (prefix / 'current-product.json').read_bytes() == before
    assert json.loads((prefix / 'operation.json').read_text())['phase'] == 'activated'


def test_concurrent_activation_rejected_and_unmanaged_content_preserved(tmp_path):
    source = bundle(tmp_path)
    prefix = tmp_path / 'unmanaged'; prefix.mkdir(); (prefix / 'user.txt').write_text('preserve')
    with pytest.raises(ProductReleaseError, match='unmanaged'):
        activate_bundle(source, prefix, qualification=True)
    assert (prefix / 'user.txt').read_text() == 'preserve'
    managed = tmp_path / 'managed'
    activate_bundle(source, managed, qualification=True)
    (managed / '.product-operation.lock').write_text('external')
    with pytest.raises(ProductReleaseError, match='Another'):
        activate_bundle(source, managed, qualification=True)


def test_symlink_and_path_escape_rejected(tmp_path):
    source = bundle(tmp_path)
    data = json.loads((source / 'product-release.json').read_text())
    data['files'] = {'../outside': '0' * 64}
    (source / 'product-release.json').write_text(json.dumps(data))
    with pytest.raises(ProductReleaseError, match='path'):
        verify_bundle(source, qualification=True)
    source2 = bundle(tmp_path, version='0.4.1')
    original = source2 / 'web/index.html'; original.unlink()
    original.symlink_to(tmp_path / 'outside')
    with pytest.raises(ProductReleaseError, match='Symlink'):
        verify_bundle(source2, qualification=True)


def test_backup_preserves_wal_and_restore_does_not_overwrite_new_knowledge(tmp_path):
    state = tmp_path / 'state'; state.mkdir()
    db = sqlite3.connect(state / 'runtime.db')
    try:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('CREATE TABLE knowledge (value TEXT)')
        db.execute("INSERT INTO knowledge VALUES ('premier')"); db.commit()
        backup = tmp_path / 'backup'
        with pytest.raises(ProductReleaseError, match='quiescence'):
            backup_state(state, backup)
        manifest = backup_state(state, backup, quiescent=True)
        assert not manifest['native_credentials_included']
        db.execute("INSERT INTO knowledge VALUES ('nouveau')"); db.commit()
        with pytest.raises(ProductReleaseError, match='already exists'):
            restore_state(backup, state)
        assert db.execute('SELECT count(*) FROM knowledge').fetchone()[0] == 2
        restored = tmp_path / 'inspection'
        assert restore_state(backup, restored)['active_state_changed'] is False
        with sqlite3.connect(restored / 'runtime.db') as conn:
            assert conn.execute('SELECT value FROM knowledge').fetchall() == [('premier',)]
    finally:
        db.close()


def test_backup_excludes_native_homes_and_invalid_backup_cannot_create_target(tmp_path):
    state = tmp_path / 'state'; state.mkdir()
    with sqlite3.connect(state / 'product.sqlite3') as conn:conn.execute('CREATE TABLE events (id INTEGER)')
    private = state / 'workers/user/credentials'; private.mkdir(parents=True)
    (private / 'credential.db').write_text('fake sensitive value')
    backup = tmp_path / 'backup'
    assert list(backup_state(state, backup, quiescent=True)['files']) == ['product.sqlite3']
    (backup / 'product.sqlite3').write_bytes(b'broken')
    target = tmp_path / 'inspection'
    with pytest.raises(ProductReleaseError, match='integrity'):
        restore_state(backup, target)
    assert not target.exists()


@pytest.mark.parametrize('name', ['../outside', '/absolute', 'x/../../outside', 'a\\b'])
def test_archive_traversal_rejected_before_extraction(tmp_path, name):
    archive = tmp_path / 'bad.zip'
    with zipfile.ZipFile(archive, 'w') as zipped:zipped.writestr(name, 'never write')
    target = tmp_path / 'unpack'
    with pytest.raises(ProductReleaseError):extract_product_archive(archive, target)
    assert not target.exists()


def test_archive_duplicate_rejected_before_extraction(tmp_path):
    archive = tmp_path / 'bad.zip'
    with zipfile.ZipFile(archive, 'w') as zipped:
        zipped.writestr('same', 'one')
        with pytest.warns(UserWarning, match='Duplicate'):
            zipped.writestr('same', 'two')
    with pytest.raises(ProductReleaseError, match='Duplicate'):
        extract_product_archive(archive, tmp_path / 'unpack')


def test_prefix_parent_alias_cannot_escape_installation_scope(tmp_path):
    source = bundle(tmp_path)
    outside = tmp_path / 'outside'; outside.mkdir()
    alias = tmp_path / 'alias'; alias.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ProductReleaseError, match='ancestor'):
        activate_bundle(source, alias / 'install', qualification=True)
    assert not (outside / 'install').exists()


def test_invalid_signature_shape_is_a_closed_validation_failure(tmp_path, keys):
    source = bundle(tmp_path)
    path = source / 'product-release.json'
    value = json.loads(path.read_text()); value['signature'] = ['invalid']
    path.write_text(json.dumps(value))
    with pytest.raises(ProductReleaseError, match='descriptor'):
        verify_bundle(source, keys[1])


def test_managed_product_launcher_has_executable_mode_and_correct_module(tmp_path):
    source = Path(__file__).resolve().parents[2] / 'install.py'
    spec = importlib.util.spec_from_file_location('_product_installation', source)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    prefix = tmp_path / 'runtime'; prefix.mkdir()
    module.install_launchers(prefix, {'managed_files': {}})
    launcher = prefix / 'bin/harness-product'
    assert os.access(launcher, os.X_OK)
    assert "'-m', 'harness.product_cli'" in launcher.read_text()
    launcher.chmod(0o600)
    marker = json.loads((prefix / module.MARKER).read_text())
    module.install_launchers(prefix, marker)
    assert os.access(launcher, os.X_OK)


def test_running_product_owner_prevents_an_accidental_live_backup(tmp_path):
    import fcntl
    state = tmp_path / 'state'; state.mkdir()
    with sqlite3.connect(state / 'product.sqlite3') as db:
        db.execute('CREATE TABLE knowledge(value TEXT)')
    with (state / '.owner.lock').open('a+') as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ProductReleaseError, match='server is active'):
            backup_state(state, tmp_path / 'backup', quiescent=True)
    assert not (tmp_path / 'backup').exists()


def test_candidate_swap_to_another_valid_signed_manifest_is_not_activated(tmp_path, keys, monkeypatch):
    import harness.product_release as release
    source = bundle(tmp_path, keys)
    replacement = bundle(tmp_path, keys, version='0.5.0')
    original = release.shutil.copyfile
    swapped = False
    def swap_then_copy(src, dst):
        nonlocal swapped
        if not swapped:
            swapped = True
            original(replacement / 'product-release.json', source / 'product-release.json')
        return original(src, dst)
    monkeypatch.setattr(release.shutil, 'copyfile', swap_then_copy)
    prefix = tmp_path / 'runtime'
    with pytest.raises(ProductReleaseError, match='identity changed'):
        activate_bundle(source, prefix, public_key=keys[1])
    assert not (prefix / 'current-product.json').exists()


def test_bootstrap_never_imports_untrusted_candidate_python(tmp_path, monkeypatch):
    import sys
    monkeypatch.setattr(sys, 'dont_write_bytecode', sys.dont_write_bytecode)
    installer = Path(__file__).resolve().parents[2] / 'product/installers/install_server.py'
    spec = importlib.util.spec_from_file_location('_product_bootstrap', installer)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    candidate = tmp_path / 'candidate'; candidate.mkdir()
    witness = tmp_path / 'must-not-exist'
    (candidate / 'product_bundle.py').write_text(f'from pathlib import Path\nPath({str(witness)!r}).touch()\n')
    assert module.main(['--bundle', str(candidate), '--prefix', str(tmp_path / 'runtime'),
                        '--workspace', str(tmp_path / 'workspace'), '--qualification']) == 1
    assert not witness.exists()
    assert not (tmp_path / 'runtime').exists()


@pytest.mark.parametrize('replacement', ['tampered_script', 'other_signed_release'])
def test_installer_rejects_candidate_swap_before_any_runtime_execution(tmp_path, keys, monkeypatch, replacement):
    import harness.product_release as release
    installer = Path(__file__).resolve().parents[2] / 'product/installers/install_server.py'
    spec = importlib.util.spec_from_file_location('_product_bootstrap_swap', installer)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    source = bundle(tmp_path)
    script = source / 'core/install.py'; script.parent.mkdir(); script.write_text('# admitted installer\n')
    descriptor = source / 'product-release.json'
    value = json.loads(descriptor.read_text()); value['files']['core/install.py'] = digest(script)
    descriptor.write_text(json.dumps(sign_manifest(value, keys[0])))
    verify = release.verify_bundle
    initial = True
    def swap_after_admission(root, *args, **kwargs):
        nonlocal initial
        admitted = verify(root, *args, **kwargs)
        if initial:
            initial = False
            script.write_text('# unadmitted replacement must never execute\n')
            if replacement == 'other_signed_release':
                changed = {**value, 'version': '0.5.0', 'files': dict(value['files'])}
                changed['files']['core/install.py'] = digest(script)
                descriptor.write_text(json.dumps(sign_manifest(changed, keys[0])))
        return admitted
    monkeypatch.setattr(release, 'verify_bundle', swap_after_admission)
    monkeypatch.setattr(module, 'load_bundle_tools', lambda: release)
    def forbidden_execution(*args, **kwargs):
        pytest.fail('Mutable candidate Python reached runtime subprocess')
    monkeypatch.setattr(module.subprocess, 'run', forbidden_execution)
    prefix = tmp_path / 'installation'
    assert module.main(['--bundle', str(source), '--prefix', str(prefix),
                        '--workspace', str(tmp_path / 'workspace'), '--public-key', str(keys[1])]) == 1
    assert not (prefix / 'current-product.json').exists()
    assert not (prefix / 'runtime').exists()


def test_installer_consumes_only_private_verified_copy_after_admission(tmp_path, keys, monkeypatch):
    import harness.product_release as release
    from types import SimpleNamespace
    installer = Path(__file__).resolve().parents[2] / 'product/installers/install_server.py'
    spec = importlib.util.spec_from_file_location('_product_bootstrap_private', installer)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    source = bundle(tmp_path)
    script = source / 'core/install.py'; script.parent.mkdir(); script.write_text('# admitted installer\n')
    descriptor = source / 'product-release.json'
    value = json.loads(descriptor.read_text()); value['files']['core/install.py'] = digest(script)
    descriptor.write_text(json.dumps(sign_manifest(value, keys[0])))
    monkeypatch.setattr(module, 'load_bundle_tools', lambda: release)
    executed = []
    def install_private_copy(command, **kwargs):
        private_script = Path(command[1])
        assert private_script != script
        assert private_script.read_text() == '# admitted installer\n'
        assert private_script.parent.parent.stat().st_mode & 0o777 == 0o700
        assert Path(command[command.index('--release') + 1]) == private_script.parent
        script.write_text('# candidate changed after staging\n')
        executed.append(private_script)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(module.subprocess, 'run', install_private_copy)
    prefix = tmp_path / 'installation'
    assert module.main(['--bundle', str(source), '--prefix', str(prefix),
                        '--workspace', str(tmp_path / 'workspace'), '--public-key', str(keys[1])]) == 0
    assert len(executed) == 1
    assert not executed[0].exists()
    selected = json.loads((prefix / 'current-product.json').read_text())
    activated = prefix / 'releases' / selected['release']
    assert verify_bundle(activated, keys[1])['version'] == '0.4.0'
    assert (activated / 'core/install.py').read_text() == '# admitted installer\n'


@pytest.mark.parametrize('alias', ['runtime', 'runtime/current.json', 'current-product.json'])
def test_installer_refuses_aliased_runtime_or_pointers_before_snapshot(tmp_path, monkeypatch, alias):
    import harness.product_release as release
    installer = Path(__file__).resolve().parents[2] / 'product/installers/install_server.py'
    spec = importlib.util.spec_from_file_location('_product_bootstrap_alias', installer)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    source = bundle(tmp_path)
    prefix = tmp_path / 'installation'; prefix.mkdir()
    (prefix / '.harness-product.json').write_text(json.dumps({'product': 'data-harness-product', 'schema_version': 1}))
    outside = tmp_path / 'outside'; outside.mkdir()
    witness = outside / 'current.json'; witness.write_text('{"release":"preserve"}')
    link = prefix / alias; link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside if alias == 'runtime' else witness, target_is_directory=alias == 'runtime')
    monkeypatch.setattr(module, 'load_bundle_tools', lambda: release)
    def forbidden_execution(*args, **kwargs):
        pytest.fail('Aliased runtime reached installation')
    monkeypatch.setattr(module.subprocess, 'run', forbidden_execution)
    assert module.main(['--bundle', str(source), '--prefix', str(prefix),
                        '--workspace', str(tmp_path / 'workspace'), '--qualification']) == 1
    assert witness.read_text() == '{"release":"preserve"}'
    assert not (prefix / '.installation.lock').exists()
    assert not (prefix / '.product-operation.lock').exists()


def test_native_databases_in_custom_home_are_excluded_by_provenance(tmp_path):
    state = tmp_path / 'state'; state.mkdir()
    with sqlite3.connect(state / 'runtime.db') as db:db.execute('CREATE TABLE data(value TEXT)')
    native = state / 'custom-home/.codex'; native.mkdir(parents=True)
    (native / 'catalog.sqlite3').write_bytes(b'never open or collect this native state')
    (state / 'unknown.sqlite3').write_bytes(b'unknown files are not managed state')
    assert list(backup_state(state, tmp_path / 'backup', quiescent=True)['files']) == ['runtime.db']


def test_standalone_openssl_bootstrap_verifies_without_python_crypto(tmp_path, keys, monkeypatch):
    import builtins
    import shutil
    if not shutil.which('openssl'):
        pytest.skip('Standalone OpenSSL bootstrap prerequisite absent')
    source = bundle(tmp_path, keys)
    original = builtins.__import__
    def without_crypto(name, *args, **kwargs):
        if name.startswith('cryptography'):
            raise ImportError('simulate clean bootstrap interpreter')
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', without_crypto)
    assert verify_bundle(source, keys[1])['version'] == '0.4.0'
    path = source / 'product-release.json'; data = json.loads(path.read_text())
    data['signature']['value'] = 'AA=='
    path.write_text(json.dumps(data))
    with pytest.raises(ProductReleaseError, match='signature'):
        verify_bundle(source, keys[1])


def test_excluded_native_home_symlink_does_not_prevent_managed_backup(tmp_path):
    state = tmp_path / 'state'; state.mkdir()
    with sqlite3.connect(state / 'runtime.db') as db:db.execute('CREATE TABLE data(value TEXT)')
    (state / 'workers').mkdir()
    (state / 'workers/external').symlink_to(tmp_path, target_is_directory=True)
    assert list(backup_state(state, tmp_path / 'backup', quiescent=True)['files']) == ['runtime.db']


def test_installer_rolls_back_both_binary_pointers_after_post_activation_failure(tmp_path, monkeypatch):
    import harness.product_release as release
    from types import SimpleNamespace
    installer = Path(__file__).resolve().parents[2] / 'product/installers/install_server.py'
    spec = importlib.util.spec_from_file_location('_product_bootstrap_failure', installer)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    source = bundle(tmp_path)
    prefix = tmp_path / 'installation'; prefix.mkdir()
    (prefix / '.harness-product.json').write_text(json.dumps({'product':'data-harness-product','schema_version':1}))
    runtime = prefix / 'runtime'; runtime.mkdir()
    original_core = {'release':'old-core','version':'0.3.0'}
    original_product = {'release':'old-product','version':'0.3.0'}
    (runtime / 'current.json').write_text(json.dumps(original_core))
    (prefix / 'current-product.json').write_text(json.dumps(original_product))
    monkeypatch.setattr(module, 'load_bundle_tools', lambda: release)
    def install_runtime(*args, **kwargs):
        (runtime / 'current.json').write_text(json.dumps({'release':'candidate-core'}))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(module.subprocess, 'run', install_runtime)
    write = release._atomic_json
    def fail_last_journal(path, value):
        if value.get('phase')=='installed_not_started':
            raise OSError('injected journal failure after activation')
        return write(path, value)
    monkeypatch.setattr(release, '_atomic_json', fail_last_journal)
    assert module.main(['--bundle',str(source),'--prefix',str(prefix),
                        '--workspace',str(tmp_path/'workspace'),'--qualification']) == 1
    assert json.loads((runtime/'current.json').read_text())==original_core
    assert json.loads((prefix/'current-product.json').read_text())==original_product
    assert not (prefix/'.product-operation.lock').exists()


def test_config_backup_includes_knowledge_outside_product_state_root(tmp_path):
    product = tmp_path / 'service-state'; product.mkdir()
    knowledge = tmp_path / 'separate-knowledge'; knowledge.mkdir()
    for root, name in [(product, 'product.sqlite3'), (knowledge, 'catalog.sqlite3')]:
        with sqlite3.connect(root/name) as db:
            db.execute('CREATE TABLE data(value TEXT)')
            db.execute('INSERT INTO data VALUES (?)', (name,))
    workspace = tmp_path/'harness.toml'
    workspace.write_text('[harness]\nstate = '+json.dumps(str(knowledge))+'\n')
    config = tmp_path/'server.json'
    config.write_text(json.dumps({'state':str(product),'workspaces':[{'id':'business','config_path':str(workspace)}]}))
    backup = tmp_path/'backup'
    result = backup_config_state(config, backup, quiescent=True)
    assert len(result['states'])==2
    restored = tmp_path/'inspection'
    assert restore_state(backup, restored)['restored']==2
    values=[]
    for path in restored.rglob('*.sqlite3'):
        with sqlite3.connect(path) as db:values.extend(row[0] for row in db.execute('SELECT value FROM data'))
    assert sorted(values)==['catalog.sqlite3','product.sqlite3']
    with sqlite3.connect(knowledge/'catalog.sqlite3') as db:
        assert db.execute('SELECT value FROM data').fetchone()[0]=='catalog.sqlite3'


def test_config_backup_refuses_a_missing_workspace_state_instead_of_omitting_it(tmp_path):
    product = tmp_path/'service'; product.mkdir()
    with sqlite3.connect(product/'product.sqlite3') as db:db.execute('CREATE TABLE data(value TEXT)')
    workspace = tmp_path/'harness.toml'; workspace.write_text('[harness]\nstate="missing"\n')
    config = tmp_path/'server.json'; config.write_text(json.dumps({'state':str(product),'workspaces':[
        {'id':'business','config_path':str(workspace)}]}))
    with pytest.raises(ProductReleaseError, match='incomplete'):
        backup_config_state(config,tmp_path/'backup',quiescent=True)
    assert not (tmp_path/'backup').exists()


def test_legacy_business_tariffs_factors_and_evidence_are_preserved(tmp_path):
    state=tmp_path/'state'; legacy=state/'legacy'; legacy.mkdir(parents=True)
    for name in ('costs.sqlite3','evidence.sqlite3','etl.sqlite3'):
        with sqlite3.connect(legacy/name) as db:
            db.execute('CREATE TABLE preserved(value TEXT)')
            db.execute('INSERT INTO preserved VALUES (?)',(name,))
    backup=tmp_path/'backup'
    assert len(backup_state(state,backup,quiescent=True)['files'])==3
    target=tmp_path/'inspection';restore_state(backup,target)
    for name in ('costs.sqlite3','evidence.sqlite3','etl.sqlite3'):
        with sqlite3.connect(target/'legacy'/name) as db:
            assert db.execute('SELECT value FROM preserved').fetchone()[0]==name


def test_direct_activation_restores_pointer_if_final_journal_write_fails(tmp_path, monkeypatch):
    import harness.product_release as release
    first=bundle(tmp_path)
    prefix=tmp_path/'installation'
    old=activate_bundle(first,prefix,qualification=True)
    candidate=bundle(tmp_path,version='0.5.0')
    original=release._atomic_json
    def fail_commit_journal(path,value):
        if value.get('phase')=='activated':raise OSError('injected post-pointer failure')
        return original(path,value)
    monkeypatch.setattr(release,'_atomic_json',fail_commit_journal)
    with pytest.raises(OSError):activate_bundle(candidate,prefix,qualification=True)
    assert json.loads((prefix/'current-product.json').read_text())==old
    assert json.loads((prefix/'operation.json').read_text())['phase']=='failed_pointer_restored'
