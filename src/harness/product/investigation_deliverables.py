"""Observable deliverables and evidence prerequisites for investigation plans.

These closed detectors record requested formats and committed publications.
They do not parse arbitrary business questions into a certified understanding.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import PurePosixPath
import re


def requested_deliverables(text, *, kind, format_only=False):
    from .methodology_intent import normalized
    value = normalized(text)
    result = []
    if kind == 'documentation' and not format_only:
        result.append({'kind': 'source_material', 'support': 'authorized_source_receipt'})
    if re.search(r'\b(?:mermaid|diagram\w*)\b', value):
        result.append({'kind': 'diagram', 'format': 'mermaid' if 'mermaid' in value else 'diagram',
                       'support': 'final_response_presentation'})
    if format_only or re.search(r'\b(?:genere\w*|cree\w*|export\w*|produi\w*|convert\w*|generate|create|deliver)\b', value):
        formats = {match.group() for match in re.finditer(r'\b(?:pdf|csv|xlsx|excel|markdown|md|json|txt)\b', value)}
        formats = sorted({'xlsx' if item == 'excel' else 'md' if item == 'markdown' else item for item in formats})
        result.extend({'kind': 'document', 'format': item, 'support': 'committed_publication'} for item in formats)
    return result


def deliverable_goals(intent, records, candidate):
    from harness.compat.semantics import resolve
    successful = [item for item in records if isinstance(item, dict) and (item.get('result') or {}).get('ok') is True
                  and not (item.get('result') or {}).get('error')]
    goals = []
    for index, declaration in enumerate(intent.get('requested_deliverables', ())):
        kind = declaration['kind']
        evidence, status = [], 'pending'
        for item in successful:
            value = item['result']
            data = value.get('data')
            semantic = resolve(item['name'], (value.get('methodology') or {}).get('capability_semantics'))
            if kind == 'source_material' and semantic.role in {'metadata', 'knowledge_read'}:
                evidence.append({'call_id': item.get('call_id'), 'capability': item['name']})
            if (kind == 'document' and semantic.role == 'artifact' and isinstance(data, dict)):
                publication = data.get('artifact') or data.get('publication')
                if (isinstance(publication, dict) and isinstance(publication.get('sha256'), str)
                        and re.fullmatch('[a-f0-9]{64}', publication['sha256'])
                        and PurePosixPath(publication.get('path') or publication.get('name') or '').suffix.casefold()
                            == '.' + declaration['format']):
                    evidence.append({'call_id': item.get('call_id'), 'capability': item['name'],
                        'sha256': publication['sha256'], 'path': publication.get('path') or publication.get('name'),
                        'artifact_id': publication.get('id')})
        if evidence:
            status = 'published' if kind == 'document' else 'source_material_observed'
        elif kind == 'diagram' and candidate and re.search(r'```mermaid\s*\n[\s\S]+?\n```', candidate):
            status = 'present_in_candidate'
        goals.append({'id': 'deliverable:' + str(index), **deepcopy(declaration), 'status': status, 'evidence': evidence,
            'semantic_completeness_certified': False})
    return goals


def prerequisite_graph(items):
    """Only receipt references and explicit input gaps can form dependencies."""
    inputs, dependencies = {}, {}
    for item in items:
        node = item['obligation_id']
        dependencies[node] = []
        refs = [item.get('definition_reference'), item.get('completion_action_reference'), item.get('candidate_reference')]
        refs += [action.get('_source_reference') for action in item.get('actions', ())]
        for reference in refs:
            if not isinstance(reference, dict) or reference.get('name') != 'harness_read_result':
                continue
            args = reference.get('arguments')
            if (not isinstance(args, dict) or not isinstance(args.get('result_id'), str)
                    or not isinstance(args.get('view_sha256'), str)):
                continue
            from .investigation_plan import fingerprint
            identifier = 'receipt:' + fingerprint(args)
            inputs.setdefault(identifier, {'id': identifier, 'kind': 'authorized_result_reference',
                'status': 'observed_reference', 'read': deepcopy(reference), 'grants_authority': False})
            if identifier not in dependencies[node]:
                dependencies[node].append(identifier)
        for argument in item.get('requires_arguments', ()):
            from .investigation_plan import fingerprint
            identifier = 'input:' + fingerprint([item['kind'], item['key'], argument])
            inputs.setdefault(identifier, {'id': identifier, 'kind': 'required_argument', 'name': argument,
                'status': 'unresolved', 'grants_authority': False})
            dependencies[node].append(identifier)
    return list(inputs.values()), dependencies
