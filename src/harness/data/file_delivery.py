"""Read operator-selected metadata files without changing logical source identity."""

from __future__ import annotations

from pathlib import Path
from datetime import datetime, timezone
from contextlib import contextmanager
import hashlib
import json
import os
import re
import tempfile
import time


def _time(value):
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("Invalid delivery timestamp")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("Delivery timestamps require a timezone")
    return stamp


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate delivery receipt field")
        result[key] = value
    return result


def _receipt(policy, now, *, capture=False):
    path = getattr(policy, "delivery_receipt", None)
    if path is None:
        return None
    with Path(path).open("rb") as stream:
        payload = stream.read(65537)
    if len(payload) > 65536:
        raise ValueError("Delivery receipt exceeds its size limit")
    value = json.loads(payload, object_pairs_hook=_pairs)
    if (
        not isinstance(value, dict)
        or set(value) != {"schema_version", "head_checked_at", "expires_at", "artifacts"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
    ):
        raise ValueError("Unsupported delivery receipt contract")
    checked, expires = _time(value["head_checked_at"]), _time(value["expires_at"])
    ttl = (expires - checked).total_seconds()
    if checked.timestamp() > now or expires.timestamp() <= now or not 0 < ttl <= policy.max_age_seconds:
        raise ValueError("Delivery head receipt is future-dated, expired or exceeds its policy age")
    artifacts = value["artifacts"]
    if (
        not isinstance(artifacts, dict)
        or not 1 <= len(artifacts) <= 16
        or any(
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", name)
            or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            for name, digest in artifacts.items()
        )
    ):
        raise ValueError("Invalid delivery artifact hashes")
    captured = {}
    for artifact in (policy.delivery_location, policy.delivery_run_results):
        if artifact is None:
            continue
        digest = hashlib.sha256()
        size = 0
        chunks = []
        with Path(artifact).open("rb") as stream:
            while chunk := stream.read(65536):
                size += len(chunk)
                if size > 32 * 1024 * 1024:
                    raise ValueError("Delivery artifact exceeds its size limit")
                digest.update(chunk)
                if capture:
                    chunks.append(chunk)
        if artifacts.get(Path(artifact).name) != digest.hexdigest():
            raise ValueError("Delivery artifact does not match its head receipt")
        if capture:
            captured[artifact] = b"".join(chunks)
    confirmed = {
        "head_checked_at": checked.astimezone(timezone.utc).isoformat(),
        "expires_at": expires.astimezone(timezone.utc).isoformat(),
        "artifacts": artifacts,
    }
    return (confirmed, captured) if capture else confirmed


def delivery_sources(sources, policy, *, connector_registry=None):
    """Copy only a configured file connector; never start a producer or a database."""
    location = getattr(policy, "delivery_location", None)
    results = getattr(policy, "delivery_run_results", None)
    if location is None:
        if getattr(policy, "delivery_contract", "auto") == "current_delivery" or results is not None:
            raise ValueError("Current delivery requires an explicit local origin")
        return sources
    settings = sources.get(policy.connector)
    if not isinstance(settings, dict):
        raise ValueError("Delivery locations require a configured artifact connector")
    if getattr(policy, "delivery_contract", "auto") != "current_delivery":
        raise ValueError("Delivery locations require an explicit current delivery contract")
    for path in (location, results):
        if path is not None and not Path(path).is_absolute():
            raise ValueError("Delivery artifacts must be absolute local files")
    # Existence and artifact validation belong to discovery, after any pending
    # committed receipt has been reconciled. A lost receipt must remain
    # recoverable even when the producer is temporarily unavailable.
    from harness.connectors import default_registry

    registry = connector_registry if connector_registry is not None else default_registry()
    updated = registry.configure_delivery(policy.connector, settings, location, results)
    return dict(sources, **{policy.connector: updated})


def _validate_origin(connector, policy):
    """The authoritative contract applies only to the files actually collected."""
    from harness.connectors.contracts import artifact_paths

    if getattr(policy, "delivery_contract", "auto") != "current_delivery":
        return
    location = getattr(policy, "delivery_location", None)
    results = getattr(policy, "delivery_run_results", None)
    paths = artifact_paths(connector)
    if location is None or paths["location"].resolve() != Path(location).resolve():
        raise ValueError("Collected metadata does not match the authoritative delivery origin")
    actual = paths.get("run_results")
    if (
        (actual is None) != (results is None)
        or actual is not None
        and actual.resolve() != Path(results).resolve()
    ):
        raise ValueError("Collected run results do not match the authoritative delivery origin")


def validate_delivery(connector, policy, *, now=None):
    _validate_origin(connector, policy)
    if getattr(policy, "delivery_contract", "auto") != "current_delivery":
        return None
    return _receipt(policy, time.time() if now is None else now)


@contextmanager
def frozen_delivery(connector, policy, *, now=None, directory=None):
    """Parse the exact attested bytes, immune to origin replacement/ABA races."""
    _validate_origin(connector, policy)
    if getattr(policy, "delivery_receipt", None) is None:
        yield connector, None
        return
    receipt, payloads = _receipt(policy, time.time() if now is None else now, capture=True)
    payloads = {Path(path).resolve(): value for path, value in payloads.items()}
    from harness.connectors.contracts import artifact_paths

    with tempfile.TemporaryDirectory(prefix="harness-catalog-delivery-", dir=directory) as folder:

        def write(name, payload):
            path = Path(folder) / name
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
            return path

        original = artifact_paths(connector)
        frozen = connector.with_artifacts(
            {field: write(field + ".json", payloads[path.resolve()]) for field, path in original.items()}
        )
        if frozen.name != connector.name or frozen.capabilities != connector.capabilities:
            raise ValueError("Captured connector changed its identity or capabilities")
        yield frozen, receipt
