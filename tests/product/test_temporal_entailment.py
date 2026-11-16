"""Generic order entailment; no source, client dataset or model is required."""
from copy import deepcopy

import pytest

from harness.product.analytical_contract import period_matches, sql_periods
from test_methodology_review import rig  # noqa: F401


PERIOD = {'status': 'resolved', 'mode': 'overlap', 'start': '2026-02-01', 'end': '2026-03-01'}
BASE = """SELECT e.actor_id, COUNT(DISTINCT i.id) AS entities
FROM events e JOIN intervals i ON i.id=e.interval_id
WHERE e.happened_on >= DATE '2026-02-01' AND e.happened_on < DATE '2026-03-01'
AND i.begins <= e.happened_on AND e.happened_on <= i.ends
GROUP BY e.actor_id"""


def inferred(sql):
    return [item for item in sql_periods(sql) if item.get('proof') == 'interval_contains_bounded_event']


def test_interval_at_a_bounded_event_has_explicitly_limited_meaning():
    facts = inferred(BASE)
    assert len(facts) == 1 and period_matches(PERIOD, facts)
    assert facts[0]['scope'] == 'executed_counted_role_only'
    assert facts[0]['business_correctness_certified'] is False
    assert facts[0]['event_column'] == 'happened_on'
    # This is neither a proof that every active entity has an event in this
    # month nor a validation of the buyer/actor attribution or counted grain.
    assert not any(key in facts[0] for key in ['population_complete', 'grain_validated', 'attribution_valid'])


@pytest.mark.parametrize('change', ['open_start', 'open_end', 'both', 'reverse', 'date_cast',
    'timestamp_cast', 'inclusive_month_end', 'transitive', 'quoted'])
def test_safe_conjunctions_open_endpoints_and_matching_monotone_casts(change):
    sql = BASE
    if change in {'open_start', 'both'}:
        sql = sql.replace('i.begins <= e.happened_on', '(i.begins IS NULL OR i.begins <= e.happened_on)')
    if change in {'open_end', 'both'}:
        sql = sql.replace('e.happened_on <= i.ends', '(i.ends IS NULL OR e.happened_on <= i.ends)')
    if change == 'reverse':
        sql = sql.replace("e.happened_on >= DATE '2026-02-01'", "DATE '2026-02-01' <= e.happened_on")
        sql = sql.replace("e.happened_on < DATE '2026-03-01'", "DATE '2026-03-01' > e.happened_on")
    if change in {'date_cast', 'timestamp_cast'}:
        kind = 'DATE' if change == 'date_cast' else 'TIMESTAMP'
        sql = sql.replace('e.happened_on', f'CAST(e.happened_on AS {kind})')
    if change == 'inclusive_month_end':
        sql = sql.replace("e.happened_on < DATE '2026-03-01'", "e.happened_on <= DATE '2026-02-28'")
    if change == 'transitive':
        sql = sql.replace('i.begins <= e.happened_on',
            'i.begins <= e.created_on AND e.created_on <= e.happened_on')
    if change == 'quoted':
        sql = sql.replace('i.begins', 'i."Interval Start"').replace('i.ends', 'i."Interval End"')
        sql = sql.replace('e.happened_on', 'e."Event Day"')
    facts = inferred(sql)
    assert period_matches(PERIOD, facts)
    if change in {'open_start', 'both'}:assert any(item['open_start_allowed'] for item in facts)
    if change in {'open_end', 'both'}:assert any(item['open_end_allowed'] for item in facts)


def test_counted_key_and_event_survive_renamed_nested_projections():
    inner = BASE.replace('SELECT e.actor_id, COUNT(DISTINCT i.id) AS entities',
        'SELECT e.actor_id, i.id AS entity_key').replace('GROUP BY e.actor_id', '')
    sql = ('WITH linked AS (' + inner + '), projected AS '
        '(SELECT actor_id, entity_key AS counted_key FROM linked) '
        'SELECT actor_id, COUNT(DISTINCT counted_key) FROM projected GROUP BY actor_id')
    assert period_matches(PERIOD, inferred(sql))


def test_event_bounds_inside_a_required_cte_constrain_the_same_projected_role():
    sql = """WITH bounded_events AS (
 SELECT actor_id, interval_id, happened_on FROM events
 WHERE happened_on >= DATE '2026-02-01' AND happened_on < DATE '2026-03-01'),
 copied_intervals AS (SELECT id,begins,ends FROM intervals)
 SELECT e.actor_id, COUNT(DISTINCT i.id) FROM bounded_events e
 JOIN copied_intervals i ON i.id=e.interval_id
 WHERE i.begins <= e.happened_on AND e.happened_on <= i.ends GROUP BY e.actor_id"""
    assert period_matches(PERIOD, inferred(sql))


@pytest.mark.parametrize('change', ['lower_or', 'interval_or', 'not', 'wrong_event', 'wrong_role',
    'mixed_roles', 'count_other_role', 'computed_key', 'left_join', 'right_join', 'full_join',
    'cross_join', 'strict_lower', 'missing_upper', 'inverted_window', 'inconsistent_interval',
    'timezone_cast', 'timezone_function', 'offset_literal', 'date_arithmetic', 'mixed_cast'])
