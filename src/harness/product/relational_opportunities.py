"""Bounded relational investigation, separate from proof and authorization.

An observed predicate is a hypothesis worth investigating, not a certified
relationship. This module neither queries a source nor changes knowledge.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
from urllib.parse import unquote, urlsplit

from harness.data.sources import parse_resource

from .methodology_intent import normalized


MAX_SELECTED = 2


def _versions(proof):
    return {source['source']: sorted((item.get('connector'), item.get('snapshot_id'), item.get('content_version'))
            for item in source.get('observations', ())) for source in (proof or {}).get('sources', ())
            if isinstance(source, dict) and isinstance(source.get('source'), str)}


def declared_grains(row):
    """Retain declared constraints as hypotheses, never as physical primary keys."""
    try:
        metadata = json.loads(row.get('metadata_json', '{}'))
        hypotheses = metadata.get('properties', {}).get('declared_schema', {}).get('key_hypotheses', [])
    except (TypeError, ValueError, AttributeError):
        return []
    columns = {column.get('name') for column in row.get('columns', ()) if isinstance(column, dict)}
    return [deepcopy(item) for item in hypotheses[:32] if isinstance(item, dict)
            and item.get('authority') == 'declared' and item.get('status') == 'hypothesis'
            and item.get('physical_schema_verified') is False and item.get('measured') is False
            and isinstance(item.get('columns'), list) and item['columns']
            and all(isinstance(column, str) and column in columns for column in item['columns'])]


def grain_hypothesis(row):
    """Choose only an explicit unambiguous key, still requiring live validation.

    A declared uniqueness constraint is a testable grain hypothesis, not proof
    of uniqueness or business meaning. Neither column names nor join keys are
    candidates by themselves.
    """
    if row.get('schema_conflict'):
        return None
    primary = sorted(column['name'] for column in row.get('columns', ())
                     if isinstance(column, dict) and column.get('primary_key') is True)
    if primary:
        return {'columns': primary, 'basis': 'observed_primary_key',
                'status': 'hypothesis', 'measured': False, 'business_grain_established': False}
    try:
        declared = json.loads(row.get('metadata_json', '{}')).get('properties', {}).get('declared_schema', {})
    except (TypeError, ValueError, AttributeError):
        return None
    if (not isinstance(declared, dict) or declared.get('constraint_hypotheses_truncated')
            or not isinstance(declared.get('key_hypotheses', []), list)
            or len(declared.get('key_hypotheses', [])) > 32):
        return None
    candidates = {tuple(sorted(set(item['columns']))) for item in declared_grains(row)
                  if item.get('kind') in {'primary_key', 'unique'}
                  and item.get('scope') == 'dataset_rows' and item.get('requires_scope_review') is False}
    if len(candidates) != 1:
        return None
    return {'columns': list(next(iter(candidates))), 'basis': 'declared_key',
            'status': 'hypothesis', 'measured': False, 'business_grain_established': False}


def relational_request(request, intent):
    """A dictionary or an explicit documentary restriction needs no data ritual."""
    if ("explicit_context_only" in intent.get("basis", ())
            or intent.get("reuse_requested") or intent.get("reuse_existing_findings_only")
            or intent.get("measurement_family", "data") != "data"):
        return False
    value = normalized(request)
    if re.search(r"\b(?:sans sql|sans (?:aucune? )?(?:mesure|requete)|no sql|"
                 r"do not (?:measure|execute)|don't (?:measure|execute))\b", value):
        return False
    return bool(re.search(
        r"\b(?:reli\w*|relat\w*|jointur\w*|rapproch\w*|join\w*|link\w*|"
        r"mode[l]+is\w*|mode[l]+ed|mode[l]+ling)\b", value))


def current_catalogue(proof, *, clock=None):
    """Recheck the receipt deadline; a verified receipt is not timeless."""
    from harness.data.catalog_freshness import clock_freshness

    if (not isinstance(proof, dict) or proof.get("state") != "verified"
            or proof.get("source_scope_complete") is not True):
        return False
    sources = proof.get("sources")
    if not isinstance(sources, list) or not sources:
        return False
    now = datetime.now(timezone.utc).timestamp() if clock is None else clock
    for source in sources:
        if not isinstance(source, dict) or source.get("state") != "verified":
            return False
        observations = source.get("observations")
        if not isinstance(observations, list) or not observations:
            return False
        for observed in observations:
            if (not isinstance(observed, dict) or observed.get("state") != "verified"
                    or any(not observed.get(key) for key in ("connector", "snapshot_id", "content_version"))
                    or clock_freshness(observed, now)[0] != "fresh"):
                return False
    return set(proof.get("sources_used", ())) == {source.get("source") for source in sources}


def catalogue_covers(proof, definition, operation=None):
    sources = {parse_resource(definition[side])[0] for side in ('source', 'target')}
    if isinstance(operation, str) and operation.startswith('etl://'):
        sources.add(unquote(urlsplit(operation).netloc))
    return sources <= set((proof or {}).get('sources_used', ()))


def _rank(item, focus, request):
    def name(value):
        try:
            return parse_resource(value)[2]
        except ValueError:
            return None
    endpoints = {item["source"], item["target"]}
    names = {name(value) for value in focus if value.startswith("data://")} - {None}
    endpoint_names = {name(value) for value in endpoints} - {None}
    words = set(re.findall(r"[a-z0-9_]+", normalized(request)))
    direct = bool(endpoints & focus)
    # A same-name observation is relevance only, never physical equivalence.
    named = bool(endpoint_names & names)
    mentioned = bool(endpoint_names & words)
    risk = item.get("predicate_features", {})
    return (-int(item.get('relevance',{}).get('requested_operation') is True),
            -int(direct), -int(mentioned), -int(named),
            -int(risk.get("conditional", False)), -int(risk.get("composite_key", False)),
            item["source"], item["target"], item["predicate_key"])


def select(candidates, focus, request):
    return sorted(candidates, key=lambda item: _rank(item, set(focus), request))[:MAX_SELECTED]


def _consulted_subjects(records):
    """Exact successful metadata targets resolve business wording without translation.

    Broad search hits, model prose, later measurements and incidental neighbours
    are not a declaration of the question's analytical scope.
    """
    selected=set()
    for record in records:
        result=record.get('result') or {}
        methodology=result.get('methodology') or {}
        if result.get('ok') is not True or result.get('error') or methodology.get('phase')!='metadata':continue
        arguments=record.get('arguments') or {}
        focused=(methodology.get('review') or {}).get('focus_subjects',())
        table=arguments.get('table') or arguments.get('table_name')
        source=arguments.get('db') or arguments.get('source')
        namespace=arguments.get('schema') or arguments.get('schema_name')
        for resource in focused:
            if not isinstance(resource,str):continue
            try:coordinate=parse_resource(resource)
            except ValueError:continue
            if resource in (arguments.get('resource'),table) or coordinate==(source,namespace,table):
                selected.add(resource)
    return selected


def investigation_scope(records,request):
    """Pin the request's observed subjects before controls expand their focus.

    The scope contains subjects, not an operation or SQL quota. All predicates
    concerning these subjects can be investigated through the display window.
    """
    latest={}
    for record in records:
        result=record.get('result') or {}
        if result.get('ok') is not True or result.get('error'):continue
        review=(result.get('methodology') or {}).get('review') or {}
        for item in (review.get('relational_opportunities') or {}).get('candidates',[]):
            if isinstance(item,dict) and isinstance(item.get('predicate_key'),str):latest[item['predicate_key']]=item
    if not latest:return None
    resources=set();operations=set();matched=set()
    endpoint_names={}
    operation_names={}
    for item in latest.values():
        for side in ('source','target'):
            value=item.get(side)
            if not isinstance(value,str):continue
            try:source,namespace,name=parse_resource(value)
            except ValueError:continue
            for label in (name,namespace+'.'+name,source+'.'+namespace+'.'+name):
                endpoint_names.setdefault(label.casefold(),set()).add(value)
        operation=(item.get('provenance') or {}).get('operation')
        if isinstance(operation,str):
            label=unquote(operation).rsplit('/',1)[-1].rsplit('.',1)[-1]
            operation_names.setdefault(label.casefold(),set()).add(operation)
    for item in latest.values():
        matched.update(value for value in (item.get('relevance') or {}).get('matched_resources',[])
            if isinstance(value,str) and value.startswith('data://'))
        for side in ('source','target'):
            value=item.get(side)
            if not isinstance(value,str):continue
            if value in request:
                resources.add(value)
        operation=(item.get('provenance') or {}).get('operation')
        if isinstance(operation,str):
            if operation in request:operations.add(operation)
    for label,identities in endpoint_names.items():
        if len(identities)==1 and re.search(r'(?<![\w.])'+re.escape(label)+r'(?![\w.])',request,re.IGNORECASE):
            resources.update(identities)
    for label,identities in operation_names.items():
        if len(identities)==1 and len(label)>=3 and re.search(
                r'(?<![\w])'+re.escape(label)+r'(?![\w])',request,re.IGNORECASE):operations.update(identities)
    # Explicit resolved subjects override a broader observation's incidental
    # focus. Merely consulting an operation never requests all of its relations.
    explicit=bool(resources)
    resolved=False
    if not resources:resources=matched
    if not resources and not operations:
        consulted=_consulted_subjects(records)
        endpoints={item[side] for item in latest.values() for side in ('source','target')}
        resources=consulted & endpoints
        # A cross-layer name is relevance, never source equivalence. Only one
        # observed endpoint of a deliberately targeted writer may be selected.
        writer_endpoints={item[side] for item in latest.values() for side in ('source','target')
            if (item.get('relevance') or {}).get('requested_operation') is True}
        names={}
        for resource in writer_endpoints:
            names.setdefault(parse_resource(resource)[2],set()).add(resource)
        for resource in consulted:
            identities=names.get(parse_resource(resource)[2],set())
            if len(identities)==1:resources.update(identities)
        resolved=bool(resources)
    return {'schema_version':1,'request_sha256':hashlib.sha256(request.encode()).hexdigest(),
        'resources':sorted(resources),'operations':sorted(operations),
        'anchor_basis':'explicit_resource_identity' if explicit else
            'resolved_metadata_subjects' if resolved else 'authorized_observation_focus',
        'selection_mode':'between_requested_resources' if (explicit or resolved) and len(resources)>1 else 'incident_relations'}


def build_opportunities(relations, *, request, intent, focus, freshness, evidence, focus_operations=()):
    """Expose exact candidates and their prerequisites without selecting a grain."""
    applicable = relational_request(request, intent)
    candidates = []
    current = current_catalogue(freshness)
    for index, relation in enumerate(relations):
        definition = relation.get("definition")
        if (not applicable or not isinstance(definition, dict)
                or relation.get("predicate_complete") is not True
                or relation.get("status") != "observed"):
            continue
        unsupported = evidence.measurement_support(definition)
        missing = [side for side in ("source", "target") if not definition.get(side + "_grain")]
        reason = unsupported or ("catalogue_not_current" if not current else None) or (
            'relation_catalogue_scope_unconfirmed'
            if not catalogue_covers(freshness, definition, relation.get('operation')) else None)
        supported = reason is None
        actions = [deepcopy(action) for action in relation.get("next_actions", ())
                   if action.get("purpose") == "compare_existing_relation" or supported
                   and action.get("purpose") in {
                       "read_observed_grain_columns", "observe_candidate_grain",
                       "test_explicit_grain_candidate", "measure_complete_relation"}]
        completion = relation.get('completion_action')
        if (supported and missing and isinstance(completion, dict)
                and completion.get('name') == 'validate_join' and completion.get('requires_arguments')):
            actions.append(deepcopy(completion))
        if supported and not any(action.get("name") in {"validate_join", "profile_table", "check_duplicates"}
                                 for action in actions):
            supported, reason = False, "relation_measurement_tool_unavailable"
        endpoints = [definition[side] for side in ("source", "target")]
        candidates.append({
            "predicate_key": relation["predicate_key"], "relation_id": relation["id"],
            "relation_index": index, "definition_ref": f"/methodology/review/relations/{index}/definition",
            "source": endpoints[0], "target": endpoints[1], "keys": deepcopy(definition["keys"]),
            "source_role": definition.get("source_role"), "target_role": definition.get("target_role"),
            "authority": "authenticated_request_and_authorized_catalogue",
            "relevance": {"basis": "observed_relation_in_requested_context",
                          "requested_operation":relation.get('operation') in focus_operations,
                          "matched_resources": sorted(set(endpoints) & set(focus))},
            "predicate_features": {"conditional": bool(definition.get("conditions") or definition.get("temporal")),
                                   "composite_key": len(definition["keys"]) > 1},
            "feasibility": {"supported": supported, "ready": supported and not missing,
                            "reason": reason or ("grain_hypothesis_required" if missing else None),
                            "missing_grains": missing, "catalog_state": freshness.get("state", "unknown"),
                            "data_freshness": "not_measured", "recheck_on_execution": True},
            "scope": {key: relation.get(key) for key in
                      ("semantic_scope", "population_status", "population_scope_ref")}
                     | {"assurance": "binary_predicate_only"},
            "provenance": {"operation": relation.get("operation"),
                           "ref": definition.get("provenance", {}).get("ref")},
            "context_key": hashlib.sha256(json.dumps([definition, _versions(freshness)],
                sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
            "next_actions": actions,
        })
    selected = select(candidates, focus, request)
    return {"schema_version": 1,
            "status": "available" if any(item["feasibility"]["supported"] for item in candidates)
                      else "blocked" if candidates else "not_applicable",
            "selection_basis": "authenticated_relational_request",
            "selected": selected, "candidates": candidates,
            "deferred_count": max(0, len(candidates) - len(selected)),
            "certifies_data": False, "automatic_execution": False}


def review_opportunities(records, *, request, intent, focus, permissions, available, resolved, investigation=None):
    """Select useful work from current-authority receipts, never assistant prose."""
    if not relational_request(request, intent) or intent.get("empirical_required"):
        return []
    investigation=investigation if investigation is not None else investigation_scope(records,request)
    if investigation is None:return []
    anchors=set(investigation.get('resources',()))
    operations=set(investigation.get('operations',()))
    latest = {}
    comparisons = set()
    current_versions = {}
    for record in records:
        result = record.get("result", {})
        if result.get("ok") is not True or result.get("error"):
            continue
        args = record.get("arguments") or {}
        if (record.get("name") in {"legacy.km_list", "knowledge.list"}
                and result.get('cached') is not True and result.get('replayed') is not True):
            if all(isinstance(args.get(side), str) for side in ("source", "target")):
                comparisons.add((args["source"], args["target"]))
        methodology = result.get("methodology") or {}
        current_versions.update(_versions(methodology.get('catalog_freshness')))
        opportunity = (methodology.get("review") or {}).get("relational_opportunities") or {}
        for item in opportunity.get("candidates", ()):
            if isinstance(item, dict) and isinstance(item.get("predicate_key"), str):
                latest[item["predicate_key"]] = (item, record, methodology.get("catalog_freshness"))
    candidates = []
    for key, (item, record, proof) in latest.items():
        result = record["result"]
        endpoints={item['source'],item['target']}
        related=(endpoints<=anchors if investigation.get('selection_mode')=='between_requested_resources'
            else bool(endpoints&anchors))
        if not (related or
                (item.get('provenance') or {}).get('operation') in operations):continue
        if (key in resolved or "source.sample" not in permissions
                or result.get("cached") is True or result.get("replayed") is True
                or not current_catalogue(proof) or item.get("feasibility", {}).get("supported") is not True):
            continue
        if any(current_versions.get(source) != version for source, version in _versions(proof).items()):
            continue
        value = deepcopy(item)
        compared = (value["source"], value["target"]) in comparisons
        value["stage"] = "investigate" if compared else "compare_exact_endpoints"
        value["next_actions"] = [action for action in value.get("next_actions", ())
                                 if action.get("name") in available and
                                 (action.get("purpose") != "compare_existing_relation" if compared
                                  else action.get("purpose") == "compare_existing_relation")]
        if value["next_actions"]:
            value["source_call_id"] = record.get("call_id")
            candidates.append(value)
    return select(candidates, focus, request)


def trim_opportunities(review):
    """Keep pointers aligned when size bounds defer a whole operation."""
    opportunity = review.get("relational_opportunities")
    if not isinstance(opportunity, dict):
        return
    def relation_identity(relation):
        return relation.get('predicate_key'),relation.get('population_scope_ref'),relation.get('operation')
    def candidate_identity(candidate):
        return (candidate.get('predicate_key'),candidate.get('scope',{}).get('population_scope_ref'),
                candidate.get('provenance',{}).get('operation'))
    positions = {relation_identity(relation): index for index, relation in enumerate(review.get("relations", ()))}
    retained = []
    for item in opportunity.get("candidates", ()):
        index = positions.get(candidate_identity(item))
        if index is not None:
            item["relation_index"] = index
            item["definition_ref"] = f"/methodology/review/relations/{index}/definition"
            retained.append(item)
    opportunity["candidates"] = retained
    chosen={candidate_identity(item) for item in opportunity.get('selected',())}
    opportunity["selected"] = [item for item in retained if candidate_identity(item) in chosen]
    opportunity["deferred_count"] = max(0, len(retained) - len(opportunity["selected"]))
