"""Requested file identities, resolved by the server under current read authority.

Only selected identities leave the resolver. Conversation inventories, source
contents and another actor's files never become methodology context. A filename
mention selects a target; a producer's verified path and digest supply evidence.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import PurePosixPath
import re


MAX_TARGETS = 32
MAX_DOCUMENTS = 2000
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_FILE = re.compile(r"(?<![\w/])(?:[\w.-]+/)*[\w.-]+\.(?:csv|xlsx|md|pdf)\b", re.IGNORECASE)
_QUOTED = re.compile(r'["`«]([^"`»\r\n]{1,255}\.(?:csv|xlsx|md|pdf))["`»]', re.IGNORECASE)
_REFERENCE = re.compile(r"@\{((?:\\.|[^}\\\r\n]){1,1024})\}")
_DOCUMENTS = re.compile(
    r"\b(?:fichiers?|files?|classeurs?|feuilles?\s+excel|workbooks?|spreadsheets?|"
    r"(?:attached|uploaded)\s+(?:files?|documents?)|pi[èe]ces?\s+jointes?)\b", re.IGNORECASE)
_EXCLUSION = re.compile(
    r"(?:\b(?:sans|without)\s+(?:(?:utiliser|lire|consulter|ouvrir|analyser|using|reading|use|read|opening)\s+)?"
    r"|\b(?:n['’]|ne\s+)(?:utilise[rz]?|lis|lisez|consulte[rz]?|ouvre[rz]?|analyse[rz]?)\s+(?:pas|jamais)\s+"
    r"|\b(?:do\s+not|don't|never)\s+(?:use|read|open|inspect|query|analy[sz]e)\s+"
    r"|\b(?:pas|not)\s+(?:(?:dans|in|from|sur|on)\s+)?"
    r"|\b(?:excluding|exclude|except|sauf|hors|excluant)\s+)"
    r"(?:(?:le|la|les|un|une|des|ce|ces|the|this|these|any|aucuns?|aucunes?)\s+)?"
    r"(?:(?:fichiers?|documents?|classeurs?|files?|workbooks?)\s+)?"
    r"(?:(?:joints?|jointes?|attached|uploaded)\s+)?$", re.IGNORECASE)
_FILE_LIST = re.compile(r"\s*(?:,|et|and|ou|or|&)\s*", re.IGNORECASE)
_TABLE_SUBJECT = re.compile(r"\btable\s+[`\"]?([A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*){0,2})\b[`\"]?", re.IGNORECASE)


def scope_fingerprint(scope):
    return hashlib.sha256(json.dumps(scope, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def publication_scope_changed(binding, text, verdict):
    """A cached candidate verdict cannot authorize a different current file head."""
    state = verdict.get('state') or {}
    reviewed = state.get('file_scope')
    if not isinstance(reviewed, dict) or reviewed.get('requested') is not True:
        return False
    expected = state.get('file_scope_fingerprint')
    return (expected != scope_fingerprint(reviewed)
        or expected != scope_fingerprint(scope_for_binding(binding, text)))


@dataclass(frozen=True)
class FilePublicationPrecondition:
    """One connection owns current IAM, identity, file heads and final commit."""
    binding: dict
    reviewed: dict
    expected: str
    resolve: object
    admin: object
    store: object

    @property
    def shared_resources(self):
        return (('identity', self.binding['user_id']), ('registry', 'connections'),
                ('registry', 'product-administration'))

    def __call__(self, database):
        from .store import ProductError
        from .turn_authority import turn_deadline

        actor, workspace, session = (self.binding[key] for key in ('user_id', 'workspace_id', 'session_id'))
        effective = self.admin.require_in_transaction(database, actor, workspace, 'document.read')
        if not {'connection.use', 'conversation.execute'} <= effective['permissions']:
            raise ProductError('permission_denied', 'Vos droits actuels ne permettent plus cette publication.', 403)
        connection = self.binding.get('connection_id')
        if connection and connection not in effective['connections']:
            raise ProductError('connection_denied', 'Cette connexion n’est plus autorisée.', 403)
        self.store._artifact_access(database, session, actor, write=True,
            iam_in_transaction=self.admin.require_in_transaction)
        if connection:
            self.store._connection_scope_in_db(database,actor,workspace,connection)
        current = database.execute('SELECT binding_id FROM sessions WHERE id=?', (session,)).fetchone()
        if current is None or current['binding_id'] != self.binding['binding_id']:
            raise ProductError('binding_expired', 'La liaison de cette conversation a changé.', 409)
        revoked = database.execute('SELECT before_time FROM revoked_users WHERE user_id=?', (actor,)).fetchone()
        if revoked and self.binding.get('principal_issued_at', 0) <= revoked['before_time']:
            raise ProductError('identity_revoked', 'Votre connexion a été révoquée.', 401)
        if self.store.clock() >= turn_deadline(self.binding):
            raise ProductError('deadline_exceeded', 'Le travail a atteint son échéance serveur.', 409)
        if self.expected != scope_fingerprint(self.reviewed) or self.expected != scope_fingerprint(self.resolve(database)):
            raise ProductError('file_scope_changed',
                'Les documents ont changé avant la publication. Relisez leur version actuelle.', 409)


def publication_precondition(binding, verdict, admin, store):
    state = verdict.get('state') or {}
    reviewed = state.get('file_scope')
    if not isinstance(reviewed, dict) or reviewed.get('requested') is not True:
        return None
    resolve = binding.get('methodology_file_scope_in_transaction')
    if not callable(resolve):
        from .store import ProductError
        raise ProductError('file_scope_unverifiable', 'Le périmètre documentaire ne peut pas être vérifié.', 409)
    return FilePublicationPrecondition(dict(binding), deepcopy(reviewed),
        state.get('file_scope_fingerprint'), resolve, admin, store)


def _file_mentions(text):
    masked = text
    mentions = []
    for pattern in (_REFERENCE, _QUOTED):
        matches = list(pattern.finditer(masked))
        mentions.extend((match.start(), match.end(), re.sub(r"\\([}\\])", r"\1", match[1])) for match in matches)
        for match in reversed(matches):
            masked = masked[:match.start()] + " " * (match.end() - match.start()) + masked[match.end():]
    mentions.extend((match.start(), match.end(), match[0]) for match in _FILE.finditer(masked))
    return mentions


def mentioned_files(text):
    """Literal file references only; prose and provider responses grant nothing."""
    return list(dict.fromkeys(name for _, _, name in _file_mentions(text)))


def _file_exclusions(text):
    """Mask only bounded literal negative selectors, without interpreting prose.

    A directly excluded name wins over another occurrence of that same name.
    Simple comma/and lists retain the selector; clause boundaries end it.
    """
    mentions = sorted(_file_mentions(text))
    excluded, spans = set(), []
    previous_end, previous_negative = 0, False
    for start, end, name in mentions:
        lower = max(0, start - 200)
        selector = _EXCLUSION.search(text[lower:start])
        negative = bool(selector or previous_negative and _FILE_LIST.fullmatch(text[previous_end:start]))
        if negative:
            excluded.add(name.casefold())
            spans.append((lower + selector.start() if selector else start, end))
        previous_end, previous_negative = end, negative
    # A negative generic selector also suppresses the attachment fallback.
    for match in _DOCUMENTS.finditer(text):
        lower = max(0, match.start() - 200)
        selector = _EXCLUSION.search(text[lower:match.start()])
        if selector:
            spans.append((lower + selector.start(), match.end()))
    spans.extend((start, end) for start, end, name in mentions if name.casefold() in excluded)
    characters = list(text)
    for start, end in spans:
        characters[start:end] = ' ' * (end - start)
    return ''.join(characters), excluded, bool(spans)


def _output_reference(prefix):
    from .methodology_intent import normalized

    value = normalized(prefix)
    action = re.search(r"\b(?:cree\w*|gener\w*|export\w*|ecri\w*|produi\w*|create|generate|write|produce)\b[^.;\n]{0,80}$", value)
    return bool(action and not re.search(r"\b(?:a partir des?|depuis|avec|from|using|with|source|joints?|jointes?|attached|uploaded)\b", action[0]))


def _output_delivery_reference(text, start, end):
    """A link to a produced deliverable does not select its contents as input."""
    from .methodology_intent import normalized

    prefix, suffix = normalized(text[:start]), normalized(text[end:])
    routing = re.search(r"\b(?:liens?|links?|urls?)\b[^.;\n]{0,100}"
        r"\b(?:correspond\w*|point\w*|refer\w*|match\w*)\b[^.;\n]{0,60}$", prefix)
    if not routing:
        return False
    clause = re.split(r'[.;\n]', prefix)[-1]
    if re.search(r"\b(?:lis|lisez|lire|inspect\w*|analy\w*|compte[rz]?|count|mesur\w*|"
            r"measure|calcule[rz]?|calculate|compare[rz]?|read)\b", clause):
        return False
    return bool(re.match(r"\s+(?:(?:reellement|effectivement|actually)\s+)?"
        r"(?:produit\w*|cree\w*|genere\w*|exporte\w*|produced|created|generated|exported)\b", suffix)
        or re.search(r"\b(?:produced|created|generated|exported)\s+$", prefix))


def requested_file_names(text):
    text, excluded, _ = _file_exclusions(text)
    return [name for name in mentioned_files(text) if name.casefold() not in excluded
        and any(not _output_reference(text[:match.start()])
            for match in re.finditer(re.escape(name), text, re.IGNORECASE))]


def textual_file_scope(text):
    """Input file references; merely requesting a file output does not select it."""
    from .methodology_intent import normalized

    text, _, _ = _file_exclusions(text)
    if requested_file_names(text) or _REFERENCE.search(text):
        return True
    value = normalized(text)
    for match in _DOCUMENTS.finditer(value):
        prefix = value[:match.start()]
        if (re.search(r'\b(?:attached|uploaded|pieces? jointes?)\b', match[0])
                or re.match(r'\s+(?:joints?|jointes?)\b', value[match.end():])):
            return True
        if _output_delivery_reference(value, match.start(), match.end()):
            continue
        if not _output_reference(prefix) and not re.search(r"\b(?:sans|without|no)\s+(?:aucun\w*\s+|any\s+|de\s+)?$", prefix):
            return True
    return False


def document_request(text, *, attached=False):
    from .methodology_intent import classify_intent, normalized

    intent = classify_intent(text)
    value = normalized(text)
    explicit = textual_file_scope(text)
    _, _, exclusions = _file_exclusions(text)
    # An attachment alone does not reinterpret an unknown request or a request
    # explicitly aimed at database data. Its typed selection can resolve an
    # otherwise unqualified analytical question such as "Combien de lignes ?".
    database = bool(re.search(r"\b(?:sql|postgres|base de donnees|database|table|schema)\b|data://", value))
    return explicit or bool(attached and not exclusions and intent['kind'] == 'analysis' and not database)


def mixed_data_subjects(text):
    """Only explicit dataset/table references add a second measurement family."""
    from .methodology_intent import classify_intent
    intent=classify_intent(text)
    if not textual_file_scope(text) or not (intent['empirical_required'] or
            intent['reuse_requested'] and intent['reuse_requires_measurement']):
        return []
    text, _, _ = _file_exclusions(text)
    subjects=[]
    for match in re.finditer(r'data://[^\s,;()]+',text):
        if not _EXCLUSION.search(text[max(0,match.start()-200):match.start()]):
            subjects.append(match[0].rstrip('.'))
    stop={'csv','xlsx','with','avec','dans','from','in','the','le','la','les','file','fichier'}
    for match in _TABLE_SUBJECT.finditer(text):
        if match[1].casefold() not in stop and not _EXCLUSION.search(text[max(0,match.start()-200):match.start()]):
            subjects.append(match[1])
    subjects=list(dict.fromkeys(subjects))
    if not subjects and re.search(r'\b(?:SQL|database|base de donn[ée]es)\b',text,re.IGNORECASE):
        return ['unresolved_sql_scope']
    return subjects if len(subjects)<=MAX_TARGETS and all(len(item)<=1024 for item in subjects) else ['unresolved_data_scope']


def matches_data_subject(subject, resources):
    from harness.data.sources import parse_resource
    if subject.startswith('data://'):
        return subject in resources
    parts=subject.split('.')
    for resource in resources:
        if not isinstance(resource,str) or not resource.startswith('data://'):
            continue
        try:source,namespace,name=parse_resource(resource)
        except ValueError:continue
        coordinate=[source,namespace,name]
        if coordinate[-len(parts):]==parts:
            return True
    return False


def _path(value):
    if not isinstance(value, str) or not value or len(value) > 1024 or "\\" in value:
        return None
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or any(ord(char) < 32 for char in value):
        return None
    return path.as_posix()


def _target(item):
    path, digest = _path(item.get('path')), item.get('sha256')
    if path is None or not isinstance(digest, str) or not _SHA.fullmatch(digest):
        return None
    return {'key': path, 'path': path, 'sha256': digest,
        'name': item.get('name') or PurePosixPath(path).name,
        **{field: item[field] for field in ('id', 'version', 'path_version') if field in item}}


def _scope(targets=(), unresolved=(), *, requested=True, data_subjects=()):
    targets = list({item['key']: item for item in targets}.values())
    unresolved = list(dict.fromkeys(unresolved))
    if len(targets) > MAX_TARGETS:
        targets = []
        unresolved.append('file_target_limit_exceeded')
    return {'schema_version': 1, 'requested': requested,
        'authority': 'current_authorized_file_scope', 'targets': targets,
        'unresolved': unresolved, 'complete': bool(targets) and not unresolved,
        'data_subjects':list(data_subjects)}


def _destination_clause(text):
    from .methodology_intent import normalized
    matches=list(re.finditer(r'\b(?:ajout\w*|inser\w*|add|insert)\b[^.!?\n]{0,100}'
        r'\b(?:(?:au|dans (?:le|ce)) classeur|(?:to|into) (?:the|this|that) workbook)\b',normalized(text)))
    return matches[-1] if matches else None


def _destination_names(text):
    """An existing named workbook to amend is distinct from a new output name."""
    from .methodology_intent import normalized
    names=[]
    _,excluded,_=_file_exclusions(text)
    for name in mentioned_files(text):
        if name.casefold() in excluded or PurePosixPath(name).suffix.lower()!='.xlsx':continue
        for found in re.finditer(re.escape(name),text,re.IGNORECASE):
            prefix=normalized(text[:found.start()])
            clause=_destination_clause(prefix)
            if clause and not prefix[clause.end():].strip(' \t`"«'):
                names.append(name);break
    return names


def _requested_input_names(text):
    from .methodology_intent import normalized
    names=[]
    for name in requested_file_names(text):
        for found in re.finditer(re.escape(name),text,re.IGNORECASE):
            prefix=normalized(text[:found.start()])
            clause=_destination_clause(prefix)
            destination=clause and not prefix[clause.end():].strip(' \t`"«')
            if not destination and not _output_reference(prefix):
                names.append(name);break
    return names


def scope_roles(scope, text):
    """Only an explicit amendment clause separates a workbook destination.

    A workbook explicitly requested as an input retains its input obligations,
    even when the same workbook will receive the resulting control sheet.
    """
    if not scope['targets'] or not _destination_clause(text):return scope
    scope=deepcopy(scope)
    names=set(_destination_names(text))
    workbooks=[target for target in scope['targets']
        if PurePosixPath(target['path']).suffix.lower()=='.xlsx'
        and (not names or names.intersection({target['path'],target['name']}))]
    if len(workbooks)!=1:
        scope['unresolved']=list(dict.fromkeys([*scope['unresolved'],'file_destination_ambiguous']))
        scope['complete']=False
        return scope
    explicit_inputs=set(_requested_input_names(text))
    for target in scope['targets']:
        target['role']=('input_destination' if explicit_inputs.intersection({target['path'],target['name']})
            else 'destination') if target is workbooks[0] else 'input'
    return scope


def _transaction_document(row):
    value = dict(row)
    return value | {'path': 'input/' + value['id'] + '.' + value['format']}


def _transaction_metadata(database, session_id, identity):
    row = database.execute("SELECT id,session_id,name,format,sha256,version FROM conversation_documents "
        "WHERE id=? AND session_id=? AND upload_status='ready'", (identity, session_id)).fetchone()
    if row is None:
        from .store import ProductError
        raise ProductError('document_scope_denied', 'Une pièce jointe est indisponible dans cette conversation.', 403)
    return _transaction_document(row)


def _transaction_listing(database, session_id, *, limit, offset):
    rows = database.execute("SELECT id,session_id,name,format,sha256,version FROM conversation_documents "
        "WHERE session_id=? AND upload_status='ready' ORDER BY created_at,id LIMIT ? OFFSET ?",
        (session_id, limit + 1, offset)).fetchall()
    outputs = []
    if offset == 0:
        outputs = [dict(row) for row in database.execute("""SELECT p.id,p.name,p.path,p.path_version,p.sha256
            FROM private_artifacts p WHERE p.session_id=? AND p.status='ready' AND p.path IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM private_artifacts n WHERE n.session_id=p.session_id
                AND n.path=p.path AND n.status='ready' AND n.path_version>p.path_version)
            ORDER BY p.path LIMIT ?""", (session_id, MAX_DOCUMENTS + 1)).fetchall()]
    return {'documents': [_transaction_document(row) for row in rows[:limit]], 'outputs': outputs,
        'next_offset': offset + limit if len(rows) > limit else None}


def resolve_file_scope(repository, session_id, actor, text, attached=(), *, database=None, antecedent=None):
    """Read current authorized metadata, pinning document IDs and output heads."""
    if not document_request(text, attached=bool(attached)):
        return _scope(requested=False)
    def result_scope(*args,**kwargs):
        return scope_roles(_scope(*args,data_subjects=mixed_data_subjects(text),**kwargs),text)
    input_names = _requested_input_names(text)
    names = list(dict.fromkeys([*input_names,*_destination_names(text)]))
    _, excluded, _ = _file_exclusions(text)
    if len(names) > MAX_TARGETS:
        return result_scope(unresolved=['file_target_limit_exceeded'])
    selected = []
    # Frozen attachment descriptors came from prepare_message. Re-resolve their
    # IDs now, rather than trusting paths/hashes in a checkpoint or prompt.
    for item in attached:
        if excluded.intersection(str(item.get(key, '')).casefold() for key in ('id', 'path', 'name')):
            continue
        current = (repository.metadata(item['id'], actor) if database is None
            else _transaction_metadata(database, session_id, item['id']))
        if current.get('session_id') != session_id:
            from .store import ProductError
            raise ProductError('document_scope_denied', 'Une pièce jointe appartient à une autre conversation.', 403)
        selected.append(current)
    inherited, inherited_unresolved = [], []
    if not input_names:
        from .file_antecedents import reference_kind
        kind = reference_kind(text) or {}
        if not selected and antecedent is not None and (not names or kind.get('plural') or kind.get('singular')):
            paths=[path for path in antecedent['paths'] if not excluded.intersection(
                (path.casefold(),PurePosixPath(path).name.casefold()))]
            from .file_antecedents import current_output_heads
            if not paths:outputs=[]
            elif database is None:
                repository._access(session_id,actor,'document.read')
                with repository.store.read_db() as connection:
                    outputs=current_output_heads(connection,session_id,paths)
                repository._access(session_id,actor,'document.read')
            else:
                outputs=current_output_heads(database,session_id,paths)
            inherited=list(filter(None,(_target(item) for item in outputs)))
            missing=set(paths)-{target['path'] for target in inherited}
            inherited_unresolved=antecedent['unresolved']+sorted(missing)
        else:inherited=list(filter(None,(_target(item) for item in selected)))
        if not names:
            return result_scope(inherited,inherited_unresolved or ([] if inherited else ['requested_file_identity_unresolved']))
    inventory, offset = [], 0
    while True:
        page = (repository.list(session_id, actor, limit=100, offset=offset) if database is None
            else _transaction_listing(database, session_id, limit=100, offset=offset))
        inventory.extend(page['documents'])
        if offset == 0:
            # Outputs retain history. Only the current version for each path
            # may discharge a request for that path's current contents.
            heads = {}
            for item in page.get('outputs', ()):
                path = item.get('path')
                if path and item.get('path_version', 0) >= heads.get(path, {}).get('path_version', -1):
                    heads[path] = item
            inventory.extend(heads.values())
        if len(inventory) > MAX_DOCUMENTS:
            return result_scope(unresolved=['authorized_file_resolution_limit'])
        offset = page.get('next_offset')
        if offset is None:
            break
        if offset >= MAX_DOCUMENTS:
            return result_scope(unresolved=['authorized_file_resolution_limit'])
    targets, unresolved = inherited, inherited_unresolved
    for name in names:
        def matches(item):
            return name in {item.get('name'), item.get('path'), item.get('id')}
        candidates = [item for item in selected if matches(item)] or [item for item in inventory if matches(item)]
        candidates = {item['id']: item for item in candidates}
        if not candidates and (path := _path(name)) and not path.startswith(('input/', 'output/')):
            # A literal path may address the separate shared-files port. It is
            # supported only by a fresh, verified receipt for that exact path;
            # the document catalogue cannot attest its current digest.
            targets.append({'key': path, 'path': path, 'name': name})
            continue
        if len(candidates) != 1:
            unresolved.append(name)
            continue
        target = _target(next(iter(candidates.values())))
        if target is None:
            unresolved.append(name)
        else:
            targets.append(target)
    return result_scope(targets, unresolved)


def bind_file_scope(binding, repository, session_id, actor, text, attached=()):
    """Install one shared native/API resolver; never serialize a full inventory."""
    frozen = deepcopy(list(attached))
    antecedent=None
    if not frozen and not _requested_input_names(text) and document_request(text):
        from .file_antecedents import previous_outputs
        masked,_,_=_file_exclusions(text)
        antecedent=previous_outputs(repository,session_id,actor,binding.get('task_id'),masked,limit=MAX_TARGETS)
    binding['methodology_file_scope_resolver'] = lambda: resolve_file_scope(
        repository, session_id, actor, text, frozen,antecedent=antecedent)
    binding['methodology_file_scope_in_transaction'] = lambda database: resolve_file_scope(
        repository, session_id, actor, text, frozen, database=database,antecedent=antecedent)
    if document_request(text, attached=bool(frozen)):
        binding['methodology_intent']['measurement_family'] = 'document'


def scope_for_binding(binding, text):
    resolver = binding.get('methodology_file_scope_resolver')
    if callable(resolver):
        return resolver()
    if not document_request(text):
        return _scope(requested=False)
    # Standalone runtimes have no conversation catalogue. Explicit relative
    # paths still select exact producer identities, never a different filename.
    names = list(dict.fromkeys([*_requested_input_names(text),*_destination_names(text)]))
    targets = [{'key': path, 'path': path, 'name': path} for name in names if (path := _path(name))]
    return scope_roles(_scope(targets, [] if targets else ['requested_file_identity_unresolved'],
        data_subjects=mixed_data_subjects(text)),text)


def matched_targets(scope, record, *, claim='observation', records=()):
    """Match verified receipt sources, preserving both path and expected version."""
    from harness.compat.semantics import resolve
    from .analytical_contract import result_observation

    if claim == 'relation_effects':
        from .file_relations import relationship_targets
        return relationship_targets(scope,record,records)
    result = record.get('result') or {}
    semantic = resolve(record['name'], (result.get('methodology') or {}).get('capability_semantics'))
    if semantic.family != 'document' or result.get('ok') is not True:
        return set()
    data = result.get('data')
    if not isinstance(data, dict):
        return set()
    observation = result_observation(semantic, data)
    if not observation.get('measured'):
        return set()
    subjects = set(observation['subjects'])
    sources = data.get('source_files')
    if not isinstance(sources, list):
        return set()
    sources = [item for item in sources if isinstance(item, dict)
        and item.get('resource') in subjects and isinstance(item.get('sha256'), str)
        and _SHA.fullmatch(item['sha256']) and _path(item.get('path'))]
    # A combined transformation of A+B does not prove the individual row count
    # or amount of A and B. Per-file obligations need per-file measurements.
    if len(sources) != 1:
        return set()
    source = sources[0]
    return {target['key'] for target in scope['targets']
        if _path(source['path']) == target['path']
        and (not target.get('sha256') or source['sha256'] == target['sha256'])}


def published_destinations(scope, record):
    """A successful current-head publication observes the destination only.

    This attests neither the original inputs' counts nor the correctness of
    calculations in the published workbook.
    """
    from harness.compat.semantics import resolve
    result = record.get('result') or {}
    data = result.get('data')
    if (result.get('ok') is not True or result.get('error')
            or result.get('cached') is True or result.get('replayed') is True
            or not isinstance(data, dict) or data.get('format') != 'file_result'
            or data.get('error') or data.get('executed') is False
            or data.get('command') not in {'write', 'join'}):
        return set()
    semantic = resolve(record['name'], (result.get('methodology') or {}).get('capability_semantics'))
    publication = data.get('publication')
    if semantic.family != 'document' or semantic.role != 'artifact' or not isinstance(publication, dict):
        return set()
    return {target['key'] for target in scope['targets'] if target.get('role') in {'destination','input_destination'}
        and target.get('sha256') and _path(publication.get('path')) == target['path']
        and publication.get('sha256') == target['sha256']}


def file_actions(scope, available, *, missing=()):
    """Executable, scoped reads; amount calculations stay declarative file work."""
    actions = []
    for target in scope['targets']:
        if missing and target['key'] not in missing:
            continue
        name = 'file_inspect' if 'file_inspect' in available else 'file_read' if 'file_read' in available else None
        if name:
            actions.append({'name': name, 'arguments': {'path': target['path']},
                'purpose': 'observe_requested_file', 'automatic': False})
    return actions


def scoped_prior_support(records, intent, statement_shape, scope):
    """Historical reuse must cover every requested current file identity too."""
    from .methodology_reuse import prior_support

    if not scope['requested']:
        return prior_support(records, intent, statement_shape)
    units = {}
    for target in scope['targets']:
        selected = [record for record in records if target.get('sha256')
            and target['key'] in matched_targets(scope, record)]
        units[target['key']] = prior_support(selected, intent, statement_shape)
    data_units={}
    for subject in scope.get('data_subjects',[]):
        selected=[]
        for record in records:
            result=record.get('result') or {}
            metadata=result.get('methodology') or {}
            review=metadata.get('review') or {}
            resources=set(review.get('focus_subjects',()))
            for statement in review.get('statement_observations',()):
                shape=statement_shape(record,statement) if isinstance(statement,dict) else None
                if shape:resources.update(shape['subjects'])
            if matches_data_subject(subject,resources):selected.append(record)
        data_units[subject]=prior_support(selected,intent,statement_shape)
    all_units=[*units.values(),*data_units.values()]
    combined = prior_support([], intent, statement_shape)
    combined.update(available=any(unit['available'] for unit in all_units),
        satisfied=scope['complete'] and all(unit['satisfied'] for unit in all_units),
        coverage={claim: scope['complete'] and all(unit['coverage'].get(claim) for unit in all_units)
            for claim in combined['coverage']},
        references=list({item['call_id']: item for unit in all_units
            for item in unit['references']}.values()),
        file_coverage={key: unit['coverage'] for key, unit in units.items()},
        data_coverage={key:unit['coverage'] for key,unit in data_units.items()})
    return combined
