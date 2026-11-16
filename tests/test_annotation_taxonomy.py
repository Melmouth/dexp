"""Annotation categories stay identical across storage, imports and public APIs."""

from tools.compatibility_baseline import baseline_path
import ast
from pathlib import Path
import sqlite3

import pytest

from harness.compat.catalog_bridge import SharedCatalog
from harness.compat import LegacyBridge
from harness.compat.contracts import FINITE_CHOICES, input_schema
from harness.knowledge import annotation_store
from harness.core import Registry, Runtime
from harness.core.registry import ValidationError, validate
from harness.data import DataService, Source
from harness.data.annotations import ANNOTATION_CATEGORIES, category_audit, normalize_note_categories


RESOURCE = 'data://business/main/suppliers'


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / 'business.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE suppliers(id INTEGER)')
    service = DataService(tmp_path / 'state', [Source('business', 'sqlite', str(path))])
    service.refresh('business')
    return service


def read_all(service, table):
    with service._connect() as db:
        return [dict(row) for row in db.execute('SELECT * FROM ' + table)]


def previous_native_category(service, category='note'):
    """Simulate a row written by a pre-taxonomy native runtime."""
    created = service.annotate(RESOURCE, 'Previous practical advice', 'tip', 'operator review')
    with service._connect() as db:
        db.execute('DROP TRIGGER annotation_category_update')
        db.execute('UPDATE annotations SET kind=? WHERE id=?', (category, created['id']))
    DataService(service.workspace, list(service.sources.values()))
    return created


def test_exact_categories_match_inert_original_and_both_advertised_contracts(catalog):
    source = baseline_path('scripts/data_analysis/annotation_store.py')
    assignment = next(node for node in ast.parse(source.read_text()).body
                      if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == 'VALID_CATEGORIES'
                              for target in node.targets))
    original = ast.literal_eval(assignment.value.args[0])
    registry = Registry()
    catalog.register(registry)
    specification = registry.get('data.annotate').input_schema['properties']['kind']
    assert set(ANNOTATION_CATEGORIES) == original == annotation_store.VALID_CATEGORIES
    assert set(FINITE_CHOICES[('doc_add', 'category')]) == original == set(specification['enum'])
    assert specification['default'] == 'tip'


@pytest.mark.parametrize('category', ANNOTATION_CATEGORIES)
def test_categories_round_trip_without_translation_or_invented_tags(catalog, category):
    SharedCatalog(catalog).install()
    native = catalog.annotate(RESOURCE, 'Native ' + category, category, 'review')
    store = annotation_store.AnnotationStore(str(catalog.path), sources=catalog.sources)
    assert 'ajoutée' in store.add('table', 'business', 'main', category,
                                'Historical ' + category, table_name='suppliers')
    assert {row['kind'] for row in read_all(catalog, 'annotations')} == {category}
    assert {row['category'] for row in read_all(catalog, 'data_annotations')} == {category}
    assert next(row for row in read_all(catalog, 'annotations') if row['id'] == native['id'])['status'] == 'proposed'
    assert category.upper()[:4] in store.lookup_full()  # Includes the historical visible category marker.


@pytest.mark.parametrize('category', ['note', 'business_rule', 'Warning', 'règle', 'custom_tag'])
def test_unknown_categories_are_rejected_before_persistence_and_by_storage(catalog, tmp_path, category):
    registry = Registry()
    catalog.register(registry)
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3', grants=['read', 'data.write'])
    result = runtime.call('data.annotate', {'resource': RESOURCE, 'text': 'Unchanged business fact',
        'kind': category, 'provenance': 'approved text'}, idempotency_key='invalid-category')
    assert not result.ok and result.error.code == 'invalid_arguments'
    with pytest.raises(ValueError, match='Annotation category'):
        catalog.annotate(RESOURCE, 'Unchanged business fact', category, 'approved text')
    with pytest.raises(sqlite3.IntegrityError, match='Unsupported annotation category'):
        with catalog._connect() as db:
            db.execute('INSERT INTO annotations VALUES(?,?,?,?,?,?,?)',
                       ('invalid', RESOURCE, category, 'Fact', 'proposed', 'review', '2026-01-01'))
    assert not read_all(catalog, 'annotations')


def test_default_and_legacy_import_keep_tip(catalog, tmp_path):
    catalog.annotate(RESOURCE, 'Native advice', provenance='review')
    legacy = tmp_path / 'legacy.sqlite3'
    store = annotation_store.AnnotationStore(str(legacy), sources=catalog.sources)
    assert 'ajoutée' in store.add('table', 'business', 'main', 'tip', 'Historical advice', table_name='suppliers')
    imported = catalog.import_legacy(str(legacy), {'business': 'business'})
    assert imported['imported']['annotations'] == 1
    assert {row['kind'] for row in read_all(catalog, 'annotations')} == {'tip'}


