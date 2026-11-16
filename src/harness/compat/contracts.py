"""Static, reproducible contracts for recovered tools; never imports their code."""
from __future__ import annotations

import ast
from copy import deepcopy
from pathlib import Path

from harness.data.annotations import ANNOTATION_CATEGORIES


# These are backend validations, not invented vocabulary or deployment aliases.
# Keep the recovered manifest/signatures immutable; enrich only the advertised
# schema. Tests compare these lists with validators in the recovered/current code.
FINITE_CHOICES = {
    ('doc_add', 'scope'): ('column', 'schema', 'table'),
    ('doc_add', 'category'): ANNOTATION_CATEGORIES,
    ('doc_search', 'category'): ('', *ANNOTATION_CATEGORIES),
    ('doc_search_batch', 'category'): ('', *ANNOTATION_CATEGORIES),
    ('doc_add', 'source'): ('audit', 'auto', 'user'),
    ('km_add', 'cardinality'): ('1:1', '1:N', 'N:1', 'N:M'),
    ('quality_set_threshold', 'scope'): (
        'freshness_sla', 'freshness_override', 'completeness', 'freshness_schema_default'),
    ('etl_impact', 'direction'): ('upstream', 'downstream', 'both'),
    ('etl_trace_data', 'mode'): ('summary', 'detail'),
    ('preprod_activate', 'confirm'): ('HERE BE DRAGONS',),
    ('file_join', 'how'): ('inner', 'left', 'right', 'outer'),
    ('export_query_to_file', 'format'): ('csv', 'xlsx'),
}

# These fields intentionally have no restrictive enum: the implementation either
# normalizes input, accepts arbitrary filter text, or applies a documented fallback.
# A value suggested in documentation is not automatically a closed contract.
SUGGESTED_CHOICES = {
    ('doc_search', 'scope'): ('', *FINITE_CHOICES[('doc_add', 'scope')]),
    ('doc_search_batch', 'scope'): ('', *FINITE_CHOICES[('doc_add', 'scope')]),
    ('usage_report', 'group_by'): ('day', 'project', 'both', 'none'),
    ('usage_top_sessions', 'sort_by'): ('cost', 'tokens', 'calls'),
    ('cost_lookup', 'platform'): ('api', 'vertex', 'bedrock', 'foundry'),
    ('cost_set_price', 'platform'): ('api', 'vertex', 'bedrock', 'foundry'),
    ('cost_set_rse_factor', 'platform'): ('api', 'vertex', 'bedrock', 'foundry'),
    ('cost_set_rse_factor', 'confidence'): ('', 'haute', 'moyenne', 'faible'),
    ('export_query_to_file', 'theme'): ('', 'rouge', 'vert', 'bleu', 'jaune', 'violet', 'orange'),
}

