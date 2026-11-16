"""Binary measured file inputs remain distinct from a workbook destination."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.compat.file_worker import FileExecution
from harness.product.file_subjects import scope_fingerprint, scope_roles, scope_for_binding
from harness.product.methodology_intent import classify_intent
from harness.product.methodology_review import MethodologyReview
from harness.product.store import ProductError
from test_documents import documents  # noqa: F401
from test_file_subjects import files  # noqa: F401
from test_file_antecedents import batch, bind, publish, PROMPT
from test_methodology_review import MemoryStore


TOOLS = ('file_inspect', 'file_read', 'file_write', 'file_join', 'harness_read_result')
CLI = Path(__file__).resolve().parents[2] / 'src/harness/files/cli.py'


def executed_join(files, monkeypatch, items, current):
    monkeypatch.setenv('HARNESS_REPO_ROOT', str(files.private))
    left, right, workbook = [files.private / item['path'] for item in items[:3]]
    arguments = {'path': str(left), 'right': str(right), 'output': str(workbook),
        'output_sheet': 'Control', 'left_key': 'id', 'right_key': 'id', 'how': 'outer', 'overwrite': True}
    execution = FileExecution(SimpleNamespace(_FILE_CLI_PATH=str(CLI)), 'file_join', arguments, files.private)
    text = execution.run('join', str(left), ['--right', str(right), '--output', str(workbook),
        '--output-sheet', 'Control', '--left-key', 'id', '--right-key', 'id', '--how', 'outer', '--overwrite'], 30)
    assert not text.startswith('❌'), text
    data = execution.result(text)
    head = publish(files, current, items[2]['path'], workbook.read_bytes(), 'joined-head', previous=items[2])
    data['publication'] = {'path': head['path'], 'sha256': head['sha256']}
    return {'call_id': 'joined', 'name': 'legacy.file_join', 'arguments': arguments,
        'result': {'ok': True, 'data': data, 'methodology': {'phase': 'observation'}}}


def controller(files, text=PROMPT):
    return MethodologyReview(MemoryStore(), files.binding, text)


@pytest.mark.parametrize('text', [PROMPT, 'Reconcile these files and add a control sheet to the workbook.'])
def test_two_actual_joined_inputs_and_published_destination_have_different_requirements(files, monkeypatch, text):
    _, items = batch(files);current, resolve = bind(files, text)
    scope = resolve()
    assert [target['role'] for target in scope['targets']] == ['input', 'input', 'destination']
    joined = executed_join(files, monkeypatch, items, current)
    original = deepcopy(joined)
    value = controller(files, text).evaluate([joined], available_tools=TOOLS)
    assert value['decision'] == 'complete', value
    assert value['state']['coverage'] == {'observation': True, 'relation_effects': True}
    coverage = value['state']['file_coverage']
    assert coverage[items[2]['path']] == {'observation': True}
    assert all(coverage[item['path']]['relation_effects'] for item in items[:2])
    assert value['state']['file_relationship_scope']['status'] == 'supported'
    assert value['state']['business_correctness_certified'] is False
    assert value['state']['coverage_support']['relation_effects'][0]['call_id'] == 'joined'
    assert joined == original


def test_join_never_discharges_individual_counts_or_amounts(files, monkeypatch):
    text = 'Rapproche ces fichiers, compte les lignes et calcule les montants. Ajoute au classeur un onglet de contrôle.'
    _, items = batch(files);current, _ = bind(files, text)
    joined = executed_join(files, monkeypatch, items, current)
    value = controller(files, text).evaluate([joined], available_tools=TOOLS)
    assert value['decision'] != 'complete'
    assert value['state']['coverage']['relation_effects']
    assert not value['state']['coverage']['count'] and not value['state']['coverage']['amount']
    assert value['state']['file_coverage'][items[2]['path']] == {'observation': True}


@pytest.mark.parametrize('change', ['input_head', 'destination_head', 'cached', 'failed', 'partial', 'other_input'])
def test_incomplete_stale_or_unrelated_receipts_cannot_close_the_file_group(files, monkeypatch, change):
    _, items = batch(files);current, resolve = bind(files)
    joined = executed_join(files, monkeypatch, items, current)
    if change.endswith('_head'):
        index = 0 if change == 'input_head' else 2
        head = next(target for target in resolve()['targets'] if target['path'] == items[index]['path'])
        publish(files, current, head['path'], b'changed bytes', 'changed-head', previous=head)
    elif change == 'cached':joined['result']['cached'] = True
    elif change == 'failed':joined['result']['ok'] = False
    elif change == 'partial':joined['result']['data']['meta']['relationship_observation']['full_input_processed'] = False
    else:
        data = joined['result']['data'];source = data['source_files'][1]
        source['path'] = 'output/unrequested.csv'
        data['meta']['relationship_observation']['right']['source']['path'] = source['path']
    value = controller(files).evaluate([joined], available_tools=TOOLS)
    assert value['decision'] != 'complete'
    if change != 'destination_head':assert not value['state']['coverage']['relation_effects']
    else:assert not value['state']['coverage']['observation']


def test_third_input_is_not_erased_by_the_destination_clause(files, monkeypatch):
    previous, items = batch(files)
    publish(files, previous, 'output/third.csv', b'id\n1\n', 'third')
    current, resolve = bind(files)
    assert len(resolve()['targets']) == 4
    joined = executed_join(files, monkeypatch, items, current)
    value = controller(files).evaluate([joined], available_tools=TOOLS)
    assert value['decision'] != 'complete' and not value['state']['coverage']['relation_effects']
    assert value['state']['file_relationship_scope']['status'] == 'unsupported'
    assert any('file_relationship_group_ambiguous' in item['reasons'] for item in value['pending'])
    assert value['state']['file_coverage']['output/third.csv']['observation'] is False


def test_revocation_and_new_heads_still_change_or_deny_the_current_scope(files):
    _, items = batch(files);_, resolve = bind(files)
    before = resolve()
    assert scope_fingerprint(before) != scope_fingerprint({**before, 'targets': [
        {**target, 'role': 'input'} for target in before['targets']]} )
    files.denied.add(('alice', 'document.read'))
    with pytest.raises(ProductError):controller(files).evaluate([], available_tools=TOOLS)
    assert len(items) == 3


@pytest.mark.parametrize('text', [
    'Rapproche a.csv et b.csv et ajoute un onglet au classeur rapport.xlsx.',
    'Reconcile a.csv and b.csv and add a control sheet to the workbook rapport.xlsx.',
])
def test_named_existing_destination_is_resolved_alongside_the_explicit_inputs(files, text):
    previous, items = batch(files)
    publish(files, previous, 'output/rapport.xlsx', b'workbook', 'named-destination')
    _, resolve = bind(files, text)
    value = resolve()
    # Literal names select the actual uploaded identities, not similarly
    # purposed CSV exports from the previous turn.
    assert {target['path'] for target in value['targets']} == {
        *(item['path'] for item in files.inputs), 'output/rapport.xlsx'}
    assert next(target for target in value['targets'] if target['name'] == 'rapport.xlsx')['role'] == 'destination'
    assert len(items) == 3


@pytest.mark.parametrize('text', [
    'Compare a.csv et b.xlsx puis ajoute un contrôle au classeur.',
    'Compare a.csv and b.xlsx and add a control sheet to the workbook.',
    'Compare a.csv and b.xlsx; add a control sheet to the workbook b.xlsx.',
])
def test_explicit_workbook_input_keeps_all_its_input_obligations(text):
    scope=scope_for_binding({},text)
    workbook=next(target for target in scope['targets'] if target['name']=='b.xlsx')
    assert workbook['role']=='input_destination'
    assert len([target for target in scope['targets'] if target.get('role')!='destination'])==2


def test_new_output_names_and_upstream_ambiguity_are_not_reinterpreted_as_existing_destinations():
    scope=scope_for_binding({},'Compare a.csv et b.csv puis crée nouveau.xlsx.')
    assert {target['path'] for target in scope['targets']}=={'a.csv','b.csv'}
    empty={'targets':[],'unresolved':['previous_workbook_ambiguous'],'complete':False}
    assert scope_roles(empty,PROMPT)==empty
    multiple=scope_for_binding({},'Compare a.csv et b.csv. Ajoute au classeur un.xlsx. Ajoute au classeur deux.xlsx.')
    assert not multiple['complete'] and 'file_destination_ambiguous' in multiple['unresolved']
    assert {target['path'] for target in multiple['targets']}=={'a.csv','b.csv','un.xlsx','deux.xlsx'}


@pytest.mark.parametrize('text',[
    'Rapproche ces fichiers puis ajoute un onglet au classeur workbook.xlsx.',
    'Reconcile these files and add a control sheet to the workbook workbook.xlsx.',
])
def test_naming_the_destination_does_not_remove_the_authenticated_antecedent_inputs(files,text):
    _,items=batch(files);_,resolve=bind(files,text)
    scope=resolve()
    assert scope['complete'] and {target['path'] for target in scope['targets']}=={item['path'] for item in items}
    assert {target['path'] for target in scope['targets'] if target['role']=='input'}=={
        item['path'] for item in items[:2]}
    with files.store.read_db() as database:
        assert files.binding['methodology_file_scope_in_transaction'](database)==scope


@pytest.mark.parametrize('word',['reconcile','reconciliation','join','orphans','cardinality'])
def test_english_relationship_requests_have_the_same_measurement_obligation(word):
    intent=classify_intent(f'{word.capitalize()} these files.')
    assert 'relation_effects' in intent['requested_claims']
    assert intent['analysis_scope']=='relation'
    assert intent['empirical_required']


def test_minimal_french_reconciliation_remains_an_empirical_relationship_request():
    intent=classify_intent('Rapproche les deux fichiers.')
    assert intent['kind']=='analysis' and intent['empirical_required']
    assert intent['requested_claims']==['relation_effects']


@pytest.mark.parametrize('text',[
    'Explique le rapprochement de ces fichiers, métadonnées uniquement.',
    'Explain the join of these files, metadata only.',
    'Explain reconciliation of these files, documentation only.',
])
def test_explicit_metadata_only_request_does_not_require_relationship_measurements(text):
    intent=classify_intent(text)
    assert intent['kind']=='documentation' and not intent['empirical_required']
    assert intent['requested_claims']==[]


def test_file_exclusions_remain_effective_with_an_explicit_destination():
    scope=scope_for_binding({},'Rapproche a.csv et b.csv sans utiliser c.xlsx ; ajoute un onglet au classeur report.xlsx.')
    assert {target['path'] for target in scope['targets']}=={'a.csv','b.csv','report.xlsx'}
    assert next(target for target in scope['targets'] if target['name']=='report.xlsx')['role']=='destination'


def test_two_executed_sheets_of_one_current_workbook_are_a_supported_binary_relation(files,monkeypatch):
    from io import BytesIO
    from openpyxl import Workbook
    from test_file_antecedents import task

    owner=task(files,'Prépare le classeur source.','one-workbook-owner')
    book=Workbook();left=book.active;left.title='Left';right=book.create_sheet('Right')
    for sheet,rows in [(left,[['id'],[1],[2]]),(right,[['id'],[1],[3]])]:
        for row in rows:sheet.append(row)
    stream=BytesIO();book.save(stream);book.close()
    source=publish(files,owner,'output/sources.xlsx',stream.getvalue(),'one-workbook-source')
    files.store.task_state(owner['id'],'completed')
    text='Vérifie la jointure entre les onglets Left et Right du classeur sources.xlsx.'
    _,resolve=bind(files,text)
    assert [target['path'] for target in resolve()['targets']]==[source['path']]
    monkeypatch.setenv('HARNESS_REPO_ROOT',str(files.private))
    path=files.private/source['path'];output=files.private/'output/control.xlsx'
    arguments={'path':str(path),'right':str(path),'output':str(output),
        'left_sheet':'Left','right_sheet':'Right','left_key':'id','right_key':'id','how':'outer'}
    execution=FileExecution(SimpleNamespace(_FILE_CLI_PATH=str(CLI)),'file_join',arguments,files.private)
    rendered=execution.run('join',str(path),['--right',str(path),'--output',str(output),
        '--left-sheet','Left','--right-sheet','Right','--left-key','id','--right-key','id','--how','outer'],30)
    assert not rendered.startswith('❌'),rendered
    data=execution.result(rendered)
    assert len(data['source_files'])==2
    assert {item['sha256'] for item in data['source_files']}=={source['sha256']}
    assert {data['meta']['relationship_observation'][side]['sheet'] for side in ['left','right']}=={'Left','Right'}
    observed={'call_id':'two-sheets','name':'legacy.file_join','arguments':arguments,
        'result':{'ok':True,'data':data,'methodology':{'phase':'observation'}}}
    value=controller(files,text).evaluate([observed],available_tools=TOOLS)
    assert value['decision']=='complete' and value['state']['coverage']=={'observation':True,'relation_effects':True}
    assert value['state']['file_relationship_scope']['input_keys']==[source['path']]
    assert set(value['state']['file_coverage'])=={source['path']}
    assert len(resolve()['targets'])==1  # The new output is not another input.
