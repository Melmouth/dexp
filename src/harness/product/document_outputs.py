"""Versioned conversation publications behind the existing file tools and MCP."""
from __future__ import annotations

from dataclasses import replace
from copy import deepcopy
import hashlib
import mimetypes
import os
from pathlib import Path
import re
import stat
from types import SimpleNamespace

from harness.compat.artifacts import _directory
from harness.core import Capability, StoreError

from .artifacts import artifact_dto
from .documents import ExtractionError, _page, isolated_parse, parse_document
from .store import ProductError

_WRITE = 'legacy.file_write'
_RENDER = 'document.render'
_SHA = r'[a-f0-9]{64}'
_MD_LIMIT = 1024 * 1024
FILE_PUBLICATIONS = frozenset({'legacy.file_write', 'legacy.file_join', 'legacy.export_query_to_file'})


def _path(value, *, output=False):
    if not isinstance(value, str) or not value or len(value) > 1024 or '\\' in value:
        raise StoreError('invalid_document_path', 'Choisissez un chemin de document de la conversation.')
    path = Path(value)
    if (path.is_absolute() or not path.parts or any(part.startswith('.') for part in path.parts)
            or any(ord(char) < 32 for char in value)):
        raise StoreError('invalid_document_path', 'Choisissez un chemin de document de la conversation.')
    if output and path.parts[0] != 'output':
        path = Path('output') / path
    if len(path.parts) < 2 or path.parts[0] not in ('input', 'output'):
        raise StoreError('invalid_document_path', 'Choisissez un document dans input/ ou output/.')
    return path


def text_write(arguments):
    return ('content' in arguments and isinstance(arguments.get('path'), str)
            and Path(arguments['path']).suffix.lower() in {'.md', '.txt'})


def document_detail(name, arguments):
    raw=arguments.get('path','.')
    if not isinstance(raw,str):
        return False
    path = Path(raw)
    parts = path.parts
    if name==_RENDER or name in FILE_PUBLICATIONS or 'input' in parts:
        return True
    if name in ('repository.list','repository.search'):
        return not parts or 'output' in parts
    return 'output' in parts


def _safe_file(root, path, limit):
    with _directory(root, path.parts[:-1]) as folder:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise StoreError('invalid_document_path', 'Ce chemin ne désigne pas un document.')
            data = stream.read(limit + 1)
    if len(data) > limit:
        raise StoreError('document_too_large', 'Ce document dépasse la taille admise.')
    return data


def render_contract(handler, prepare=None):
    from harness.results import output_schema_for
    return Capability(_RENDER,
        'Produire et publier un PDF à partir d’un Markdown de la conversation déjà partagé ou publié. '
        'Le rendu intègre les diagrammes Mermaid. Pour créer le Markdown, utiliser file_write.',
        handler, read_only=False, permission='document.render', mutation_class='artifact',
        prepare_action=prepare, output_schema=output_schema_for(_RENDER),
        input_schema={'type': 'object', 'required': ['source_path'],
            'additionalProperties': False, 'properties': {
                'source_path': {'type': 'string', 'minLength': 1, 'maxLength': 1024},
                'source_sha256': {'type': 'string', 'minLength': 64, 'maxLength': 64},
                'name': {'type': 'string', 'minLength': 5, 'maxLength': 255},
                'title': {'type': 'string', 'minLength': 1, 'maxLength': 255},
                'subtitle': {'type': 'string', 'maxLength': 240},
                'theme': {'type': 'string', 'enum': ['bleu', 'vert', 'rouge', 'jaune', 'violet', 'orange']},
            }})


def render_descriptor():
    return render_contract(None).describe()


