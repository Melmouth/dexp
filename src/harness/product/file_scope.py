"""Compose the existing file tools over one conversation's private directory.

Common client documents require a separate, explicit read-only root. The old
public workspace is never adopted as shared documents: it may contain exports
created before conversation ACLs existed. No shared LegacyBridge is mutated.
"""
from __future__ import annotations

from copy import copy
from dataclasses import dataclass, replace
import hashlib
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from harness.core import Registry
from harness.plugins.repository import register as register_repository


FILES = frozenset({'file_inspect', 'file_read', 'file_search', 'file_write', 'file_join', 'export_query_to_file'})
WRITES = frozenset({'file_write', 'file_join', 'export_query_to_file'})


@dataclass(frozen=True)
class FileScope:
    capabilities: dict
    private_root: Path


def _identity(value):
    if not isinstance(value, str) or not value or len(value) > 256:
        raise ValueError('A trusted logical conversation identity is required')
    return hashlib.sha256(value.encode()).hexdigest()


def _document(path):
    return isinstance(path, str) and path.startswith('documents/')


def _clone(bridge, root):
    # Keep the connector services, legacy state and publication lock shared.
    # Only immutable closure bindings to the file root are replaced. Constructing
    # a second bridge would reinstall catalogs and mutate shared startup state.
    scoped = copy(bridge)
    scoped.workspace = root
    if scoped.relationships is not None:
        scoped.relationships = copy(scoped.relationships)
        scoped.relationships.workspace = root
    return scoped


def conversation_directory(files_root, workspace_id, session_id):
    """One no-follow layout shared by upload publication and the file tools."""
    root = Path(files_root)
    if root.is_symlink():
        raise ValueError('Conversation file root cannot be a symlink')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root = root.resolve()
    private = root / _identity(workspace_id) / _identity(session_id)
    from harness.compat.file_actions import _destination_directory
    with _destination_directory(root, private.relative_to(root).parts):
        pass
    if private.is_symlink() or not private.resolve().is_relative_to(root):
        raise ValueError('Conversation file path cannot escape private storage')
    private = private.resolve()
    for name in ('input', 'output'):
        candidate = private / name
        if candidate.is_symlink():
            raise ValueError('Conversation input/output cannot be symlinks')
        candidate.mkdir(exist_ok=True, mode=0o700)
    return private


