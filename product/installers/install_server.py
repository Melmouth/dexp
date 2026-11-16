#!/usr/bin/env python3
"""Install a verified server bundle without starting sources, models or services."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def load_bundle_tools():
    # Importing the bootstrap verifier must not create an unlisted __pycache__
    # inside the signed immutable source bundle.
    sys.dont_write_bytecode = True
    # Never import Python from --bundle before signature admission. The bootstrap
    # verifier is located beside this trusted installer (or in its source checkout).
    bootstrap = Path(__file__).resolve().parent
    verifier = bootstrap / 'product_bundle.py'
    if not verifier.is_file():
        verifier = bootstrap.parent.parent / 'src/harness/product_release.py'
    specification = importlib.util.spec_from_file_location('_harness_bundle_tools', verifier)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument('--prefix', type=Path, required=True)
    parser.add_argument('--workspace', type=Path, required=True, help='Separate operator server workspace, preserved on upgrade')
    parser.add_argument('--public-key', type=Path)
    parser.add_argument('--qualification', action='store_true', help='Explicitly permit unsigned engineering bundle')
    parser.add_argument('--offline', action='store_true')
    parser.add_argument('--wheelhouse', type=Path)
    parser.add_argument('--state-schema', type=int, default=1)
    parser.add_argument('--object-storage-s3', action='store_true', help='Install the optional private S3 object adapter dependencies')
    args = parser.parse_args(argv)
    try:
        bundle, prefix, workspace = args.bundle.absolute(), args.prefix.absolute(), args.workspace.absolute()
        tools = load_bundle_tools()
        manifest = tools.verify_bundle(bundle, args.public_key, qualification=args.qualification)
        tools._safe_root(prefix); tools._safe_root(workspace)
        marker = tools._regular(prefix, '.harness-product.json')
        if prefix == workspace or prefix in workspace.parents or workspace in prefix.parents:
            raise ValueError('Runtime prefix and mutable workspace must be disjoint')
        if manifest['state_schema'] != args.state_schema:
            raise ValueError('Reviewed state migration required')
        # The publisher signs this exact installer and its bootstrap verifier.
        # Obtain this bootstrap via a trusted distribution channel before running it.
        if prefix.exists() and any(prefix.iterdir()) and not marker.is_file():
            raise ValueError('Unmanaged installation prefix')
        if marker.exists():
            previous_marker = json.loads(marker.read_text())
            if previous_marker.get('product') != 'data-harness-product' or previous_marker.get('schema_version') != 1:
                raise ValueError('Invalid managed product prefix')
        prefix.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tools._lock(prefix), tempfile.TemporaryDirectory(prefix='harness-verified-install-') as temporary:
            staged = Path(temporary) / 'bundle'
            tools.stage_verified_bundle(bundle, staged, manifest, public_key=args.public_key,
                                        qualification=args.qualification)
            # Only this private, fully reverified copy is executable. Changes to
            # the download/extraction directory cannot alter this installation.
            bundle = staged
            runtime = tools._regular(prefix, 'runtime')
            old_runtime_pointer = tools._regular(prefix, 'runtime/current.json')
            before = old_runtime_pointer.read_bytes() if old_runtime_pointer.is_file() else None
            product_pointer = tools._regular(prefix, 'current-product.json')
            before_product = product_pointer.read_bytes() if product_pointer.is_file() else None
            journal = tools._regular(prefix, 'installation-operation.json')
            lock = tools._regular(prefix, '.installation.lock')
            descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(descriptor)
            try:
                tools._atomic_json(prefix / '.harness-product.json', {
                    'schema_version': 1, 'product': 'data-harness-product'})
                tools._atomic_json(journal, {'phase': 'installing_runtime', 'version': manifest['version']})
                command = [sys.executable, str(bundle / 'core/install.py'), '--release', str(bundle / 'core'),
                           '--prefix', str(runtime), '--workspace', str(workspace),
                           '--extras', 'data,mcp,product'+(',artifacts' if args.object_storage_s3 else ''), '--client', 'none']
                if args.offline:
                    command.append('--offline')
                if args.wheelhouse:
                    command.extend(['--wheelhouse', str(args.wheelhouse)])
                environment = {k: v for k, v in os.environ.items() if k not in {'PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV'}}
                installed = subprocess.run(command, env=environment, check=False)
                if installed.returncode:
                    raise ValueError('Runtime installer failed; previous runtime remains selected')
                tools._atomic_json(journal, {'phase': 'activating_product', 'version': manifest['version']})
                pointer = tools.activate_bundle(bundle, prefix, public_key=args.public_key,
                                                qualification=args.qualification,
                                                current_state_schema=args.state_schema, operation_lock_held=True)
                tools._atomic_json(journal, {'phase': 'installed_not_started', 'version': manifest['version']})
            except BaseException:
                # These pointers select binaries only. No business database is reset.
                if before is not None:
                    tools._atomic_json(old_runtime_pointer, json.loads(before))
                else:
                    old_runtime_pointer.unlink(missing_ok=True)
                if before_product is not None:
                    tools._atomic_json(product_pointer, json.loads(before_product))
                else:
                    product_pointer.unlink(missing_ok=True)
                tools._atomic_json(journal, {'phase': 'failed_not_started', 'version': manifest['version']})
                raise
            finally:
                lock.unlink(missing_ok=True)
        print(json.dumps({'status': 'installed_not_started', 'version': manifest['version'],
                          'release': pointer['release'], 'sources_started': False,
                          'models_started': False, 'workspace_data_preserved': True}))
        return 0
    except (ValueError, OSError, ImportError, subprocess.SubprocessError) as exc:
        print('Server installation failed (' + type(exc).__name__ + '). No source/model service was started.',
              file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
