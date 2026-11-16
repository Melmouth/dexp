"""Explicit capitalization decisions over a current, measured comparison.

Receipts use the existing technical journal. They create no knowledge object,
grant, version, acceptance, certification or exploitation dependency.
"""
from __future__ import annotations

from .context import KnowledgeError


def role_only_equal(left,right):
    from .identity import business_identity
    try:
        values=[business_identity('relation',item,{})['definition'] for item in (left,right)]
    except (ValueError,TypeError,KeyError):return False
    return {k:v for k,v in values[0].items() if k not in {'source_role','target_role'}}=={
        k:v for k,v in values[1].items() if k not in {'source_role','target_role'}}


def _selection(value):
    from .service import _text
    if not isinstance(value,dict) or set(value)!={'id','version_id','reason'}:
        raise KnowledgeError('knowledge_retention_invalid','Choisissez une version et indiquez pourquoi conserver l’existant.')
    for key in ('id','version_id'):_text(value[key],key,128)
    _text(value['reason'],'retention reason',800)
    return {**value,'reason':value['reason'].strip()}


def _decision(service,db,ctx,assistance_id,selection,key):
    from .assistance import resolve
    from .comparison import candidates
    from .identity import business_identity
    from .service import digest
    prepared=resolve(service,db,assistance_id,ctx)
    origin=db.execute('SELECT task_id FROM knowledge_assistance WHERE id=?',(assistance_id,)).fetchone()
    if origin is None or origin['task_id']!=ctx.task_id:
        raise KnowledgeError('knowledge_retention_origin_changed','Ce contrôle appartient à une autre tâche.',403)
    value=service._normalize('relation',prepared['definition'],{},'',{'ref':'retention-comparison'},ctx)
    exact,near=candidates(service,db,ctx,value)
    item=next((item for item in [*exact,*near] if (item['id'],item['version_id'])==(
        selection['id'],selection['version_id'])),None)
    if item is None or item['status'] not in {'proposed','personal','certified'}:
        raise KnowledgeError('knowledge_retention_candidate_changed','La version retenue n’est plus une tête comparable autorisée.',409)
    row=service._row(db,item['id'],ctx)
    if row['lifecycle']!='active':
        raise KnowledgeError('knowledge_retention_candidate_changed','Cette connaissance n’est plus active.',409)
    candidate=business_identity('relation',prepared['definition'],{})['definition']
    retained=business_identity('relation',item['content'],{})['definition']
    roles={'source_role','target_role'}
    if not role_only_equal(prepared['definition'],item['content']):
        raise KnowledgeError('knowledge_retention_definition_mismatch',
            'Les définitions diffèrent au-delà des libellés de rôles ; conservez ces différences dans une nouvelle proposition.',409)
    differences=[{'field':field,'candidate':candidate[field],'retained':retained[field]}
        for field in sorted(roles) if candidate[field]!=retained[field]]
    return {'schema_version':1,'kind':'capitalization_decision','outcome':'retained_existing',
        'status':'retained_existing','decision_id':digest([ctx.tenant_id,ctx.workspace_id,ctx.actor_id,
            ctx.session_id,ctx.task_id,key,assistance_id,selection]),
        'assistance_id':assistance_id,'validation_call_id':prepared['original_call_id'],
        'definition_revision':prepared['validation']['relation_revision'],'definition':prepared['definition'],
        'retained':{'id':item['id'],'version_id':item['version_id'],'status':item['status']},
        'retained_definition':item['content'],'differences':differences,'reason':selection['reason'],
        'created':False,'new_version':False,'equivalence_established':False,'business_acceptance':False,
        'exploitable':False,'human_decisions_unchanged':True,'scope':'capitalization_only_no_new_business_proof'}


def retain(service,assistance_id,selection,*,idempotency_key,context=None):
    ctx=service._context(context)
    service._require(ctx,'knowledge.propose',caller='model')
    if not ctx.session_id or not ctx.task_id or ctx.verification_target is not None:
        raise KnowledgeError('knowledge_retention_origin_required','Une décision exige sa tâche principale authentifiée.',403)
    selection=_selection(selection)
    request={'assistance_id':assistance_id,'retain_existing':selection,
        'session_id':ctx.session_id,'task_id':ctx.task_id}
    def current(db):return _decision(service,db,ctx,assistance_id,selection,idempotency_key)
    def replay(db,receipt):
        from .service import canonical
        if canonical(current(db))!=canonical(receipt):
            raise KnowledgeError('knowledge_retention_candidate_changed','La décision doit être reprise sous son contexte actuel.',409)
    return service._write('retain_existing',request,idempotency_key,ctx,current,replay_check=replay)


def check(service,decision_id,*,context=None):
    """Reauthorize a committed decision for delivery/review, without writing."""
    from .service import _text,canonical
    ctx=service._context(context)
    service._require(ctx,'knowledge.propose',caller='model')
    _text(decision_id,'retention receipt',64)
    with service._db(ctx) as db:
        row=db.execute("""SELECT idempotency_key,result_json FROM knowledge_receipts
            WHERE tenant_id=? AND workspace_id=? AND actor_id=? AND operation='retain_existing'
            AND json_extract(result_json,'$.decision_id')=?""",
            (ctx.tenant_id,ctx.workspace_id,ctx.actor_id,decision_id)).fetchone()
        if row is None:
            raise KnowledgeError('knowledge_retention_not_found','Cette décision n’est pas accessible.',403)
        import json
        receipt=json.loads(row['result_json'])
        selected={key:receipt['retained'][key] for key in ('id','version_id')}
        selected['reason']=receipt['reason']
        current=_decision(service,db,ctx,receipt['assistance_id'],selected,row['idempotency_key'])
        if canonical(current)!=canonical(receipt):
            raise KnowledgeError('knowledge_retention_candidate_changed','La version ou le contexte de cette décision a changé.',409)
    return current
