"""Adversarial storage SQL contracts, independent of any live source/database."""
from contextvars import copy_context

import pytest
from sqlglot import exp, parse_one

from harness.persistence.dialect import compile_statement
from harness.persistence.security import current_state_scope, state_scope


@pytest.mark.parametrize('value', [
    'WHERE 1', 'IS NOT NULL json_extract(x) CHAR(10)',
    '50% :named ? -- WHERE 1', 'a\\b\nWHERE 1',
    "l'achat fournisseur été 漢字", '"supplier"* OR "fournisseur"*',
    '%(__state_p0)s :__state_p0',
])
def test_quoted_values_never_become_sql_syntax(value):
    source = "SELECT '" + value.replace("'", "''") + "' AS content"
    statement, bindings, hidden = compile_statement(source)
    literals = list(parse_one(statement, read='postgres').find_all(exp.Literal))
    assert [literal.this for literal in literals if literal.is_string] == [value]
    assert bindings == () and hidden is False


def test_parameter_order_remains_source_order_across_nested_queries_and_literal_markers():
    statement, bindings, _ = compile_statement(
        "SELECT (SELECT ?) AS first,? AS second,':__state_p0 % ?' AS literal WHERE 1", ('a', 'b'))
    assert bindings == {'__state_p0': 'a', '__state_p1': 'b'}
    assert statement.count('%(__state_p0)s') == 1
    assert statement.count('%(__state_p1)s') == 1
    assert "':__state_p0 %% ?'" in statement
    assert 'WHERE TRUE' in statement


def test_named_parameters_do_not_interpolate_comment_or_literal_text():
    statement, values, _ = compile_statement(
        "SELECT :value,':value 100%' AS literal /* :value 20% */", {'value': 'observed'})
    assert statement.count('%(value)s') == 1
    assert "':value 100%%'" in statement and '20%%' in statement
    assert values == {'value': 'observed'}


def test_fts_rank_reuses_a_bound_query_without_rendering_its_private_value():
    private_query = '"fournisseur"* OR "suppliers"*'
    statement, values, _ = compile_statement(
        'SELECT f.rowid,bm25(resources_fts) FROM resources_fts f '
        'WHERE resources_fts MATCH ? ORDER BY bm25(resources_fts)', (private_query,))
    assert private_query not in statement
    assert list(values.values()) == [private_query]
    assert statement.count('%(__state_p0)s') == 3
    assert 'TO_JSONB(f)' in statement


def test_native_temporary_overlay_is_closed_and_does_not_add_an_identity_column():
    query = 'CREATE TEMP TABLE graph_nodes (LIKE "h_fixture".graph_nodes INCLUDING ALL) ON COMMIT DROP'
    assert compile_statement(query) == (query, (), False)
    with pytest.raises(ValueError):
        compile_statement(query + '; DROP TABLE graph_nodes')


def test_conflict_updates_keep_every_component_of_a_composite_key():
    columns = [('workspace', 'text', True, None, '', '', True),
               ('name', 'text', True, None, '', '', True),
               ('content', 'text', False, None, '', '', False),
               ('rowid', 'bigint', True, None, '', 'd', False)]
    statement, parameters, hidden = compile_statement(
        'INSERT OR REPLACE INTO notes(workspace,name,content) VALUES(?,?,?)',
        ('one', 'definition', None), columns=lambda _: columns)
    assert 'ON CONFLICT("workspace", "name")' in statement
    assert parameters['__state_p2'] is None
    assert hidden is True and 'RETURNING "rowid"' in statement


def test_state_identity_is_explicit_nested_and_never_inherited_by_another_context():
    clean = copy_context()
    assert current_state_scope().actor_id is None and not current_state_scope().service
    with state_scope('alice', 'workspace-a'):
        assert current_state_scope().actor_id == 'alice'
        assert clean.run(current_state_scope).actor_id is None
        with state_scope(service=True):
            assert current_state_scope().service and current_state_scope().actor_id is None
        assert current_state_scope().actor_id == 'alice' and not current_state_scope().service
    assert current_state_scope().actor_id is None and not current_state_scope().service


@pytest.mark.parametrize('arguments', [dict(actor_id=''), dict(workspace_id='a\x00b'), dict(service=1)])
def test_invalid_state_authority_cannot_enter_a_transaction(arguments):
    with pytest.raises(ValueError):
        with state_scope(**arguments):
            pass