PARAMETER_DESCRIPTIONS = {
    ('doc_add', 'scope'): 'Périmètre exact : schema, table ou column. table exige table_name ; column exige table_name et column_name.',
    ('doc_add', 'category'): 'Catégorie technique exacte. Une règle métier utilise rule ; business_rule ne fait pas partie du contrat.',
    ('doc_add', 'source'): 'Origine déclarée de la connaissance : user, audit ou auto ; elle ne constitue pas une validation par mesure.',
    ('doc_add', 'content'): 'Texte explicitement approuvé, avec ses réserves ; conserver les hypothèses et limites sans les transformer en faits mesurés.',
    ('doc_search', 'scope'): 'Filtre exact facultatif sur le périmètre ; chaîne vide = tous les périmètres. Une valeur inconnue ne trouve aucune annotation.',
    ('doc_search', 'category'): 'Filtre exact facultatif ; chaîne vide = toutes les catégories. Utiliser rule pour une règle métier.',
    ('km_add', 'cardinality'): 'Cardinalité de la source vers la cible ; une déclaration doit conserver sa provenance et ne remplace pas une mesure.',
    ('km_add', 'confidence'): 'Confiance déclarée comprise entre 0 et 5 ; ne remplace pas la validation de la jointure.',
    ('quality_set_threshold', 'scope'): 'Type de seuil. freshness_sla : schema_name porte la fréquence ; freshness_override : schéma/table ; completeness : schéma/table/colonne ; freshness_schema_default : schéma et fréquence dans reason.',
    ('quality_set_threshold', 'value'): 'Heures d’alerte pour freshness_sla/freshness_override ; pourcentage minimal de remplissage pour completeness ; ignoré pour freshness_schema_default.',
    ('quality_set_threshold', 'reason'): 'Pour les deux seuils de fraîcheur : heures critiques en texte numérique, sinon repli à 2 × value. Pour freshness_schema_default : fréquence déjà enregistrée, vide = Quotidien.',
    ('quality_set_spof', 'impact'): 'Description libre de l’impact métier ; aucun vocabulaire de criticité fermé n’est imposé.',
    ('etl_impact', 'direction'): 'upstream : sources amont ; downstream : objets dépendants aval ; both : les deux.',
    ('etl_trace_data', 'mode'): 'summary : graphe et synthèse ; detail : ajoute le SQL disponible des transformations, avec limites de couverture.',
    ('preprod_activate', 'confirm'): 'Confirmation exacte après accord applicable. Ne confère aucune écriture métier et ne remplace pas les permissions.',
    ('usage_report', 'group_by'): 'Ventilation complémentaire : day, project, both ou none. Casse/espaces normalisés ; vide = day ; autre valeur = aucune ventilation complémentaire. Le détail par modèle reste présent.',
    ('usage_top_sessions', 'sort_by'): 'Critère : cost, tokens ou calls. Casse/espaces normalisés ; vide = cost ; valeur inconnue : repli sur cost signalé dans le résultat.',
    ('cost_set_rse_factor', 'confidence'): 'Libellé libre de confiance ; haute, moyenne ou faible sont recommandés, sans prétendre qu’une estimation est une mesure.',
    ('cost_set_rse_factor', 'source'): 'Référence non vide obligatoire. Indiquer aussi la méthode et les limites du facteur ; au moins un facteur non négatif est requis.',
    ('cost_set_price', 'source'): 'Provenance du tarif ; une valeur vide est acceptée mais rend la justification du coût incomplète.',
    ('cost_set_price', 'currency'): 'Code de devise enregistré en majuscules ; aucune conversion automatique ni liste fermée de devises.',
    ('cost_set_carbon_intensity', 'zone'): 'Identifiant libre de zone, normalisé en minuscules ; doit correspondre à la zone des facteurs concernés.',
    ('file_join', 'how'): 'inner : clés communes ; left/right : conserver aussi les lignes du côté indiqué ; outer : conserver les deux côtés.',
    ('export_query_to_file', 'format'): 'Format réel du fichier, obligatoirement cohérent avec son extension ; préciser xlsx pour un classeur.',
    ('export_query_to_file', 'theme'): 'Pour xlsx uniquement : rouge, vert, bleu, jaune, violet ou orange ; vide = aucun style, sauf title qui applique bleu. Ignoré pour csv.',
    ('export_query_to_file', 'max_rows'): 'Plafond de lignes exportées ; au-delà de 500000, confirm_large_export doit être explicitement autorisé et vrai. Le résultat signale la troncature.',
    ('file_write', 'ops_file'): 'Chemin autorisé vers un unique tableau JSON d’opérations, pas du JSON-lines. Exclusif de ops_json ; recommandé pour les lots longs. Même vocabulaire que ops_json.',
    ('file_write', 'ops_json'): (
        'Chaîne contenant un unique tableau JSON, exclusif de ops_file. Exemple : '
        '[{"op":"set_cell","row":0,"column":"amount","value":12}]. '
        'Opérations : set_cell(row,column,value), add_row(values,index facultatif), delete_row(row), '
        'add_column(name,default), delete_column(name), rename_column(from,to), '
        'filter_rows(predicate), sort_rows(by), dedupe_rows(columns,keep), '
        'add_computed_column(name,expression), aggregate_rows(group_by,aggregations), '
        'apply_style, add_chart, add_conditional_format, add_data_validation, set_cell_comment. '
        'Indices row à partir de 0, réévalués après chaque opération. '
        'predicate : {column,operator,value}, operator=eq|neq|gt|gte|lt|lte|contains|in|is_empty|is_not_empty ; '
        'composition {and:[...]} ou {or:[...]} sur un niveau. '
        'sort_rows.by=[{column,order}], order=asc|desc ; dedupe_rows.keep=first|last. '
        'aggregate_rows.aggregations=[{column,function,as}], function=sum|avg|min|max|count. '
        'expression : arithmétique sur colonnes, aucun appel de fonction. '
        'Excel uniquement : apply_style.theme=rouge|vert|bleu|jaune|violet|orange ; '
        'add_chart.type=bar|line|pie, value_columns obligatoire, category_column/anchor facultatifs ; '
        'add_conditional_format.rule=color_scale|greater_than|less_than|equal|data_bar ; '
        'add_data_validation.values est une liste explicite ; set_cell_comment(row,column,text,author). '
        'Les lectures ne calculent pas les formules Excel : une formule non calculée peut se relire vide.'),
}

for _tool in ('doc_search_batch',):
    for _field in ('scope', 'category'):
        PARAMETER_DESCRIPTIONS[(_tool, _field)] = PARAMETER_DESCRIPTIONS[('doc_search', _field)]
