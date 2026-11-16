"""Common cardinality spellings have one canonical persisted meaning."""
from copy import deepcopy

import pytest

from harness.core.registry import validate
from harness.relations.models import CARDINALITY_ALIASES, RelationError, definition_revision, validate_definition
from harness.relations.schema import DEFINITION_SCHEMA


@pytest.mark.parametrize('word,canonical',CARDINALITY_ALIASES.items())
def test_word_input_is_declared_and_preserves_full_definition_and_revision(word,canonical):
    value={'schema_version':1,'name':'Relation','source':'data://source/main/orders',
        'target':'data://source/main/buyers','keys':[{'source':'buyer_id','target':'id'}],
        'conditions':{'op':'eq','left':{'side':'target','column':'deleted'},
            'right':{'type':'boolean','value':False}},'source_grain':['id'],'target_grain':['id'],
        'cardinality':word,'provenance':{'ref':'observed-source','method':'observed'}}
    before=deepcopy(value)
    validate(value,DEFINITION_SCHEMA)
    normalized=validate_definition(value)
    expected=validate_definition({**value,'cardinality':canonical})
    assert normalized==expected and normalized['cardinality']==canonical
    assert definition_revision(value)==definition_revision(expected)
    assert value==before


@pytest.mark.parametrize('value',['anything','M:1','many to one',True,[],{}])
def test_unknown_or_untyped_cardinality_is_never_repaired(value):
    definition={'schema_version':1,'name':'Relation','source':'data://source/main/a',
        'target':'data://source/main/b','keys':[{'source':'id','target':'id'}],
        'cardinality':value,'provenance':{'ref':'source'}}
    with pytest.raises(RelationError):validate_definition(definition)
