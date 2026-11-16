"""Human-readable approval of the exact server-resolved knowledge or artifact."""
from __future__ import annotations

import json
from pathlib import Path

from harness.data.sources import parse_resource


def _dataset(resource):
    source, schema, table = parse_resource(resource)
    return source + ' / ' + schema + '.' + table


def _operand(value):
    if 'type' in value:
        return json.dumps(value['value'], ensure_ascii=False)
    return ('source' if value['side'] == 'source' else 'cible') + '.' + value['column']


def _predicate(value):
    if value is None:
        return 'Aucune condition supplémentaire.'
    for key, label in (('all', 'ET'), ('any', 'OU')):
        if key in value:
            return '(' + (' ' + label + ' ').join(_predicate(item) for item in value[key]) + ')'
    if 'not' in value:
        return 'NON (' + _predicate(value['not']) + ')'
    if value['op'] in ('is_null', 'is_not_null'):
        return _operand(value['operand']) + (' est vide' if value['op'] == 'is_null' else ' est renseignée')
    labels = {'eq': '=', 'ne': '≠', 'lt': '<', 'lte': '≤', 'gt': '>', 'gte': '≥'}
    return _operand(value['left']) + ' ' + labels[value['op']] + ' ' + _operand(value['right'])


def relation_preview(definition, action):
    lines = [action + ' : ' + definition['name'], '',
             'Source : ' + _dataset(definition['source']), 'Cible : ' + _dataset(definition['target']),
             'Rôles : ' + definition.get('source_role', 'source') + ' → ' + definition.get('target_role', 'target'),
             'Clés simultanées : ' + ', '.join(pair['source'] + ' = ' + pair['target'] for pair in definition['keys']),
             'Conditions : ' + _predicate(definition.get('conditions'))]
    temporal = definition.get('temporal')
    if temporal:
        lines += ['Validité : ' + _operand(temporal['at']) + ' entre ' + _operand(temporal['start'])
                  + ' (' + ('inclus' if temporal.get('start_inclusive', True) else 'exclu') + ') et '
                  + _operand(temporal['end']) + ' (' + ('inclus' if temporal.get('end_inclusive', False) else 'exclu') + ').',
                  'Début vide : ' + ('admis' if temporal.get('open_start', False) else 'refusé')
                  + ' ; fin vide : ' + ('admise' if temporal.get('open_end', True) else 'refusée') + '.']
    lines += ['Cardinalité attendue : ' + definition.get('cardinality', 'unknown'),
              'Identité d’une ligne source : ' + ', '.join(definition.get('source_grain') or ['non renseignée']),
              'Identité d’une ligne cible : ' + ', '.join(definition.get('target_grain') or ['non renseignée']),
              'Provenance : ' + definition['provenance']['ref']
              + ' (' + definition['provenance'].get('method', 'declared') + ')']
    if definition.get('description'):
        lines += ['', 'Description :', definition['description']]
    lines += ['', 'Cet accord porte sur cette définition. Il ne constitue pas une validation des données.']
    return '\n'.join(lines)


def preview(bridge, name, arguments):
    """Only trusted catalog reads enrich identifier-only proposals, never model text."""
    if name in ('km_add', 'km_delete') and bridge.relationships is not None:
        if 'definition' in arguments:
            from harness.relations import validate_definition
            return relation_preview(validate_definition(arguments['definition']), 'Enregistrer la relation')
        if 'relation_id' in arguments:
            record = bridge.data_service.relationships.get(arguments['relation_id'], arguments['revision'])
            return relation_preview(record['definition'], 'Retirer la relation' if name == 'km_delete' else 'Approuver la relation')
    if name in ('doc_confirm', 'doc_delete') and bridge.data_service is not None:
        with bridge.data_service._connect() as db:
            row = db.execute('SELECT * FROM data_annotations WHERE id=?', (arguments['annotation_id'],)).fetchone()
        if row is None:
            raise ValueError('The annotation to review is unavailable')
        bridge.access_policy.require(row['db'], mutation=True)
        return (('Supprimer' if name == 'doc_delete' else 'Confirmer') + ' l’annotation ' + row['category'] + '\n\n'
            'Objet : ' + '.'.join(filter(None, (row['db'], row['schema_name'], row['table_name'], row['column_name'])))
            + '\n\n' + row['content'])
    if name == 'doc_add':
        return ('💾 ANNOTATION MÉTIER — ' + arguments['category'].upper() + '\n\nObjet : '
                + '.'.join(filter(None, (arguments['db'], arguments['schema_name'], arguments.get('table_name'),
                                        arguments.get('column_name')))) + '\n\n' + arguments['content'])
    if name == 'file_write' and 'content' in arguments:
        return ('Remplacer' if arguments.get('expected_sha256') else 'Créer') + ' le document ' + arguments['path'] + '\n\n' + arguments['content']
    from harness.core.store import redact
    if name in ('file_write', 'file_join', 'export_query_to_file') and 'expected_files' in arguments:
        values = redact(dict(arguments))
        versions = values.pop('expected_files')
        for key in ('path', 'right', 'output'):
            if key in values:
                values[key] = Path(values[key]).relative_to(bridge.workspace).as_posix()
        if values.get('ops_json'):
            values['operations'] = json.loads(values.pop('ops_json'))
        lines = ['Fichiers concernés :']
        for item in versions:
            lines.append('- ' + item['path'] + (' — nouvelle destination' if item['sha256'] is None else ' — version actuelle vérifiée'))
        lines += ['', 'Action et contenu :', json.dumps(values, ensure_ascii=False, indent=2), '',
                  'Si un fichier change après cette proposition, la publication sera refusée.']
        return '\n'.join(lines)
    return json.dumps(redact(arguments), ensure_ascii=False, indent=2)
