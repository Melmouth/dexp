"""Bound inline review by deferring whole operations, never predicate fragments."""
from __future__ import annotations

from copy import deepcopy
import json

from .methodology_sql import predicate_key
from harness.data.sources import parse_resource


def encoded_size(value):
    return len(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode())


def bound_review(review,budget,*,available):
    if encoded_size(review)<=budget:return review
    review=deepcopy(review)
    focus=set(review.get('focus_subjects',[]))
    focus_operations=set(review.get('focus_operations',[]))
    operations={item['operation'] for item in review.get('relations',[]) if item.get('operation')}
    def priority(operation):
        return (operation in focus_operations,
                any(focus & {item.get('source'),item.get('target')} for item in review['relations']
                    if item.get('operation')==operation),operation)
    for operation in sorted(operations,key=priority):
        scopes={key for key,value in review.get('population_scopes',{}).items()
                if value.get('operation_ref')==operation}
        context=next((value for key,value in review.get('population_scopes',{}).items() if key in scopes),{})
        review['relations']=[item for item in review['relations'] if item.get('operation')!=operation]
        needed={item['definition'][side] for item in review['relations'] if isinstance(item.get('definition'),dict)
                for side in ('source','target')}
        review['observed_schemas']={key:value for key,value in review.get('observed_schemas',{}).items() if key in needed}
        from .relational_opportunities import trim_opportunities
        trim_opportunities(review)
        predicates={item['predicate_key'] for item in review['relations'] if item.get('predicate_key')}
        pairs={(item['definition']['source'],item['definition']['target']) for item in review['relations']
               if isinstance(item.get('definition'),dict)}
        coordinates={parse_resource(resource) for resource in needed | focus}
        review['population_scopes']={key:value for key,value in review.get('population_scopes',{}).items() if key not in scopes}
        review['empirical_checks']=[item for item in review.get('empirical_checks',[])
            if item.get('population_scope_ref') not in scopes and
            (not item.get('predicate_key') or item['predicate_key'] in predicates)]
        def retained(action):
            if action.get('population_scope_ref') in scopes:return False
            arguments=action.get('arguments',{})
            if action.get('name')=='validate_join' and isinstance(arguments.get('definition'),dict):
                return predicate_key(arguments['definition']) in predicates
            if action.get('name')=='km_list':return (arguments.get('source'),arguments.get('target')) in pairs
            if action.get('name') in {'describe_schema','profile_table','check_duplicates'}:
                return (arguments.get('db'),arguments.get('schema'),arguments.get('table')) in coordinates
            return True
        review['next_actions']=[action for action in review.get('next_actions',[]) if retained(action)]
        action=deepcopy(review.get('operation_inspections',{}).get(operation))
        if action and action.get('name') not in available:action=None
        review.setdefault('frontier',[]).append({'operation':operation,'reason':'methodology_review_size_frontier',
            'source_ref':{key:context[key] for key in ('operation_ref','provenance_ref','expression_sha256') if key in context},
            'next_action':action})
        if action:review['next_actions'].append(action)
        review['deferred_count']=review.get('deferred_count',0)+1
        review['status']='partial'
        if encoded_size(review)<=budget:return review
    # Tiny remaining space gets an explicit deferred receipt, not a falsely
    # complete empty review and not truncated definitions or business output.
    return {'schema_version':1,'phase':review.get('phase'),'intent':review.get('intent'),
        'status':'deferred','source_call_id':review.get('source_call_id'),
        'runtime_run_id':review.get('runtime_run_id'),'observed_subjects':[],
        'focus_subjects':[],'focus_operations':review.get('focus_operations',[]),
        'relations':[],'empirical_checks':[],
        'annotation_review':{'status':'deferred','eligible':False,'candidate':None,'next_actions':[]},
        'next_actions':[deepcopy(action) for operation in review.get('focus_operations',[])
            if (action:=review.get('operation_inspections',{}).get(operation)) and action.get('name') in available][:2],
        'frontier':[{'reason':'methodology_review_size_frontier',
            'source_call_id':review.get('source_call_id'),'path':'/data'}],
        'deferred_count':max(1,review.get('deferred_count',0)),
        'limitations':['Read the original result and inspect the relevant operation in a smaller scope.']}
