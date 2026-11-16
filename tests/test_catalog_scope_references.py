"""Source scope derives from typed resources, not prose or provenance scalars."""
from harness.data.catalog_assurance import catalog_source_scope


def test_deep_non_reference_provenance_does_not_make_a_real_sql_scope_incomplete():
    data = {'upstream_inputs': {'datasets': [{'dataset': {'id': 'data://silver/silver/d_user',
        'observations': [{'connector': 'dbt', 'provenance': {'confidence': 0.9, 'method': 'declared'}}]}}]},
        'table': 'data://gold_build/gold_build/f_purchase_order_item',
        'hints': {'source': 'Use its observed catalog source alias; resolve ambiguous objects before inspection.'}}
    assert catalog_source_scope(data) == {'sources': ['dbt', 'gold_build', 'silver'], 'complete': True}


def test_lineage_edge_ids_and_publication_categories_are_not_connection_aliases():
    data = {'nodes': [{'id': 'data://silver/silver/d_user'}, {'id': 'data://gold_build/gold_build/f_purchase_order_item'}],
        'edges': [{'source': 'etl://dbt/operations/user', 'target': 'data://silver/silver/d_user'},
            {'source': 'urn:publication:operation:abc', 'target': 'data://gold_build/gold_build/f_purchase_order_item'},
            {'source': 'exposure_schema', 'target': 'namespace'}]}
    assert catalog_source_scope(data) == {'sources': ['gold_build', 'silver'], 'complete': True}


def test_allowed_source_aliases_filter_metadata_without_exposing_unavailable_names():
    scope = catalog_source_scope({'db': 'business', 'resource': 'data://private/main/orders'},
        allowed_sources=['business'])
    assert scope == {'sources': ['business'], 'complete': False}


def test_a_real_source_hidden_in_deep_metadata_still_fails_closed():
    value = 'data://unverified/main/orders'
    for _ in range(9):
        value = {'nested': value}
    scope = catalog_source_scope({'resource': 'data://business/main/orders', 'deep': value})
    assert scope == {'sources': ['business'], 'complete': False}


def test_typed_alias_in_a_sql_selection_at_the_last_visited_container_is_collected():
    data = {'matches': [{'match_context': [{'inspect_match': {'arguments': {
        'sql_selection': {'connector': 'dbt'}}}}]}]}
    assert catalog_source_scope(data) == {'sources': ['dbt'], 'complete': True}