for _tool in ('cost_lookup', 'cost_set_price', 'cost_set_rse_factor'):
    PARAMETER_DESCRIPTIONS[(_tool, 'platform')] = (
        'Plateforme tarifaire : api, vertex, bedrock ou foundry. Casse et espaces normalisés ; '
        'chaîne vide = api. La lecture peut utiliser un tarif de repli et doit le signaler.')


def _argument_constraints(name: str, argument: str) -> dict:
    key = (name, argument)
    result = {}
    if key in PARAMETER_DESCRIPTIONS:
        result['description'] = PARAMETER_DESCRIPTIONS[key]
    if key == ('file_write', 'ops_json'):
        from harness.spreadsheets import contract_summary
        contract = contract_summary()
        result['description'] += (' Les nouveaux plans de classeur sont fermés, atomiques et bornés ; '
            'sheet/source_range/header_row/table_name ciblent les données observées. '
            'Pour le contrat JSON complet, appeler harness_capabilities avec names=["file_write"], details=true ; '
            'lire items[].operation_contracts.ops_json. '
            'Version ' + contract['version'] + ', SHA-256 ' + contract['schema_sha256'] + '.')
    if key == ('file_write', 'ops_file'):
        result['description'] += ' Le contrat fermé des nouveaux plans est publié dans ops_json ; le même contrat est appliqué au fichier.'
    if argument in ('db', 'source_db', 'target_db'):
        result['description'] = 'Identifiant logique de source réellement retourné par le catalogue ; aucun nom de source historique n’est présumé disponible.'
    if key in FINITE_CHOICES:
        choices = FINITE_CHOICES[key]
        result['enum'] = list(choices)
        result['description'] = (result.get('description', '') + ' Valeurs exactes : ' + ', '.join(choices) + '.').strip()
    elif key in SUGGESTED_CHOICES:
        result['examples'] = list(SUGGESTED_CHOICES[key])
    return result


def extract_manifest(source: Path) -> list[dict]:
    """Resolve literal defaults and named constants without evaluating source code."""
    tree = ast.parse(source.read_text(encoding='utf-8'))
    constants = {}
    tools = []

    def literal(node):
        if isinstance(node, ast.Name):
            if node.id not in constants:
                raise ValueError(f'Unresolved default constant: {node.id}')
            return deepcopy(constants[node.id])
        return ast.literal_eval(node)

    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            try:
                value = literal(node.value)
            except (ValueError, TypeError):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    constants[target.id] = value
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                   and isinstance(d.func.value, ast.Name) and d.func.value.id == 'mcp'
                   and d.func.attr == 'tool' for d in node.decorator_list):
            continue
        if node.args.posonlyargs or node.args.vararg or node.args.kwarg:
            raise ValueError(f'Unsupported tool signature: {node.name}')
        arguments = []
        positional_defaults = [None] * (len(node.args.args) - len(node.args.defaults)) + node.args.defaults
        for argument, default in zip(node.args.args + node.args.kwonlyargs,
                                     positional_defaults + node.args.kw_defaults):
            if argument.annotation is None:
                raise ValueError(f'Untyped argument: {node.name}.{argument.arg}')
            annotation = ast.unparse(argument.annotation)
            # A quoted forward annotation is data, not a Python expression to execute.
            if isinstance(argument.annotation, ast.Constant) and isinstance(argument.annotation.value, str):
                annotation = argument.annotation.value
            item = {'name': argument.arg, 'type': annotation}
            if default is not None:
                item['default'] = literal(default)
            arguments.append(item)
        tools.append({'name': node.name, 'description': ast.get_docstring(node) or '',
                      'arguments': arguments, 'source_line': node.lineno})
    return tools


def annotation_schema(annotation: str) -> dict:
    """Translate an explicit, small set of Python annotations into JSON Schema."""
    def convert(node):
        if isinstance(node, ast.Constant) and node.value is None:
            return {'type': 'null'}
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return convert(ast.parse(node.value, mode='eval').body)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return {'anyOf': [convert(node.left), convert(node.right)]}
        name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ''
        primitive = {'str': 'string', 'int': 'integer', 'float': 'number', 'bool': 'boolean',
                     'list': 'array', 'List': 'array', 'dict': 'object', 'Dict': 'object', 'None': 'null'}
        if name == 'Any':
            return {}
        if name in primitive:
            return {'type': primitive[name]}
        if isinstance(node, ast.Subscript):
            name = node.value.id if isinstance(node.value, ast.Name) else node.value.attr if isinstance(node.value, ast.Attribute) else ''
            args = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            if name in ('list', 'List') and len(args) == 1:
                return {'type': 'array', 'items': convert(args[0])}
            if name in ('dict', 'Dict') and len(args) == 2:
                if convert(args[0]) != {'type': 'string'}:
                    raise ValueError('JSON object keys must be strings')
                return {'type': 'object', 'additionalProperties': convert(args[1])}
            if name == 'Optional' and len(args) == 1:
                return {'anyOf': [convert(args[0]), {'type': 'null'}]}
            if name == 'Union' and len(args) >= 2:
                return {'anyOf': [convert(arg) for arg in args]}
        raise ValueError(f'Unsupported tool annotation: {annotation}')
    return convert(ast.parse(annotation, mode='eval').body)