class DocumentOutputs:
    def __init__(self, repository, binding, session_id, root, validate=None):
        self.repository = repository
        self.artifacts = repository.artifacts
        self.session = session_id
        self.actor = binding['user_id']
        self.task = binding['task_id']
        self.binding = binding
        self.root = root
        self.validate = validate

    def require(self, permission, *, write=False):
        try:
            self.repository._access(self.session, self.actor, permission, write=write)
        except ProductError as error:
            raise StoreError(error.code, error.message) from None

    def authorize(self, name, arguments):
        if name == _RENDER:
            self.require('document.render', write=True)
            self.require('document.read')
        elif name in FILE_PUBLICATIONS:
            self.require('document.write', write=True)
        elif name.startswith(('repository.','legacy.file_')) and document_detail(name, arguments):
            self.require('document.read')

    def _head(self, path):
        with self.repository.store.read_db() as db:
            row = db.execute("""SELECT * FROM private_artifacts WHERE session_id=? AND path=?
                AND status='ready' ORDER BY path_version DESC LIMIT 1""",
                (self.session, path.as_posix())).fetchone()
        return dict(row) if row is not None else None

    def _registered_bytes(self, path, digest):
        with self.repository.store.read_db() as db:
            return db.execute("""SELECT 1 FROM private_artifacts WHERE session_id=? AND path=?
                AND sha256=? AND status='ready'""", (self.session, path.as_posix(), digest)).fetchone() is not None

    def file_state(self, root, relative, *, copy_to=None):
        """Freeze canonical output versions; never adopt an unregistered physical edit."""
        from harness.compat.file_actions import _state
        if Path(root) != self.root:
            raise StoreError('document_scope_denied', 'Le fichier est hors de cette conversation.')
        if (relative.parts[0] == 'input' and len(relative.parts) == 2
                and re.fullmatch(r'[a-f0-9]{32}\.(?:csv|xlsx|md|pdf)', relative.name)):
            try:
                row, data = self.repository.content(relative.stem, self.actor)
                if row['session_id'] != self.session or 'input/' + row['id'] + '.' + row['format'] != relative.as_posix():
                    raise StoreError('document_scope_denied', 'Ce document appartient à une autre conversation.')
                if copy_to is not None:
                    copy_to.parent.mkdir(parents=True, exist_ok=True)
                    with copy_to.open('xb') as target:
                        target.write(data)
                return row['sha256']
            except ProductError as error:
                raise StoreError(error.code, error.message) from None
        head = self._head(relative) if relative.parts[0] == 'output' else None
        physical = _state(root, relative)
        if head is None or (physical is not None and not self._registered_bytes(relative, physical)):
            return _state(root, relative, copy_to=copy_to) if copy_to is not None else physical
        self.require('document.read')
        _, data = self.artifacts.read(head['id'], self.actor)
        if copy_to is not None:
            copy_to.parent.mkdir(parents=True, exist_ok=True)
            with copy_to.open('xb') as target:
                target.write(data)
        self.require('document.read')
        return head['sha256']

    def automatic_authorization(self, name, arguments):
        """Only a new output or a publication with retained history is frictionless."""
        from harness.compat.file_actions import _paths, _state
        if name == _RENDER:
            source = _path(arguments['source_path'])
            path = _path(arguments.get('name') or source.stem + '.pdf', output=True)
        elif name == _WRITE and text_write(arguments):
            path = _path(arguments['path'], output=True)
        elif name in FILE_PUBLICATIONS:
            _, path = _paths(self.root, name.removeprefix('legacy.'), arguments)
        else:
            return False
        if path.parts[0] != 'output':
            return False
        physical = _state(self.root, path)
        return physical is None or self._registered_bytes(path, physical)

    def publish_file(self, name, arguments, path, staged, expected, context):
        """Publish the worker's result directly; physical originals remain untouched."""
        self.require('document.write', write=True)
        with staged.open('rb') as source:
            data = source.read(self.artifacts.maximum + 1)
        if len(data) > self.artifacts.maximum:
            raise StoreError('document_too_large', 'Ce document dépasse la taille admise.')
        try:
            return self._publish(path, data, context,
                lambda: self.validate('legacy.' + name, arguments),
                previous_sha256=expected[path.as_posix()], legacy_sha256=expected[path.as_posix()],
                expected_files=expected)
        except ProductError as error:
            raise StoreError(error.code, error.message) from None
        except OSError:
            raise StoreError('document_storage_unavailable', 'La publication du document a échoué.') from None

    def _output(self, path, sha=None, *, include_content=True):
        self.require('document.read')
        with self.repository.store.read_db() as db:
            fields = 'id,sha256,name,bytes'
            statement = f"""SELECT {fields} FROM private_artifacts WHERE session_id=? AND path=? AND status='ready'"""
            parameters = (self.session, path.as_posix())
            if sha is not None:
                statement += ' AND sha256=?'
                parameters += (sha,)
            selected = db.execute(statement + ' ORDER BY path_version DESC LIMIT 1', parameters).fetchone()
            if selected is None:
                # Outputs produced before provenance was introduced are matched
                # against their original receipt, using the bytes and the name.
                # A file written outside the publication flow is never adopted.
                try:
                    data = _safe_file(self.root, path, min(self.artifacts.maximum, 64 * _MD_LIMIT))
                except FileNotFoundError:
                    data = None
                digest = hashlib.sha256(data).hexdigest() if data is not None else None
                selected = db.execute(f"""SELECT {fields} FROM private_artifacts WHERE session_id=? AND path IS NULL
                    AND name=? AND sha256=? AND status='ready' ORDER BY created_at DESC,id DESC LIMIT 1""",
                    (self.session, path.name, digest)).fetchone() if digest and sha in (None, digest) else None
        if selected is None:
            raise StoreError('document_version_unavailable', 'Cette version publiée du document est introuvable.')
        if not include_content:
            self.require('document.read')
            return dict(selected), None
        row, data = self.artifacts.read(selected['id'], self.actor)
        if row['session_id'] != self.session:
            raise StoreError('document_scope_denied', 'Ce document appartient à une autre conversation.')
        self.require('document.read')
        return row, data

    def _source(self, path, sha=None, *, include_content=True):
        self.require('document.read')
        if path.suffix.lower() != '.md':
            raise StoreError('invalid_pdf_source', 'Le PDF doit être produit à partir d’une version Markdown.')
        if path.parts[0] == 'input':
            if len(path.parts) != 2 or not re.fullmatch('[a-f0-9]{32}\\.md', path.name):
                raise StoreError('invalid_pdf_source', 'Choisissez le chemin d’une pièce jointe Markdown.')
            row = self.repository.metadata(path.stem, self.actor)
            if row['session_id'] != self.session or row['path'] != path.as_posix():
                raise StoreError('document_scope_denied', 'Ce document appartient à une autre conversation.')
            if sha not in (None, row['sha256']):
                raise StoreError('document_version_unavailable', 'Cette version publiée du document est introuvable.')
            data = None
            if include_content:
                row, data = self.repository.content(row['id'], self.actor)
        else:
            row, data = self._output(path, sha, include_content=include_content)
        if row['bytes'] > _MD_LIMIT:
            raise StoreError('document_too_large', 'Le rendu PDF accepte au plus 1 Mio de Markdown.')
        return row, data

    def _publish(self, path, data, context, validate, *, source=None, source_is_input=False,
                 expected_files=None, **precondition):
        context.check_cancelled()
        source = source or {}
        permission = 'document.render' if path.suffix.lower()=='.pdf' else 'document.write'

        def commit_guard(db):
            from .read_evaluation import fresh
            from .turn_authority import require_turn_identity
            if self.repository.store.is_postgres:
                db.lock_resources([('registry','product-administration'),('identity',self.actor)],shared=True)
                db.lock_resources([('artifact_path', self.session, value)
                    for value in sorted({path.as_posix(), *(expected_files or {})}) if value.startswith('output/')])
            context.check_cancelled()
            require_turn_identity(self.repository.store,self.binding)
            session = db.execute('SELECT binding_id,workspace_id FROM sessions WHERE id=?',
                                 (self.session,)).fetchone()
            if session is None or session['binding_id']!=self.binding['binding_id']:
                raise StoreError('binding_expired', 'Cette liaison a changé.')
            with fresh():
                actor=SimpleNamespace(user_id=self.actor)
                self.repository.authorize_action(actor,session['workspace_id'],permission)
                if permission=='document.render':
                    self.repository.authorize_action(actor,session['workspace_id'],'document.read')
                for value, expected in (expected_files or {}).items():
                    if not value.startswith('output/'):
                        continue
                    head = db.execute("""SELECT sha256 FROM private_artifacts WHERE session_id=? AND path=?
                        AND status='ready' ORDER BY path_version DESC LIMIT 1""", (self.session, value)).fetchone()
                    if head is not None and head['sha256'] != expected:
                        raise StoreError('file_version_conflict', 'Un document a changé depuis la préparation de cette opération.')

        row = self.artifacts.publish(self.session, self.actor, path.name, data, context.call_id,
            task_id=self.task, path=path.as_posix(),
            media_type=mimetypes.guess_type(path.name)[0] or 'application/octet-stream',
            source_document_id=source.get('id') if source_is_input else None,
            source_artifact_id=None if source_is_input else source.get('id'),
            source_sha256=source.get('sha256'), validate=validate, commit_guard=commit_guard, **precondition)
        return artifact_dto(row)

    def wrap_write(self, capability, validate):
        previous = capability.handler
        permissions = capability.action_permissions
        previous_prepare = capability.prepare_action
        schema = deepcopy(capability.input_schema)

        def prepare(arguments):
            if (capability.name == 'legacy.export_query_to_file'
                    and arguments.get('max_rows', 0) > 5_000_000):
                raise StoreError('export_row_limit', 'Un export accepte au plus 5 000 000 de lignes.')
            if (capability.name == 'legacy.export_query_to_file'
                    and arguments.get('max_rows', 0) > 500_000):
                # The product policy authorizes generated documents. Keep the
                # worker's independent row, byte, SQL and timeout limits intact.
                arguments = dict(arguments, confirm_large_export=True)
            prepared = previous_prepare(arguments) if previous_prepare else arguments
            if (not text_write(prepared) and self.automatic_authorization(capability.name, prepared)):
                # Only an isolated working copy is replaced. Published versions
                # and user-owned physical files are never overwritten here.
                prepared = dict(prepared, overwrite=True)
            return prepared

        schema['properties']['overwrite']['description'] = (
            'Le service le prépare pour une nouvelle version non destructive d’une sortie publiée. '
            'Un fichier utilisateur non publié reste protégé par ses contrôles d’écrasement.')

        if capability.name == 'legacy.export_query_to_file':
            schema['properties']['confirm_large_export']['description'] = (
                'Compatibilité interne : le service le renseigne pour les grands exports dans ses plafonds ; '
                'aucun accord supplémentaire n’est demandé pour créer le document.')
            schema['properties']['max_rows']['description'] = (
                'Plafond des lignes exportées ; les limites de taille et de temps du service restent applicables. '
                'Le résultat précise toute troncature.')

        def required(arguments):
            other = permissions(arguments) if permissions else ()
            return (*other, 'document.write')

        def write(arguments, context):
            if capability.name != _WRITE or not text_write(arguments):
                return previous(arguments, context)
            try:
                path = _path(arguments['path'], output=True)
                if path.parts[0] != 'output':
                    raise StoreError('invalid_document_path', 'Choisissez une destination dans output/.')
                data = arguments['content'].encode('utf-8')
                if b'\x00' in data or len(data) > _MD_LIMIT:
                    raise StoreError('invalid_markdown', 'Le Markdown doit être du texte UTF-8 de 1 Mio au maximum.')
                prior = arguments.get('expected_sha256')
                if prior is not None and not re.fullmatch(_SHA, prior):
                    raise StoreError('invalid_document_version', 'Fournissez l’empreinte de la version à remplacer.')
                legacy_sha = None
                try:
                    legacy_sha = hashlib.sha256(_safe_file(self.root, path, _MD_LIMIT)).hexdigest()
                except FileNotFoundError:
                    pass
                artifact = self._publish(path, data, context, lambda: validate(_WRITE, arguments),
                    previous_sha256=prior, legacy_sha256=legacy_sha)
                value = {'artifact': artifact, 'path': artifact['path'], 'bytes': artifact['bytes'],
                         'sha256': artifact['sha256'], 'replaced': prior is not None, 'format': 'text_artifact'}
                context.record_evidence(value, source=_WRITE, resources=['artifact:' + artifact['id']])
                return value
            except ProductError as error:
                raise StoreError(error.code, error.message) from None
            except OSError:
                raise StoreError('document_storage_unavailable', 'La publication du Markdown a échoué.') from None

        descriptions = {
            _WRITE: 'Créer un document texte avec path/content (.md/.txt), ou transformer CSV/Excel avec ops_json/ops_file. Plans déclaratifs : partition_sheets (un groupe par onglet et synthèse), gestion multi-onglets, consolidation interne, pivot/unpivot, conversions explicites, conditions et mise en forme. Consulter file_inspect puis le contrat fermé de ops_json ; expected_sha256 sélectionne exactement la source inspectée. Aucun script arbitraire.',
            'legacy.file_join': 'Joindre deux fichiers autorisés : how=inner|left|right|outer. Conserver les entrées et publier le résultat dans un document distinct.',
            'legacy.export_query_to_file': 'Exporter une requête SQL de lecture vers un document : format=csv|xlsx, cohérent avec l’extension. Restituer chemin, volume et troncature. Les plafonds de lignes, de taille et de temps du service restent applicables.',
        }
        return replace(capability, handler=write, prepare_action=prepare, input_schema=schema,
            action_permissions=required, description=(
            descriptions[capability.name] + '\nLes sorties de cette conversation sont publiées et versionnées dans output/ '
            'sans accord supplémentaire pour une création ou une nouvelle version non destructive. '
            'Les fichiers fournis restent immuables. Pour du texte Markdown ou TXT, utiliser path et content ; '
            'une nouvelle version textuelle conserve la condition expected_sha256. Un fichier physique '
            'existant non publié ne peut pas être modifié sans les contrôles applicables. '
            'Pour enrichir un XLSX, utiliser le classeur existant comme path : ses autres onglets sont conservés. '
            'Créer plusieurs onglets et les remplir dans un seul plan atomique ; le paramètre sheet cible un onglet existant.'))

    def render_capability(self, validate):
        def prepare(arguments):
            try:
                if arguments.get('source_sha256') is not None and not re.fullmatch(_SHA, arguments['source_sha256']):
                    raise StoreError('invalid_document_version', 'Fournissez l’empreinte de la version à rendre.')
                row, _ = self._source(_path(arguments['source_path']), arguments.get('source_sha256'),
                                      include_content=False)
                return dict(arguments, source_sha256=row['sha256'])
            except ProductError as error:
                raise StoreError(error.code, error.message) from None
            except OSError:
                raise StoreError('document_storage_unavailable', 'La source Markdown est indisponible.') from None

        def render(arguments, context):
            from .pdf import PdfRenderError, render_pdf
            path = _path(arguments['source_path'])
            name = arguments.get('name') or path.stem + '.pdf'
            if (Path(name).name != name or not name.lower().endswith('.pdf') or name.startswith('.')
                    or '\\' in name or any(ord(char) < 32 for char in name)):
                raise StoreError('invalid_pdf_name', 'Donnez un nom de fichier se terminant par .pdf.')
            try:
                source, data = self._source(path, arguments['source_sha256'])
                result = render_pdf(data.decode('utf-8-sig'),
                    title=arguments.get('title') or Path(source['name']).stem,
                    subtitle=arguments.get('subtitle', ''), theme=arguments.get('theme', 'bleu'))
                item = self._publish(Path('output') / name, result, context,
                    lambda: validate(_RENDER, arguments), source=source, source_is_input=path.parts[0] == 'input')
            except ProductError as error:
                raise StoreError(error.code, error.message) from None
            except PdfRenderError as error:
                raise StoreError(error.code, str(error)) from None
            except UnicodeDecodeError:
                raise StoreError('document_invalid_encoding', 'La source doit être encodée en UTF-8.') from None
            except OSError:
                raise StoreError('document_storage_unavailable', 'La publication du PDF a échoué.') from None
            value = {'artifact': item, 'path': item['path'], 'source_sha256': source['sha256']}
            context.record_evidence(value, source=_RENDER, resources=['artifact:' + item['id']])
            return value

        return render_contract(render, prepare)

    def intercept(self, name, arguments, context):
        value = arguments.get('path')
        if not isinstance(value, str):
            return False, None
        candidate = Path(value)
        if candidate.is_absolute():
            if not candidate.is_relative_to(self.root):
                return False, None
            candidate = candidate.relative_to(self.root)
        formats = {'.md', '.pdf', '.txt'} | ({'.csv'} if name == 'repository.read' else set())
        if not candidate.parts or candidate.parts[0] != 'output' or candidate.suffix.lower() not in formats:
            return False, None
        path = _path(candidate.as_posix())
        try:
            row, data = self._output(path)
            kind = path.suffix.lower()[1:]
            result = {'path': path.as_posix(), 'format': kind, 'sha256': row['sha256'],
                      'bytes': row['bytes'], 'name': row['name']}
            if name == 'repository.read':
                if kind not in {'md', 'txt', 'csv'}:
                    raise StoreError('invalid_document_format', 'Utilisez file_read pour lire le texte du PDF.')
                start = arguments.get('start', 1)
                lines = arguments.get('lines', 100)
                content = data.decode('utf-8-sig').splitlines()
                excerpt = '\n'.join(content[start-1:start-1+lines])
                result.update(resource='repo:' + path.as_posix(), start=start, total_lines=len(content),
                              text=excerpt[:24_000], truncated=len(excerpt)>24_000 or start-1+lines<len(content))
            elif name != 'legacy.file_inspect':
                parsed = parse_document(data,'md') if kind in {'md','txt'} else isolated_parse(data,kind)
                segments = parsed['segments']
                limit = min(arguments.get('limit', 50), 100)
                offset = arguments.get('offset', 0)
                _page(limit, offset)
                if name == 'legacy.file_search':
                    query = arguments['query'].casefold()
                    segments = [segment for segment in segments if query in segment['text'].casefold()]
                # Limit context independently of the number of returned segments.
                page, chars = [], 0
                for segment in segments[offset:offset + limit]:
                    chars += len(segment['text'])
                    if page and chars > 24_000:
                        break
                    page.append(segment)
                result.update(segments=page, truncated=parsed['truncated'],
                              next_offset=offset + len(page) if offset + len(page) < len(segments) else None)
            context.record_evidence(result, source=name, resources=['artifact:' + row['id']])
            return True, result
        except ProductError as error:
            raise StoreError(error.code, error.message) from None
        except ExtractionError as error:
            raise StoreError(error.code, 'Ce document ne dispose pas de texte exploitable.') from None
        except OSError:
            raise StoreError('document_storage_unavailable', 'Le document publié est indisponible.') from None

    def repository_collection(self, name, arguments, context, previous):
        """Extend existing repository list/search with virtual published paths."""
        parent=Path(arguments.get('path','.'))
        if parent.parts and parent.parts[0]!='output':
            return previous(arguments,context)
        if any(part.startswith('.') for part in parent.parts):
            return previous(arguments,context)
        self.require('document.read')
        prefix='output/' if not parent.parts else parent.as_posix()+'/'
        limit=arguments.get('limit',100 if name=='repository.list' else 20)
        maximum=limit+1 if name=='repository.list' else 101
        with self.repository.store.read_db() as db:
            published=db.execute("""SELECT a.id,a.path,a.bytes FROM private_artifacts a
                WHERE a.session_id=? AND a.status='ready'
                AND (a.path=? OR substr(a.path,1,?)=?)
                AND NOT EXISTS (SELECT 1 FROM private_artifacts newer WHERE newer.session_id=a.session_id
                    AND newer.path=a.path AND newer.status='ready' AND newer.path_version>a.path_version)
                ORDER BY a.path LIMIT ?""",(self.session,parent.as_posix(),len(prefix),prefix,maximum)).fetchall()
        if not published:
            return previous(arguments,context)
        physical=self.root/parent
        if physical.exists():
            result=previous(arguments,context)
        elif name=='repository.list':
            result={'files':[],'truncated':False}
        else:
            result={'hits':[],'scanned':0,'truncated':False}
        shadowed={item['path'] for item in published}
        if name=='repository.list':
            files=[{'path':row['path'],'bytes':row['bytes']} for row in published]
            files.extend(item for item in result['files'] if item['path'] not in shadowed)
            return {'files':files[:limit],'truncated':result['truncated'] or len(files)>limit}
        query=arguments['query'].casefold()
        hits=[]
        scanned=consumed=0
        truncated=len(published)==maximum
        for row in published[:100]:
            if Path(row['path']).suffix.lower() not in {'.md', '.txt', '.csv'}:
                continue
            consumed+=row['bytes']
            if consumed>8*_MD_LIMIT:
                truncated=True
                break
            _,data=self.artifacts.read(row['id'],self.actor)
            scanned+=1
            for number,line in enumerate(data.decode('utf-8-sig').splitlines(),1):
                if query in line.casefold():
                    hits.append({'resource':'repo:'+row['path'],'line':number,'text':line[:500]})
                    if len(hits)==limit:
                        return {'hits':hits,'scanned':scanned+result['scanned'],'truncated':True}
        hits.extend(hit for hit in result['hits'] if hit['resource'].removeprefix('repo:') not in shadowed)
        self.require('document.read')
        return {'hits':hits[:limit],'scanned':scanned+result['scanned'],
                'truncated':truncated or result['truncated'] or len(hits)>limit}