def test_unsupported_or_incompatible_predicates_never_manufacture_overlap(change):
    sql = BASE
    if change == 'lower_or':
        sql = sql.replace("e.happened_on >= DATE '2026-02-01'", "(e.happened_on >= DATE '2026-02-01' OR e.flag=1)")
    if change == 'interval_or':
        sql = sql.replace('i.begins <= e.happened_on', '(i.begins <= e.happened_on OR i.flag=1)')
    if change == 'not':sql = sql.replace('i.begins <= e.happened_on', 'NOT (i.begins > e.happened_on)')
    if change == 'wrong_event':
        sql = sql.replace('i.begins <= e.happened_on AND e.happened_on <= i.ends',
            'i.begins <= e.created_on AND e.created_on <= i.ends')
    if change in {'wrong_role', 'mixed_roles'}:
        sql = sql.replace('WHERE ', 'JOIN intervals j ON j.id=e.other_id WHERE ')
        sql = sql.replace('i.begins', 'j.begins')
        if change == 'wrong_role':sql = sql.replace('i.ends', 'j.ends')
    if change == 'count_other_role':sql = sql.replace('DISTINCT i.id', 'DISTINCT e.id')
    if change == 'computed_key':sql = sql.replace('DISTINCT i.id', 'DISTINCT i.id+0')
    if change in {'left_join', 'right_join', 'full_join'}:
        sql = sql.replace('JOIN intervals', change.split('_')[0].upper() + ' JOIN intervals')
    if change == 'cross_join':sql = sql.replace('JOIN intervals i ON i.id=e.interval_id', 'CROSS JOIN intervals i')
    if change == 'strict_lower':sql = sql.replace("e.happened_on >= DATE", "e.happened_on > DATE")
    if change == 'missing_upper':sql = sql.replace("AND e.happened_on < DATE '2026-03-01'", '')
    if change == 'inverted_window':
        sql = sql.replace("e.happened_on >= DATE '2026-02-01'", "e.happened_on >= DATE '2026-04-01'")
    if change == 'inconsistent_interval':
        sql = sql.replace('i.begins <= e.happened_on AND e.happened_on <= i.ends',
            'i.begins > e.happened_on AND e.happened_on > i.ends AND i.begins <= i.ends')
    if change == 'timezone_cast':sql = sql.replace('e.happened_on', 'CAST(e.happened_on AS TIMESTAMPTZ)')
    if change == 'timezone_function':sql = sql.replace('e.happened_on', "(e.happened_on AT TIME ZONE 'Europe/Paris')")
    if change == 'offset_literal':sql = sql.replace("DATE '2026-02-01'", "TIMESTAMPTZ '2026-02-01 00:00:00+01'")
    if change == 'date_arithmetic':sql = sql.replace('i.begins <=', "(i.begins + INTERVAL '1 day') <=")
    if change == 'mixed_cast':
        sql = sql.replace('i.begins <= e.happened_on', 'i.begins <= CAST(e.happened_on AS DATE)')
    assert not inferred(sql)


def test_cte_reuse_keeps_distinct_role_instances_even_with_the_same_physical_origin():
    sql = BASE.replace('FROM events e JOIN intervals i ON i.id=e.interval_id',
        'FROM events e JOIN copied i ON i.id=e.interval_id JOIN copied j ON j.id=e.other_id')
    sql = 'WITH copied AS (SELECT id,begins,ends FROM intervals) ' + sql.replace('i.begins', 'j.begins').replace('i.ends', 'j.ends')
    assert not inferred(sql)


def test_unused_cte_and_unrelated_subquery_cannot_supply_an_event_window():
    unbounded = BASE.replace("e.happened_on >= DATE '2026-02-01' AND e.happened_on < DATE '2026-03-01'\nAND ", '')
    assert not inferred("WITH unused AS (SELECT * FROM events WHERE happened_on>=DATE '2026-02-01' "
        "AND happened_on<DATE '2026-03-01') " + unbounded)
    assert not inferred(unbounded.replace('WHERE ', "WHERE EXISTS(SELECT 1 FROM events x WHERE x.happened_on>=DATE '2026-02-01' "
        "AND x.happened_on<DATE '2026-03-01') AND "))


def test_finite_event_bounds_never_come_from_a_nullable_alternative():
    sql = BASE.replace("e.happened_on >= DATE '2026-02-01'", "(e.happened_on IS NULL OR e.happened_on>=DATE '2026-02-01')")
    assert not inferred(sql)


def test_temporal_proof_does_not_validate_a_missing_relational_grain(rig):
    from test_methodology_review import TOOLS, inspect_statement, record, relation, validated
    sql = BASE.replace('FROM events e JOIN intervals i', 'FROM main.orders e JOIN main.suppliers i')
    statement = record('execute_sql', phase='observation', args={'db': 'qa', 'sql': sql},
        data={'rows': [[1]]}, review={'statement_observations': [inspect_statement(sql,
            tables={('', 'main', 'orders'): 'data://qa/main/orders',
                ('', 'main', 'suppliers'): 'data://qa/main/suppliers'}, dialect='sqlite')]})
    incomplete = relation('unresolved')
    incomplete['definition']['source_grain'] = []
    incomplete['definition']['target_grain'] = []
    values = [validated(incomplete), statement]
    before = deepcopy(values)
    result = rig.controller('Quel acheteur a le plus de contrats en cours en février 2026 ?').evaluate(
        values, available_tools=TOOLS)
    assert result['state']['coverage']['count'] is True
    assert any(item['kind'] == 'grain_completion' for item in result['advisory'])
    assert not any(item['kind'] == 'grain_completion' for item in result['pending'])
    assert result['state']['business_correctness_certified'] is False and values == before