def input_schema(tool: dict, *, canonical: bool = False) -> dict:
    properties, required = {}, []
    for argument in tool['arguments']:
        spec = annotation_schema(argument['type'])
        if 'default' in argument:
            if argument['default'] is None:
                spec = {'anyOf': [spec, {'type': 'null'}]}
            spec['default'] = deepcopy(argument['default'])
        else:
            required.append(argument['name'])
        spec.update(_argument_constraints(tool['name'], argument['name']))
        properties[argument['name']] = spec
    if tool['name'] in {'check_scd2_consistency', 'audit_table'}:
        # Additive source selector: the immutable exported signatures omitted
        # this field and implicitly selected a fixed warehouse.
        properties.setdefault('db', {'type': 'string', 'minLength': 1,
            'description': 'Identifiant logique exact de la source configurée.'})
    if tool['name'] in ('search_columns_batch', 'doc_search_batch', 'execute_sql_batch'):
        fields = {'label': {'type': 'string'}, 'db': {'type': 'string'}}
        if tool['name'] == 'execute_sql_batch':
            fields['sql'] = {'type': 'string'}
            item = {'type': 'object', 'properties': fields, 'required': ['sql'], 'additionalProperties': False}
        else:
            names = ('query', 'schema', 'data_type') if tool['name'] == 'search_columns_batch' else ('query', 'schema_name', 'scope', 'category')
            fields.update({name: {'type': 'string'} for name in names})
            if tool['name'] == 'doc_search_batch':
                for name in ('scope', 'category'):
                    fields[name].update(_argument_constraints(tool['name'], name))
            fields['limit'] = {'type': 'integer'}
            item = {'anyOf': [{'type': 'string'}, {'type': 'object', 'properties': fields,
                    'required': ['query'], 'additionalProperties': False}]}
        properties['queries'] = {'type': 'array', 'items': item, 'minItems': 1}
    if canonical and tool['name'] == 'describe_schema':
        # Additive metadata-only inspection: the historical required arguments
        # and defaults stay intact. These fields never reach a legacy SQL worker.
        properties.update({
            'table': {'type': 'string', 'default': '', 'maxLength': 4096,
                      'description': 'Nom exact facultatif de table/vue observée ; aucun SQL ni profilage. Vide = aperçu du schéma.'},
            'column_offset': {'type': 'integer', 'default': 0, 'minimum': 0,
                              'description': 'Décalage dans les colonnes de la table ciblée ; utiliser next_column_offset pour poursuivre.'},
            'column_limit': {'type': 'integer', 'default': 100, 'minimum': 1, 'maximum': 200,
                             'description': 'Nombre maximal de colonnes de la table ciblée, limité aussi par le budget de sortie.'},
        })
    if canonical and tool['name'] == 'etl_inspect_processor':
        # Additive canonical SQL paging. The recovered manifest and original
        # positional request stay intact; no source query or Python is accepted.
        properties['sql_selection'] = {'type': 'object', 'properties': {
            'connector': {'type': 'string', 'minLength': 1, 'maxLength': 256},
            'snapshot_id': {'type': 'string', 'minLength': 1, 'maxLength': 512},
            'expression_index': {'type': 'integer', 'minimum': 0, 'maximum': 255},
            'expected_sha256': {'type': 'string', 'minLength': 64, 'maxLength': 64},
            'offset': {'type': 'integer', 'minimum': 0, 'default': 0},
            'limit': {'type': 'integer', 'minimum': 1, 'maximum': 131072, 'default': 131072},
        }, 'required': ['connector', 'snapshot_id', 'expression_index'], 'additionalProperties': False,
            'description': 'Lire le SQL d’une observation précise. Indices et empreinte viennent du rapport ; offset compte les caractères Unicode. expected_sha256 est requis après la première page.'}
    if tool['name']=='file_write':
        properties['semantics']={'type':'string','enum':['legacy-v1','typed-v1'],'default':'legacy-v1',
            'description':'Version des comparaisons/calculs : legacy-v1 conserve les anciennes opérations même avec une nouvelle mise en forme ; typed-v1 conserve les chaînes lexicales sans inférence numérique. cast_columns est toujours explicite et conserve les calculs Decimal exacts.'}
    result = {'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False}
    if canonical:
        from .relationships import extended_schema
        result = extended_schema(tool['name'], result)
    return result
