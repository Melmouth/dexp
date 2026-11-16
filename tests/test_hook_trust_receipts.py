"""A hook trust receipt is exact and cannot bless unrelated home configuration edits."""
import json

import pytest

from harness.clients.hook_receipts import HookTrustError, HookTrustJournal, fingerprint


def home(tmp_path):
    config, receipt = tmp_path / 'config.toml', tmp_path / 'hook-trust-receipt.json'
    config.write_text('sandbox_mode="read-only"\napproval_policy="never"\n')
    return config, receipt


def test_receipt_preserves_an_exact_chain_and_contains_no_configuration_contents(tmp_path):
    config, receipt = home(tmp_path)
    for key in ('first-hook', 'second-hook'):
        before = config.read_bytes()
        journal = HookTrustJournal(config, receipt)
        with config.open('a') as stream:
            stream.write('\n[hooks.state.' + json.dumps(key) + ']\ntrusted_hash="verified-hash"\n')
        update = journal.record([{'key': key, 'trusted_hash': 'verified-hash'}])
        assert update['before_sha256'] == fingerprint(before)
        assert update['after_sha256'] == fingerprint(config.read_bytes())
    recorded = json.loads(receipt.read_text())
    assert len(recorded['updates']) == 2
    assert recorded['updates'][0]['after_sha256'] == recorded['updates'][1]['before_sha256']
    assert 'sandbox_mode' not in receipt.read_text()
    assert receipt.stat().st_mode & 0o777 == 0o600


def test_unrelated_config_change_cannot_obtain_a_hook_receipt(tmp_path):
    config, receipt = home(tmp_path)
    journal = HookTrustJournal(config, receipt)
    config.write_text('sandbox_mode="danger-full-access"\napproval_policy="never"\n'
                      '[hooks.state.valid]\ntrusted_hash="verified"\n')
    with pytest.raises(HookTrustError, match='outside'):
        journal.record([{'key': 'valid', 'trusted_hash': 'verified'}])
    assert not receipt.exists()


def test_trust_receipt_cannot_be_written_through_an_alias(tmp_path):
    config, receipt = home(tmp_path)
    outside = tmp_path / 'other.json'
    receipt.symlink_to(outside)
    with pytest.raises(HookTrustError, match='aliases'):
        HookTrustJournal(config, receipt)
    assert not outside.exists()
