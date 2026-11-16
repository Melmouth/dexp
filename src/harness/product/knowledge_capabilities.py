"""Product-only discovery contracts over the retained MCP tool names."""
from copy import deepcopy
from dataclasses import replace

from harness.knowledge import PROPOSAL_NAMES,HUMAN_ONLY_NAMES,READ_NAMES


def proposal_read_contract(capability):
    if capability.name not in READ_NAMES:
        return capability
    from harness.results import output_schema_for
    capability=replace(capability,output_schema=output_schema_for(capability.name,product=True))
    if capability.name in ('legacy.km_find_path', 'legacy.km_stats'):
        return capability
    schema=deepcopy(capability.input_schema or {})
    field={'type':'boolean','default':False,
        'description':'Recherche avant proposition : inclut vos brouillons autorisés, sans les rendre exploitables ni validés.'}
    def extend(node):
        node.setdefault('properties',{})['for_proposal']=deepcopy(field)
        for keyword in ('oneOf','anyOf','allOf'):
            for branch in node.get(keyword,[]):
                extend(branch)
    extend(schema)
    if capability.name in ('legacy.doc_search', 'legacy.doc_search_batch'):
        field = schema.get('properties', {}).get('scope', {})
        if 'enum' in field and 'data' not in field['enum']:
            field['enum'].append('data')
    return replace(capability,input_schema=schema)


def proposal_contract(capability):
    if capability.name not in PROPOSAL_NAMES:
        return capability
    relation=capability.name in ('legacy.km_add','data.relate')
    description=('Proposer une relation complète et versionnée, ou retenir explicitement une version existante après comparaison, sans acceptation ni publication.'
        if relation else 'Proposer une annotation métier dans le panneau privé du demandeur, sans acceptation ni publication.')
    schema=deepcopy(capability.input_schema or {})
    properties=schema.setdefault('properties',{})
    if capability.name in ('legacy.doc_add', 'data.annotate'):
        from harness.knowledge.scopes import data_scope_schema
        population = data_scope_schema()
        if capability.name == 'data.annotate':
            properties['data_scope'] = population
        else:
            scope = properties.get('scope', {})
            scope['enum'] = list(dict.fromkeys([*scope.get('enum', ['schema', 'table', 'column']), 'data']))
            scope['description'] = ('Périmètre exact : schema, table, column ou data. '
                'data exige table_name et conditions ; column_name est optionnel pour une population.')
            properties['scope'] = scope
            properties['conditions'] = population['properties']['conditions']
    properties['title']={'type':'string','minLength':1,'maxLength':120,
        'description':'Titre métier court, sans identifiant de conversation ou de preuve.'}
    properties['evidence']={'oneOf':[{'type':'object'},{'type':'array','maxItems':64}],
        'description':'Références, contrôles, mesures et limites séparés de la conclusion ; déclarations à vérifier, sans certification implicite.'}
    properties['novelty_reason']={'type':'string','minLength':1,'maxLength':800,
        'description':'Différence établie avec les connaissances similaires renvoyées par le serveur ; aucune fusion automatique.'}
    properties['compared_versions']={'type':'array','maxItems':8,'items':{'type':'object',
        'properties':{'id':{'type':'string','minLength':1,'maxLength':128},
            'version_id':{'type':'string','minLength':1,'maxLength':128}},
        'required':['id','version_id'],'additionalProperties':False}}
    if relation:
        properties['summary']={'type':'string','minLength':1,'maxLength':800,
            'description':'Conclusion métier brève, indépendante de la définition complète conservée dans definition.'}
    body='text' if capability.name=='data.annotate' else 'content'
    if capability.name == 'legacy.quality_set_spof':
        body = 'impact'
        description = ('Proposer un point de vigilance sur la criticité métier d’une table dans le KM, '
            'sans accord dans la conversation. Son exploitation requiert la validation humaine dans le KM.')
    if not relation and body in properties:
        properties[body]={**properties[body],'maxLength':800,
            'description':'Conclusion métier réutilisable, 30–60 mots visés, au maximum 100 mots. Sources et contrôles dans evidence.'}
    if capability.name=='legacy.km_add':
        schema.get('properties',{}).pop('action',None)
        if 'oneOf' in schema:
            schema['oneOf']=[branch for branch in schema['oneOf'] if 'action' not in branch.get('properties',{})]
    elif capability.name=='data.annotate' and 'confirmed' in schema.get('properties',{}):
        schema['properties']['confirmed']={'type':'boolean','enum':[False]}
    # Closed argument unions must admit the same optional presentation fields
    # as their root. Do not walk properties: the executable definition and its
    # nested predicate/temporal schemas retain their exact original contract.
    presentation=('title','evidence','novelty_reason','compared_versions') + (('summary',) if relation else ())
    def extend_argument_branches(node):
        for keyword in ('oneOf','anyOf','allOf'):
            for branch in node.get(keyword,[]):
                if branch.get('type')=='object' or 'properties' in branch:
                    branch.setdefault('properties',{}).update(
                        {key:deepcopy(properties[key]) for key in presentation})
                extend_argument_branches(branch)
    extend_argument_branches(schema)
    if capability.name in ('legacy.km_add', 'data.relate'):
        reference={'type':'string','minLength':1,'maxLength':128,
            'description':'Contrôle préparé renvoyé par validate_join : reprend sa définition complète et ses preuves sans les réécrire.'}
        properties['assistance_id']=reference
        properties['retain_existing']={'type':'object','properties':{
            'id':{'type':'string','minLength':1,'maxLength':128},
            'version_id':{'type':'string','minLength':1,'maxLength':128},
            'reason':{'type':'string','minLength':1,'maxLength':800}},
            'required':['id','version_id','reason'],'additionalProperties':False,
            'description':'Choix explicite de ne pas créer de doublon : seule une version actuelle dont les libellés de rôles diffèrent peut être retenue. Aucun accord métier ni droit d’exploitation.'}
        branch={'type':'object','properties':{'assistance_id':deepcopy(reference),
            'title':deepcopy(properties['title']),'summary':deepcopy(properties['summary']),
            'novelty_reason':deepcopy(properties['novelty_reason']),
            'compared_versions':deepcopy(properties['compared_versions']),
            'retain_existing':deepcopy(properties['retain_existing'])},
            'required':['assistance_id'],'additionalProperties':False}
        if 'oneOf' in schema:
            schema['oneOf'].append(branch)
        else:
            original=deepcopy(schema)
            original['properties'].pop('assistance_id',None)
            original['properties'].pop('retain_existing',None)
            original.setdefault('additionalProperties',False)
            schema.pop('required',None)
            schema['oneOf']=[original,branch]
    from harness.results import output_schema_for
    from harness.compat.semantics import for_name
    return replace(capability,description=description,input_schema=schema,
        semantics=for_name('legacy.doc_add') if capability.name == 'legacy.quality_set_spof' else capability.semantics,
        execution_guard=None if capability.name == 'legacy.quality_set_spof' else capability.execution_guard,
        output_schema=output_schema_for(capability.name,product=True),
        permission='knowledge.propose',mutation_class='technical',prepare_action=None,
        action_permissions=None,approval_preview=None)


def discovery(capabilities,permissions):
    result=[]
    for capability in capabilities:
        if capability.name in HUMAN_ONLY_NAMES:
            continue
        governed=proposal_read_contract(proposal_contract(capability))
        if governed.name in PROPOSAL_NAMES and 'knowledge.propose' not in permissions:
            continue
        result.append(governed.describe())
    return result