def test_reclassification_cannot_persist_a_free_tag(catalog):
    catalog.annotate(RESOURCE, 'Approved rule', 'rule', 'business review')
    before = read_all(catalog, 'annotations')
    with pytest.raises(sqlite3.IntegrityError, match='Unsupported annotation category'):
        with catalog._connect() as db:
            db.execute("UPDATE annotations SET kind='business_rule'")
    assert read_all(catalog, 'annotations') == before


def test_search_unknown_category_cannot_masquerade_as_no_existing_annotations(catalog):
    store = annotation_store.AnnotationStore(str(catalog.path), sources=catalog.sources)
    store.add('table', 'business', 'main', 'rule', 'Approved business rule', table_name='suppliers')
    assert 'Approved business rule' in store.search('business', category='rule')
    assert store.search('business', category='business_rule').startswith('Erreur : category invalide')
    manifest = {tool['name']: tool for tool in LegacyBridge.manifest()}
    for name, arguments in (
        ('doc_search', {'query': 'business', 'category': 'business_rule'}),
        ('doc_search_batch', {'queries': ['business'], 'category': 'business_rule'}),
        ('doc_search_batch', {'queries': [{'query': 'business', 'category': 'business_rule'}]}),
    ):
        with pytest.raises(ValidationError):
            validate(arguments, input_schema(manifest[name]))
    assert len(read_all(catalog, 'data_annotations')) == 1


def test_prior_note_requires_explicit_normalization_and_preserves_both_records(catalog):
    previous = previous_native_category(catalog)
    shared = SharedCatalog(catalog)
    report = shared.install()
    assert report['annotation_categories']['noncanonical'] == {'note': 1}
    before_native = read_all(catalog, 'annotations')
    before_legacy = read_all(catalog, 'data_annotations')
    assert before_native[0]['kind'] == 'note' and before_legacy[0]['category'] == 'tip'
    with catalog._connect() as db:
        db.execute('BEGIN')
        assert normalize_note_categories(db)['normalized_note_to_tip'] == 1
        assert db.in_transaction
        assert normalize_note_categories(db)['normalized_note_to_tip'] == 0
    after_native = read_all(catalog, 'annotations')
    assert after_native == [{**before_native[0], 'kind': 'tip'}]
    assert read_all(catalog, 'data_annotations') == before_legacy
    assert after_native[0]['id'] == previous['id']
    assert shared.report()['annotation_categories']['noncanonical'] == {}


def test_category_normalization_stays_inside_callers_transaction(catalog):
    previous_native_category(catalog)
    before = read_all(catalog, 'annotations')
    with catalog._connect() as db:
        db.execute('BEGIN')
        normalize_note_categories(db)
        db.rollback()
    assert read_all(catalog, 'annotations') == before


def test_unknown_preexisting_category_is_preserved_and_reported_not_guessed(catalog):
    previous_native_category(catalog, 'unclassified_previous_kind')
    before = read_all(catalog, 'annotations')
    report = SharedCatalog(catalog).install()
    assert report['unprojected_native_annotations'] == 1
    assert report['annotation_categories']['noncanonical'] == {'unclassified_previous_kind': 1}
    with catalog._connect() as db:
        assert normalize_note_categories(db)['normalized_note_to_tip'] == 0
        assert category_audit(db)['noncanonical'] == {'unclassified_previous_kind': 1}
    assert read_all(catalog, 'annotations') == before


def test_conflicting_prior_category_aborts_without_rewriting_approved_history(catalog):
    previous_native_category(catalog)
    SharedCatalog(catalog).install()
    with catalog._connect() as db:
        db.execute('INSERT INTO shared_catalog_guard VALUES(1)')
        db.execute("UPDATE data_annotations SET category='rule'")
        db.execute('DELETE FROM shared_catalog_guard')
    before_native, before_legacy = read_all(catalog, 'annotations'), read_all(catalog, 'data_annotations')
    with catalog._connect() as db:
        with pytest.raises(ValueError, match='explicit business review'):
            normalize_note_categories(db)
        assert not db.execute('SELECT 1 FROM shared_catalog_guard').fetchone()
    assert read_all(catalog, 'annotations') == before_native
    assert read_all(catalog, 'data_annotations') == before_legacy
