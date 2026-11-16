"""Real file receipts must cover the requested current authorized identities."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import sqlite3

import pytest

from harness.app import create_app
from harness.config import Config
from harness.connectors.registry import ConnectorRegistry
from harness.core import Registry, Runtime
from harness.product.capability_pipeline import ProductCapabilityComposer
from harness.product.documents import DocumentProcessor, parse_document
from harness.product.file_scope import conversation_directory
from harness.product.file_subjects import (bind_file_scope, document_request, mentioned_files,
    requested_file_names, resolve_file_scope)
from harness.product.methodology_continuation import review_candidate
from harness.product.methodology_intent import classify_intent
from harness.product.methodology_review import MethodologyReview
from harness.product.methodology_reuse import AUTHORITY
from harness.product.store import ProductError

from test_documents import documents  # noqa: F401
from test_methodology_review import MemoryStore


TOOLS = ('file_inspect', 'file_read', 'file_search', 'file_write', 'execute_sql', 'harness_read_result')
DELIVERY = ' Les deux documents doivent être accessibles depuis cette conversation et leurs liens doivent correspondre aux fichiers réellement produits.'
EXTRACTION_SUMMARY = ('Rédige une synthèse courte de cette extraction pour un comité achats : résultats, '
    'règles de calcul, exclusions et contrôles réalisés. Ajoute un schéma Mermaid des flux depuis la collecte '
    "jusqu'aux tableaux d'exposition. Génère le PDF et son Markdown source avec titre et sous-titre, "
    'sans me demander une autorisation supplémentaire.' + DELIVERY)


@pytest.fixture
def files(documents, tmp_path):
    repository, store, session, jobs, denied = documents
    inputs = [repository.upload(session['id'], 'alice', name, data, name)
        for name, data in [('a.csv', b'id,amount\n1,10\n2,20\n'),
                           ('b.csv', b'id,amount\n1,10\n2,20\n3,30\n4,40\n5,50\n')]]
    processor = DocumentProcessor(repository, parser=parse_document)
    for job in jobs:
        processor.handle(job['payload'])
    attached = repository.prepare_message(session['id'], 'alice', [item['id'] for item in inputs])
    workspace = repository.config.workspace('main')
    private = conversation_directory(workspace.conversation_files_root, workspace.id,
        store.file_session_scope(session['id'], 'alice'))
    base = create_app(Config(private, tmp_path / 'runtime-state', compatibility=True,
        grants=('read', 'legacy')), connector_registry=ConnectorRegistry())
    binding = {'session_id': session['id'], 'task_id': 'task', 'user_id': 'alice',
        'workspace_id': 'main', 'role': 'main'}
    authority = SimpleNamespace(context=lambda *args: SimpleNamespace(permissions=frozenset()),
        config=SimpleNamespace(workspace=lambda value: workspace),
        bridge=SimpleNamespace(runtime=lambda value: base), record_dependencies=lambda *args: None)
    composer = ProductCapabilityComposer(binding, authority, None, None, session['id'], lambda *args: None)
    registry = Registry()
    for name in ('legacy.file_inspect', 'legacy.file_read'):
        registry.register(composer.build(base.registry.get(name)).capability)
    runtime = Runtime(registry, tmp_path / 'receipts.db', grants=('legacy', 'read'))

    def controller(text, attachments=attached, actor='alice', session_id=session['id'], memory=None):
        binding.update(user_id=actor, session_id=session_id, current_user_request=text,
            methodology_intent=classify_intent(text))
        bind_file_scope(binding, repository, session_id, actor, text, attachments)
        return MethodologyReview(memory or MemoryStore(), binding, text)

    def inspect_path(path):
        arguments = {'path': path}
        value = runtime.call('legacy.file_inspect', arguments)
        assert value.ok, value.to_dict()
        assert value.methodology['phase'] == 'observation'
        return {'call_id': value.call_id, 'name': 'legacy.file_inspect', 'arguments': arguments,
            'result': runtime.store.get_call(value.call_id)['result']}

    def inspect(index):
        return inspect_path(inputs[index]['path'])

    yield SimpleNamespace(repository=repository, store=store, inputs=inputs, attached=attached,
        denied=denied, binding=binding, runtime=runtime, controller=controller, inspect=inspect,
        session=session, private=private, inspect_path=inspect_path)
    runtime.store.close()
    base.store.close()


@pytest.mark.parametrize('text', [
    'Combien de lignes du fichier joint ?', 'Combien de lignes dans les fichiers joints ?',
    'Combien de lignes dans notre feuille Excel ?', 'How many rows in the attached files?',
    'How many rows in the file?',
])
def test_file_phrasings_select_document_measurements(text):
    assert classify_intent(text)['measurement_family'] == 'document'


@pytest.mark.parametrize('text', [
    'Analyse les montants des données puis crée un fichier CSV.',
    'Calcule les montants sans créer de fichier.',
    'Calculate the amounts in the database and create a file report.csv.',
    'Vérifie les données sans fichiers.',
])
def test_an_output_file_does_not_replace_the_requested_data_measurement_family(text):
    assert classify_intent(text)['measurement_family'] == 'data'


@pytest.mark.parametrize('text', [
    EXTRACTION_SUMMARY,
    'Résume cette extraction. Génère le PDF ; les liens doivent pointer vers les fichiers effectivement créés.',
    'Summarize this extraction. Generate a PDF; links must point to the generated files.',
])
def test_synthesis_deliverable_links_do_not_invent_source_file_targets(text):
    intent=classify_intent(text)
    assert intent['kind']=='documentation' and intent['reuse_requested']
    assert intent['empirical_required'] is False
    assert requested_file_names(text)==[]
    assert document_request(text,attached=True) is False


@pytest.mark.parametrize('text', [
    'Résume cette extraction à partir de a.csv.' + DELIVERY,
    'Résume cette extraction à partir des fichiers joints.' + DELIVERY,
    'Lis les fichiers réellement produits et inspecte leurs données.',
    'Compte les lignes dans les fichiers produits et donne leurs liens.',
    'Read the generated files and verify their amounts.',
    'Generate a PDF from input.csv; links must point to the generated files.',
    'Génère un PDF à partir des fichiers joints.' + DELIVERY,
    'Génère un PDF avec les fichiers joints.' + DELIVERY,
    'Generate a PDF with the attached files; links must point to the generated files.',
])
def test_input_references_and_requested_file_reads_survive_deliverable_words(text):
    assert document_request(text,attached=True) is True


@pytest.mark.parametrize('text', [
    'Résume cette extraction pour juillet 2026 et génère le PDF.',
    'Résume cette extraction puis calcule le montant moyen et génère le PDF.',
    'Résume cette extraction avec un nouveau montant et génère le PDF.',
    'Résume cette extraction avec de nouveaux contrôles et génère le PDF.',
    'Summarize this extraction with a new calculation and generate a PDF.',
])
def test_extraction_summary_does_not_exempt_a_new_window_metric_or_check(text):
    assert classify_intent(text)['empirical_required'] is True


@pytest.mark.parametrize('ending',['sans nouvelle mesure.','sans nouveaux contrôles.','without new measurements.'])
def test_explicitly_omitting_new_measurements_keeps_the_summary_reuse_boundary(ending):
    value=classify_intent('Résume cette extraction '+ending)
    assert value['reuse_requested'] and not value['empirical_required']


def test_new_summary_outputs_do_not_grow_the_input_scope_or_require_new_measurements(files):
    review=files.controller(EXTRACTION_SUMMARY,attachments=[])
    historical=files.inspect(0)
    historical['reuse_context']={'schema_version':1,'authority':AUTHORITY,'source_reexecuted':False}
    original=deepcopy(historical)
    before=review.evaluate([historical],available_tools=TOOLS,candidate='Les fichiers contrôlés ont deux lignes.')
    assert before['decision']=='complete' and not before['state']['empirical_required']
    assert before['state']['file_scope'] is None
    assert before['state']['reuse_of_prior_findings']['satisfied']
    artifacts=files.repository.artifacts
    artifacts.publish(files.session['id'],'alice','summary.md',b'# Summary\n','summary-md',path='output/summary.md')
    artifacts.publish(files.session['id'],'alice','summary.pdf',b'%PDF-1.7\n','summary-pdf',path='output/summary.pdf')
    after=review.evaluate([historical],available_tools=TOOLS,candidate='Les fichiers contrôlés ont deux lignes.')
    assert after['decision']=='complete' and after['state']['file_scope'] is None
    assert files.binding['methodology_file_scope_resolver']()['requested'] is False
    assert historical==original


def test_summary_with_explicit_input_still_checks_current_read_authority(files):
    question='Résume cette extraction à partir de a.csv.' + DELIVERY
    review=files.controller(question)
    historical=files.inspect(0)
    historical['reuse_context']={'schema_version':1,'authority':AUTHORITY,'source_reexecuted':False}
    assert review.evaluate([historical],available_tools=TOOLS)['decision']=='complete'
    assert review.evaluate([historical],available_tools=TOOLS)['state']['file_scope']['targets'][0]['path']==files.inputs[0]['path']
    files.denied.add(('alice','document.read'))
    with pytest.raises(ProductError) as denied:
        review.evaluate([historical],available_tools=TOOLS)
    assert denied.value.status==403


@pytest.mark.parametrize('text', [
    'Analyse les données SQL sans utiliser le fichier annexe.csv.',
    'N’utilise pas annexe.csv ; compte les lignes de la table client',
    "N'utilise pas le fichier annexe.csv ; compte les lignes de la table client",
    'Do not use annexe.csv; count rows in the client table.',
    'Count rows in the SQL table without reading annexe.csv.',
    'Count rows in SQL, not in annexe.csv.',
    'Analyse SQL sans lire les fichiers joints.',
])
def test_literal_file_exclusions_preserve_the_data_family_and_do_not_infer_attachments(text):
    assert requested_file_names(text) == []
    assert document_request(text, attached=True) is False
    assert classify_intent(text)['measurement_family'] == 'data'


@pytest.mark.parametrize('text', [
    'Compte les lignes dans a.csv mais pas dans b.csv',
    'Count rows in a.csv but not in b.csv',
    'Compare a.csv, excluding b.csv.',
    'Combien de lignes dans a.csv sans lire @{b.csv} ?',
])
def test_only_positive_literal_names_become_requested_file_targets(text):
    assert requested_file_names(text) == ['a.csv']


@pytest.mark.parametrize('text', [
    'Combien de lignes dans a.csv mais pas dans b.csv ?',
    'Combien de lignes dans les fichiers joints sans lire b.csv ?',
    'How many rows in the attached files excluding b.csv?',
])
def test_excluded_attachment_is_not_read_or_needed_to_complete_the_allowed_file(files,monkeypatch,text):
    review=files.controller(text)
    original=files.repository.metadata
    def metadata(identity,actor):
        assert identity != files.inputs[1]['id'], 'An excluded attachment must not be resolved'
        return original(identity,actor)
    monkeypatch.setattr(files.repository,'metadata',metadata)
    first=files.inspect(0)
    verdict=review.evaluate([first],available_tools=TOOLS)
    assert verdict['decision']=='complete'
    assert [target['path'] for target in verdict['state']['file_scope']['targets']]==[files.inputs[0]['path']]
    with files.store.db() as database:
        transactional=files.binding['methodology_file_scope_in_transaction'](database)
    assert transactional==verdict['state']['file_scope']


def test_negative_file_only_request_never_reads_attachment_metadata_in_a_sql_scope(files,monkeypatch):
    text='N’utilise pas a.csv ; compte les lignes de la table client'
    files.controller(text)
    monkeypatch.setattr(files.repository,'metadata',lambda *args:pytest.fail('Excluded file metadata was read'))
    monkeypatch.setattr(files.repository,'list',lambda *args,**kwargs:pytest.fail('No file inventory was requested'))
    assert files.binding['methodology_intent']['measurement_family']=='data'
    assert files.binding['methodology_file_scope_resolver']()['requested'] is False
    with files.store.db() as database:
        assert files.binding['methodology_file_scope_in_transaction'](database)['requested'] is False


def test_literal_exclusion_lists_remove_all_named_attachments_without_guessing_another_file(files):
    scope=resolve_file_scope(files.repository,files.session['id'],'alice',
        'Combien de lignes dans les fichiers joints sauf a.csv et b.csv ?',files.attached)
    assert scope['requested'] and not scope['complete'] and scope['targets']==[]


@pytest.fixture
def sql_receipt(files,tmp_path):
    from harness.connectors import default_registry
    from harness.knowledge.context import KnowledgeContext
    path=tmp_path/'local-sqlite-source.db'
    with sqlite3.connect(path) as database:
        database.executescript('CREATE TABLE client(id INTEGER); INSERT INTO client VALUES(1),(2); '
                              'CREATE TABLE other(id INTEGER); INSERT INTO other VALUES(1),(2),(3);')
    base=create_app(Config(tmp_path,tmp_path/'sql-state',compatibility=True,grants=('legacy','read'),
        sources={'business':{'driver':'sqlite','location':str(path)}}),connector_registry=default_registry())
    base.data_service.refresh('business')
    context=KnowledgeContext('tenant','main','alice',frozenset({'business'}),frozenset(),
        session_id=files.session['id'],task_id='task',caller='model')
    workspace=SimpleNamespace(id='main')
    authority=SimpleNamespace(context=lambda *args:context,
        config=SimpleNamespace(workspace=lambda value:workspace,catalog_refresh=SimpleNamespace(policies=(),interval_seconds=0)),
        bridge=SimpleNamespace(runtime=lambda value:base),record_dependencies=lambda *args:None)
    composer=ProductCapabilityComposer(files.binding,authority,None,None,files.session['id'],lambda *args:None)
    registry=Registry()
    for name in ('legacy.execute_sql','legacy.describe_schema'):
        registry.register(composer.build(base.registry.get(name)).capability)
    runtime=Runtime(registry,tmp_path/'sql-receipts.db',grants=('legacy',))
    def measure(table='client',*,metadata=False):
        name='legacy.describe_schema' if metadata else 'legacy.execute_sql'
        arguments={'db':'business','schema':'main','table':table} if metadata else {
            'db':'business','sql':'SELECT COUNT(*) FROM main.'+table}
        value=runtime.call(name,arguments)
        assert value.ok,value.to_dict()
        return {'call_id':value.call_id,'name':name,'arguments':arguments,
            'result':runtime.store.get_call(value.call_id)['result']}
    yield measure
    runtime.store.close();base.store.close()


@pytest.mark.parametrize('first_family',['file','sql'])
def test_explicit_mixed_sql_table_and_csv_require_both_real_scoped_measurements(files,sql_receipt,first_family):
    tools=(*TOOLS,'describe_schema')
    review=files.controller('Compare le nombre de lignes de la table client avec a.csv.',attachments=[files.attached[0]])
    csv=files.inspect(0)
    sql=sql_receipt()
    first=csv if first_family=='file' else sql
    incomplete=review.evaluate([first],available_tools=tools,candidate='La table client et a.csv contiennent 2 lignes.')
    assert incomplete['decision']!='complete' and incomplete['blocking_business']
    if first_family=='file':
        pending=next(item for item in incomplete['pending'] if item['kind']=='data_observation')
        assert 'execute_sql' in pending['available_tools']
    completed=review.evaluate([csv,sql],available_tools=tools,candidate='Les deux sources contiennent 2 lignes.')
    assert completed['decision']=='complete'
    assert completed['state']['data_coverage']['client']['count']
    assert {item['call_id'] for item in completed['state']['coverage_support']['count']}=={csv['call_id'],sql['call_id']}


def test_other_sql_table_and_schema_metadata_do_not_cover_the_requested_table(files,sql_receipt):
    review=files.controller('Compare le nombre de lignes de la table client avec a.csv.',attachments=[files.attached[0]])
    csv=files.inspect(0)
    wrong=sql_receipt('other')
    metadata=sql_receipt(metadata=True)
    value=review.evaluate([csv,wrong,metadata],available_tools=(*TOOLS,'describe_schema'))
    assert value['decision']!='complete' and not value['state']['data_coverage']['client']['count']


def test_a_csv_tableau_does_not_introduce_a_sql_dataset_obligation(files):
    review=files.controller('Compte les lignes du tableau CSV a.csv.',attachments=[files.attached[0]])
    completed=review.evaluate([files.inspect(0)],available_tools=TOOLS)
    assert completed['decision']=='complete' and completed['state']['data_coverage']=={}


def test_mentions_keep_exact_names_and_paths_without_absorbing_prose():
    assert mentioned_files('Compare a.csv et b.csv puis "achats été.xlsx" et @{devis clients.csv}.') == [
        'devis clients.csv', 'achats été.xlsx', 'a.csv', 'b.csv']


def test_another_real_file_does_not_discharge_the_requested_count(files):
    review = files.controller('Combien de lignes dans b.csv ?')
    wrong = files.inspect(0)
    value = review.evaluate([wrong], available_tools=TOOLS, candidate='Le fichier contient 2 lignes.')
    assert value['decision'] == 'continue'
    assert value['state']['coverage'] == {'observation': False, 'count': False}
    pending = next(item for item in value['pending'] if item['kind'] == 'empirical')
    assert pending['actions'][0]['arguments']['path'] == files.inputs[1]['path']
    assert 'execute_sql' not in pending['available_tools']
    right = files.inspect(1)
    completed = review.evaluate([wrong, right], available_tools=TOOLS)
    assert completed['decision'] == 'complete'
    assert completed['state']['coverage_support']['count'][0]['call_id'] == right['call_id']


@pytest.mark.parametrize('text', [
    'Combien de lignes dans les fichiers joints ?', 'Combien de lignes dans a.csv et b.csv ?',
    'How many rows in the attached files?', 'Combien de lignes ?',
])
def test_every_requested_file_needs_its_own_measurement(files, text):
    review = files.controller(text)
    first = files.inspect(0)
    partial = review.evaluate([first], available_tools=TOOLS)
    assert partial['decision'] == 'continue'
    assert partial['state']['coverage']['count'] is False
    assert len(partial['state']['file_coverage']) == 2
    second = files.inspect(1)
    complete = review.evaluate([first, second], available_tools=TOOLS)
    assert complete['decision'] == 'complete'
    assert all(unit['count'] for unit in complete['state']['file_coverage'].values())


def test_explicit_file_selection_does_not_require_an_unmentioned_attachment(files):
    review = files.controller('Combien de lignes dans a.csv ?')
    assert review.evaluate([files.inspect(0)], available_tools=TOOLS)['decision'] == 'complete'


def test_a_generic_file_request_without_typed_selection_does_not_choose_from_observations(files):
    review = files.controller('Combien de lignes du fichier joint ?', attachments=[])
    value = review.evaluate([files.inspect(0), files.inspect(1)], available_tools=TOOLS)
    assert value['decision'] == 'partial'
    assert value['state']['file_scope']['targets'] == []
    assert any(item['kind'] == 'file_scope' for item in value['pending'])
    assert not any(item['actions'] for item in value['pending'])


def test_unknown_request_with_attachments_does_not_guess_a_file_analysis(files):
    review = files.controller('Et du coup ?')
    assert files.binding['methodology_intent']['measurement_family'] == 'data'
    value = review.evaluate([], available_tools=TOOLS, candidate='Précisez la question à vérifier.')
    assert value['decision'] == 'complete'
    assert value['state']['file_scope'] is None


def test_current_scope_rejects_revoked_document_rights_even_with_existing_receipts(files):
    review = files.controller('Combien de lignes dans a.csv ?')
    receipt = files.inspect(0)
    files.denied.add(('alice', 'document.read'))
    with pytest.raises(ProductError) as failed:
        review.evaluate([receipt], available_tools=TOOLS)
    assert failed.value.code == 'document_permission_denied'


def test_revocation_after_the_initial_file_scope_read_cannot_publish_a_success(files, monkeypatch):
    memory = MemoryStore()
    review = files.controller('Combien de lignes dans a.csv ?', memory=memory)
    receipt = files.inspect(0)
    resolver = files.binding['methodology_file_scope_resolver']
    def revoked_after_read():
        scope = resolver()
        files.denied.add(('alice', 'document.read'))
        return scope
    monkeypatch.setitem(files.binding, 'methodology_file_scope_resolver', revoked_after_read)
    with pytest.raises(ProductError):
        review.evaluate([receipt], available_tools=TOOLS)
    assert memory.events == []


def test_other_actor_or_conversation_cannot_resolve_private_attachment_identities(files):
    for actor, session in [('bob', files.session['id']), ('alice', 'unavailable')]:
        with pytest.raises(ProductError):
            resolve_file_scope(files.repository, session, actor, 'Combien de lignes ?', files.attached)


def test_duplicate_name_needs_the_typed_selection(files):
    original = files.inputs[0]
    newer = files.repository.upload(files.session['id'], 'alice', 'a.csv', b'id\n99\n', 'newer')
    ambiguous = resolve_file_scope(files.repository, files.session['id'], 'alice', 'Combien de lignes dans a.csv ?')
    assert not ambiguous['complete'] and ambiguous['targets'] == []
    selected = resolve_file_scope(files.repository, files.session['id'], 'alice', 'Combien de lignes dans a.csv ?', [original])
    assert selected['targets'][0]['sha256'] == original['sha256']
    assert newer['sha256'] not in str(selected)


def test_historical_reuse_is_scoped_to_every_current_file_identity(files):
    first_review = files.controller('Combien de lignes dans a.csv ?')
    receipt = files.inspect(0)
    assert first_review.evaluate([receipt], available_tools=TOOLS)['decision'] == 'complete'
    historical = deepcopy(receipt)
    historical['reuse_context'] = {'schema_version': 1, 'authority': AUTHORITY, 'source_reexecuted': False}
    for text, expected in [('Résume le nombre de lignes déjà vérifié dans a.csv.', True),
                           ('Résume le nombre de lignes déjà vérifié dans b.csv.', False)]:
        review = files.controller(text)
        verdict = review.evaluate([historical], available_tools=TOOLS, candidate='Le fichier contient 2 lignes.')
        assert verdict['state']['reuse_of_prior_findings']['satisfied'] is expected
        if not expected:
            assert verdict['decision'] != 'complete'


def test_a_changed_current_digest_does_not_reuse_the_old_file_receipt(files, monkeypatch):
    review = files.controller('Combien de lignes dans a.csv ?')
    receipt = files.inspect(0)
    resolver = files.binding['methodology_file_scope_resolver']
    def changed():
        value = resolver()
        value['targets'][0]['sha256'] = 'f' * 64
        return value
    monkeypatch.setitem(files.binding, 'methodology_file_scope_resolver', changed)
    verdict = review.evaluate([receipt], available_tools=TOOLS)
    assert verdict['decision'] != 'complete' and not verdict['state']['coverage']['count']


def test_api_and_native_continuations_use_the_same_file_review(files):
    review = files.controller('Combien de lignes dans b.csv ?')
    receipt = files.inspect(0)
    files.binding['review_final'] = lambda text: review.evaluate([receipt], available_tools=TOOLS, candidate=text)
    async def run():
        value = await review_candidate(files.binding, 'Le fichier contient 2 lignes.')
        assert value['decision'] != 'complete' and value['blocking_business']
    asyncio.run(run())


@pytest.mark.parametrize('delivery',['',DELIVERY])
def test_output_revision_is_resolved_from_the_current_publication_not_the_old_receipt(files,delivery):
    path = 'output/report.csv'
    old_bytes, new_bytes = b'id\n1\n', b'id\n1\n2\n3\n'
    artifacts = files.repository.artifacts
    first = artifacts.publish(files.session['id'], 'alice', 'report.csv', old_bytes, 'output-one', path=path)
    (files.private / path).write_bytes(old_bytes)
    review = files.controller('Combien de lignes dans output/report.csv ?'+delivery, attachments=[])
    receipt = files.inspect_path(path)
    assert review.evaluate([receipt], available_tools=TOOLS)['decision'] == 'complete'
    second = artifacts.publish(files.session['id'], 'alice', 'report.csv', new_bytes, 'output-two',
        path=path, previous_sha256=first['sha256'])
    assert second['path_version'] == first['path_version'] + 1
    changed = review.evaluate([receipt], available_tools=TOOLS)
    assert changed['decision'] != 'complete' and not changed['state']['coverage']['count']
    historical = deepcopy(receipt)
    historical['reuse_context'] = {'schema_version': 1, 'authority': AUTHORITY, 'source_reexecuted': False}
    resumed = files.controller('Résume les lignes déjà vérifiées dans output/report.csv.'+delivery, attachments=[])
    assert resumed.evaluate([historical], available_tools=TOOLS)['state']['reuse_of_prior_findings']['satisfied'] is False
    (files.private / path).write_bytes(new_bytes)
    refreshed = files.inspect_path(path)
    assert review.evaluate([receipt, refreshed], available_tools=TOOLS)['decision'] == 'complete'


def test_named_mcp_and_result_reader_preserve_file_scope_without_reexecuting_a_measurement(files):
    from mcp.shared.memory import create_connected_server_and_client_session
    from harness.core import StoreError
    from harness.transports.mcp import make_server
    from mcp_result_helpers import restore_result

    review = files.controller('Combien de lignes dans b.csv ?')
    def authorize(name, arguments=None):
        try:
            files.repository._access(files.session['id'], 'alice', 'document.read')
        except ProductError as error:
            raise StoreError(error.code, str(error)) from None
    server = make_server(files.runtime, actor_id='alice', validate_authority=authorize)
    async def run():
        async with create_connected_server_and_client_session(server) as client:
            received = await client.call_tool('file_inspect', {'path': files.inputs[0]['path']})
            result = await restore_result(client, received)
            assert result['ok']
            receipt = {'call_id': result['call_id'], 'name': 'legacy.file_inspect',
                'arguments': {'path': files.inputs[0]['path']},
                'result': files.runtime.store.get_call(result['call_id'])['result']}
            before = deepcopy(receipt['result'])
            page = await restore_result(client, await client.call_tool('harness_read_result', {
                'result_id': result['call_id'], 'path': '/data/source_files'}))
            assert page['ok'] and page['data']['source_reexecuted'] is False
            assert page['data']['content'][0]['path'] == files.inputs[0]['path']
            assert review.evaluate([receipt], available_tools=TOOLS)['decision'] != 'complete'
            assert files.runtime.store.get_call(result['call_id'])['result'] == before
            with files.runtime.store._lock:
                count = files.runtime.store._connection.execute(
                    "SELECT count(*) FROM calls WHERE capability='legacy.file_inspect'").fetchone()[0]
            assert count == 1
            files.denied.add(('alice', 'document.read'))
            denied = await restore_result(client, await client.call_tool('harness_read_result', {
                'result_id': result['call_id'], 'path': '/data/source_files'}))
            assert not denied['ok'] and denied['error']['code'] == 'document_permission_denied'
    asyncio.run(run())


def test_concurrent_output_publication_before_review_exit_invalidates_the_old_scope(files, monkeypatch):
    from harness.core import StoreError
    path = 'output/concurrent.csv'
    artifacts = files.repository.artifacts
    first = artifacts.publish(files.session['id'], 'alice', 'concurrent.csv', b'id\n1\n', 'old-head', path=path)
    (files.private / path).write_bytes(b'id\n1\n')
    memory = MemoryStore()
    review = files.controller('Combien de lignes dans output/concurrent.csv ?', attachments=[], memory=memory)
    receipt = files.inspect_path(path)
    resolver = files.binding['methodology_file_scope_resolver']
    publications = []
    def published_after_read():
        scope = resolver()
        if not publications:
            publications.append(artifacts.publish(files.session['id'], 'alice', 'concurrent.csv',
                b'id\n1\n2\n', 'new-head', path=path, previous_sha256=first['sha256']))
        return scope
    monkeypatch.setitem(files.binding, 'methodology_file_scope_resolver', published_after_read)
    with pytest.raises(StoreError) as failure:
        review.evaluate([receipt], available_tools=TOOLS)
    assert failure.value.code == 'file_scope_changed' and memory.events == []
