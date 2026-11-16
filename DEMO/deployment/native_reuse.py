"""Explicit local operator reuse of native account metadata, without copying credentials."""

from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path


def prepare(source, account_id, workspace_id, expected_user):
    from harness.product.providers import ProviderAccount, ProviderManager
    from harness.product.native_policy import checked_file

    source = checked_file(Path(source))
    if source.stat().st_uid != os.getuid():
        raise ValueError("Provider configuration belongs to another owner")
    provider = ProviderManager.from_file(source)
    root = Path(provider.workers_root)
    if (
        not root.is_absolute()
        or root.resolve() != root
        or root.stat().st_uid != os.getuid()
        or root.stat().st_mode & 0o077
    ):
        raise ValueError("Existing native worker root must be private and owned by this operator")
    metadata = checked_file(root / "provider-accounts.json")
    records = json.loads(metadata.read_bytes())
    accounts = [ProviderAccount(**value) for value in records]
    selected = [
        account
        for account in accounts
        if account.account_id == account_id
        and account.workspace_id == workspace_id
        and account.user_id == expected_user
    ]
    if len(selected) != 1:
        raise ValueError("The exact current local user/workspace account is required")
    account = selected[0]
    if account.connection_status != "connected" or not account.native_identity_sha256:
        raise ValueError("The selected account needs official native reconnection")
    values = [account.user_id, account.workspace_id, account.provider, account.account_id]
    home = root / hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()
    # Inspect paths/permissions only. No auth file or account credential is read.
    for path in (home, home / ".codex", home / ".claude", home / "workspace"):
        if (
            path.is_symlink()
            or not path.is_dir()
            or path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o077
        ):
            raise ValueError("The existing native home is unavailable or unprotected")
    raw = json.loads(source.read_bytes())
    manifest = {
        "schema_version": 1,
        "profiles": {account.provider: raw["profiles"][account.provider]},
        "accounts": [],
        "workers_root": str(root),
    }
    # Preserve only the trusted model selector associated with the admitted
    # profile. API connections and their credential references are not imported.
    if raw.get("frontend_catalog"):
        manifest["frontend_catalog"] = raw["frontend_catalog"]
    return manifest, asdict(account)


def apply(source, account_id, server_path, providers_path, workspace_id):
    from harness.product.auth import user_identifier
    from harness.product.demo import DEMO_ISSUER, demo_subject
    from harness.product.config import ProductConfig
    from harness.product.store import ProductStore

    user = user_identifier(DEMO_ISSUER, demo_subject())
    manifest, account = prepare(source, account_id, workspace_id, user)
    config = ProductConfig.load(Path(server_path))
    if config.workspace(workspace_id) is None:
        raise ValueError("The target workspace is not configured")
    current = json.loads(Path(providers_path).read_bytes())
    profiles = current.get("profiles", {})
    name = account["provider"]
    if profiles and current.get("workers_root") != manifest["workers_root"]:
        raise ValueError("Existing native profiles use another private home; explicit migration is required")
    if name in profiles and profiles[name] != manifest["profiles"][name]:
        raise ValueError("An existing provider profile must not be silently replaced")
    manifest = {
        **current,
        **manifest,
        "profiles": {**profiles, **manifest["profiles"]},
        "accounts": current.get("accounts", []),
    }
    # Caller holds the deployment lock and has stopped this backend. Reuse the
    # product port, preserving all existing account records and business data.
    settings = config.persistence.scoped(config.tenant_id) if config.persistence else None
    store = ProductStore(config.state, persistence=settings)
    try:
        store.upsert_provider_account(account)
    finally:
        store.close()
    from manager import atomic_json

    atomic_json(Path(providers_path), manifest)
    return {
        "status": "native_account_reused",
        "credentials_copied": False,
        "workspace_id": workspace_id,
        "native_verification_required_at_turn": True,
    }


if __name__ == "__main__":
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    if sys.argv[1] == "--inspect":
        from harness.product.auth import user_identifier
        from harness.product.demo import DEMO_ISSUER, demo_subject

        manifest, _ = prepare(*sys.argv[2:], user_identifier(DEMO_ISSUER, demo_subject()))
        print(json.dumps({"native_workers_root": manifest["workers_root"]}))
    else:
        print(json.dumps(apply(*sys.argv[1:])))