def conversation_file_scope(runtime, *, files_root, workspace_id, session_id, documents_root=None, authorize_read=None,
                            publications=None):
    root = Path(files_root).resolve()
    private = conversation_directory(files_root, workspace_id, session_id)
    documents = None
    if documents_root is not None:
        documents = Path(documents_root)
        if documents.is_symlink() or not documents.is_dir():
            raise ValueError('Client documents require an existing explicit directory')
        documents = documents.resolve()
        if documents.is_relative_to(root) or root.is_relative_to(documents):
            raise ValueError('Client documents and private conversations must be separate')

    local, common = Registry(), Registry()
    register_repository(local, private)
    if documents is not None:
        register_repository(common, documents)

    def repository(name, arguments, context):
        arguments = dict(arguments)
        path = arguments.get('path', '.')
        if authorize_read is not None:
            authorize_read(path)
        shared = path == 'documents' or _document(path)
        if shared:
            if documents is None:
                raise ValueError('No common client document directory is configured')
            arguments['path'] = path[len('documents/'):] if _document(path) else '.'
            value = common.get(name).handler(arguments, context)
            return _prefix(value)
        value = local.get(name).handler(arguments, context)
        if name == 'repository.list':
            value['files'] = [item for item in value['files'] if not _document(item['path'])]
        elif name == 'repository.search':
            value['hits'] = [item for item in value['hits'] if not item['resource'].startswith('repo:documents/')]
        if path == '.' and documents is not None and name in {'repository.list', 'repository.search'}:
            shared_arguments = dict(arguments, path='.')
            shared_value = _prefix(common.get(name).handler(shared_arguments, context))
            key = 'files' if name == 'repository.list' else 'hits'
            limit = arguments.get('limit', 100 if key == 'files' else 20)
            combined = [*value[key], *shared_value[key]]
            value[key] = combined[:limit]
            value['truncated'] = value['truncated'] or shared_value['truncated'] or len(combined) > limit
            if key == 'hits':
                value['scanned'] += shared_value['scanned']
        return value

    replacements = {}
    for descriptor in local.describe():
        name = descriptor['name']
        replacements[name] = replace(local.get(name),
            handler=lambda arguments, context, name=name: repository(name, arguments, context))

    bridge = getattr(runtime, 'legacy_bridge', None)
    if bridge is not None:
        scoped = _clone(bridge, private)
        scoped.file_publications = publications
        private_registry = Registry()
        scoped.register(private_registry)
        common_registry = None
        if documents is not None:
            common_registry = Registry()
            _clone(bridge, documents).register(common_registry)

        def materialize(arguments):
            from harness.compat.file_actions import _state, publication_lock
            for field in ('path', 'right', 'ops_file'):
                value = arguments.get(field)
                if not _document(value):
                    continue
                if documents is None:
                    raise ValueError('No common client document directory is configured')
                relative = Path(value.removeprefix('documents/'))
                if relative.is_absolute() or not relative.name or any(part.startswith('.') for part in relative.parts):
                    raise ValueError('Invalid common document path')
                target = private / 'documents' / relative
                if not target.resolve().is_relative_to(private):
                    raise ValueError('Common document snapshot escapes the conversation')
                # A snapshot is local to this conversation and immutable once
                # selected. Consent binds this exact version through the
                # existing expected_files mechanism and publication lock.
                with publication_lock(scoped.state_path):
                    if not target.exists() and _state(documents, relative, copy_to=target) is None:
                        raise ValueError('Common client document does not exist')

        def readonly(name, arguments, context):
            path = arguments.get('path')
            if authorize_read is not None:
                resolved = scoped._file_arguments(name.removeprefix('legacy.'), arguments)
                authorize_read(resolved.get('path', path))
            if _document(path):
                if common_registry is None:
                    raise ValueError('No common client document directory is configured')
                arguments = dict(arguments, path=path.removeprefix('documents/'))
                return common_registry.get(name).handler(arguments, context)
            if publications is not None and isinstance(path, str):
                resolved = scoped._file_arguments(name.removeprefix('legacy.'), arguments)
                relative = Path(resolved['path']).relative_to(private)
                immutable_input = (len(relative.parts) == 2 and relative.parts[0] == 'input'
                    and re.fullmatch(r'[a-f0-9]{32}\.(?:csv|xlsx|md|pdf)', relative.name))
                if immutable_input or (relative.parts and relative.parts[0] == 'output'
                        and publications._head(relative) is not None):
                    snapshots = scoped.state_path / 'file-reads'
                    snapshots.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with TemporaryDirectory(prefix='read-', dir=snapshots) as temporary:
                        staging = Path(temporary)
                        publications.file_state(private, relative, copy_to=staging / relative)
                        value = scoped._invoke(name.removeprefix('legacy.'),
                            dict(arguments, path=relative.as_posix()), file_workspace=staging,
                            run_id=context.run_id, call_id=context.call_id)
                        if isinstance(value.data, dict) and isinstance(value.data.get('text'), str):
                            value.data['text'] = value.data['text'].replace(str(staging), str(private))
                        if value.ok:
                            context.record_evidence(value.data, source=name)
                        return value
            return private_registry.get(name).handler(arguments, context)

        def prepare(name, arguments, method):
            destination = arguments.get('output') or arguments.get('path')
            if _document(destination):
                raise ValueError('Common client documents are read-only; choose a conversation output')
            materialize(arguments)
            if authorize_read is not None:
                for field in ('path', 'right', 'ops_file'):
                    if arguments.get(field):
                        authorize_read(arguments[field])
            prepared = method(arguments) if method is not None else arguments
            output_only(name, prepared)
            return prepared

        def output_only(name, arguments):
            resolved = scoped._file_arguments(name.removeprefix('legacy.'), arguments)
            destination = Path(resolved.get('output') or resolved['path'])
            if not destination.resolve().is_relative_to(private / 'output') or destination.resolve() == private / 'output':
                raise ValueError('Model file writes require a conversation output; inputs are immutable')

        def write(name, arguments, context, handler):
            # Check again at execution: prepared arguments are not an authority
            # and a directory may have changed after approval.
            output_only(name, arguments)
            return handler(arguments, context)

        for short_name in FILES:
            name = 'legacy.' + short_name
            capability = private_registry.get(name)
            if short_name in WRITES:
                previous = capability.prepare_action
                original_handler = capability.handler
                capability = replace(capability, prepare_action=lambda arguments, name=name, previous=previous:
                                     prepare(name, arguments, previous),
                                     handler=lambda arguments, context, name=name, handler=original_handler:
                                     write(name, arguments, context, handler))
            else:
                capability = replace(capability, handler=lambda arguments, context, name=name:
                                     readonly(name, arguments, context))
            replacements[name] = capability
    return FileScope(replacements, private)


def _prefix(value):
    value = dict(value)
    if 'files' in value:
        value['files'] = [dict(item, path='documents/' + item['path']) for item in value['files']]
    if 'resource' in value:
        value['resource'] = value['resource'].replace('repo:', 'repo:documents/', 1)
    if 'hits' in value:
        value['hits'] = [dict(item, resource=item['resource'].replace('repo:', 'repo:documents/', 1)) for item in value['hits']]
    return value
