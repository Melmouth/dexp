"""Prior outputs resolve only explicit references, with current heads and authority."""
from io import BytesIO

import pytest

from harness.product.file_subjects import bind_file_scope
from harness.product.methodology_intent import classify_intent
from harness.product.store import ProductError
from test_documents import documents  # noqa: F401
from test_file_subjects import files  # noqa: F401


PROMPT='Rapproche les factures et commandes de ces fichiers. Ajoute au classeur un onglet de contrôle où les écarts ressortent clairement.'


def task(files,text,key):
    return files.store.create_task(files.session,text,key,per_user=10,total=10)[0]


def publish(files,owner,path,data,key,previous=None):
    kwargs={} if previous is None else {'previous_sha256':previous['sha256']}
    value=files.repository.artifacts.publish(files.session['id'],'alice',path.rsplit('/',1)[-1],data,key,
        task_id=owner['id'],path=path,**kwargs)
    (files.private/path).write_bytes(data)
    return value


def batch(files,*,two_workbooks=False):
    from openpyxl import Workbook
    owner=task(files,'Exporte les factures et commandes.','previous-exports')
    items=[publish(files,owner,'output/invoices.csv',b'id,amount\n1,10\n','invoices'),
           publish(files,owner,'output/orders.csv',b'id,amount\n2,20\n','orders')]
    workbook=Workbook();workbook.active.append(['id','amount']);workbook.active.append([1,10])
    stream=BytesIO();workbook.save(stream);workbook.close()
    items.append(publish(files,owner,'output/workbook.xlsx',stream.getvalue(),'workbook'))
    if two_workbooks:items.append(publish(files,owner,'output/other.xlsx',stream.getvalue(),'other'))
    files.store.event(files.session['id'],'assistant.final',{'text':'Exports disponibles.'},owner['id'])
    files.store.task_state(owner['id'],'completed')
    return owner,items


def bind(files,text=PROMPT):
    current=task(files,text,'current-'+str(len(files.store.events(files.session['id']))))
    files.binding.update(task_id=current['id'],methodology_intent=classify_intent(text))
    bind_file_scope(files.binding,files.repository,files.session['id'],'alice',text,[])
    return current,files.binding['methodology_file_scope_resolver']


@pytest.mark.parametrize('text',[PROMPT,'Reconcile these files and add a control sheet to the workbook.'])
def test_previous_turn_group_is_complete_but_neither_inventory_nor_new_publications_enter_it(files,text):
    _,items=batch(files)
    current,resolve=bind(files,text)
    scope=resolve()
    assert scope['complete'] and {target['path'] for target in scope['targets']}=={item['path'] for item in items}
    assert not any(target['path'].startswith('input/') for target in scope['targets'])
    publish(files,current,'output/unrequested.csv',b'id\n99\n','unrequested')
    assert resolve()==scope
    with files.store.read_db() as database:
        assert files.binding['methodology_file_scope_in_transaction'](database)==scope


def test_selected_workbook_head_is_revalidated_without_adding_the_new_turn_group(files,monkeypatch):
    _,items=batch(files);current,resolve=bind(files)
    old=resolve();workbook=items[-1]
    newer=publish(files,current,workbook['path'],b'changed bytes','new-head',previous=workbook)
    updated=resolve()
    assert updated['complete'] and len(updated['targets'])==3
    assert next(target for target in updated['targets'] if target['path']==workbook['path'])['sha256']==newer['sha256']
    assert updated!=old
    # The final publication guard already holds one product writer. Resolving
    # its selected heads must not borrow another connection or invoke IAM anew.
    with files.store.read_db() as database:
        monkeypatch.setattr(files.store,'read_db',lambda:(_ for _ in ()).throw(AssertionError('nested connection')))
        assert files.binding['methodology_file_scope_in_transaction'](database)==updated


@pytest.mark.parametrize('text,expected',[('Compte les lignes dans ce fichier.',False),
    ('Ajoute un contrôle au classeur.',True),('Analyse les fichiers.',False)])
def test_singular_ambiguity_is_not_replaced_with_all_authorized_outputs(files,text,expected):
    batch(files);_,resolve=bind(files,text)
    scope=resolve()
    assert scope['complete'] is expected
    if expected:assert [target['path'] for target in scope['targets']]==['output/workbook.xlsx']
    else:assert scope['targets']==[] and scope['unresolved']


def test_two_workbooks_require_precision_and_do_not_select_every_output(files):
    batch(files,two_workbooks=True);_,resolve=bind(files)
    scope=resolve()
    assert not scope['complete'] and scope['targets']==[]
    assert scope['unresolved']==['previous_workbook_ambiguous']


def test_previous_turn_without_outputs_does_not_fall_back_to_an_older_batch(files):
    batch(files);intermediate=task(files,'Une question documentaire.','middle')
    files.store.event(files.session['id'],'assistant.final',{'text':'Réponse sans fichier.'},intermediate['id'])
    files.store.task_state(intermediate['id'],'completed')
    _,resolve=bind(files)
    assert resolve()['targets']==[] and not resolve()['complete']


def test_current_access_and_literal_exclusions_remain_authoritative(files):
    batch(files);_,resolve=bind(files,'Compare ces fichiers sans utiliser orders.csv.')
    assert {target['path'] for target in resolve()['targets']}=={'output/invoices.csv','output/workbook.xlsx'}
    files.denied.add(('alice','document.read'))
    with pytest.raises(ProductError):resolve()
