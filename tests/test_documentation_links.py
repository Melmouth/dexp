"""Documentation checks detect broken packages as well as source navigation."""
from tools.check_documentation import DOCUMENTATION_FILES, anchors, check, documents


def test_local_links_reference_links_unicode_anchors_and_fences(tmp_path):
    home = tmp_path / 'README.md'
    guide = tmp_path / 'Guide métier.md'
    home.write_text('# Entrée\n\n[guide][g]\n\n[g]: <Guide métier.md#données-et-accès>\n\n```sh\n[not a link](missing.md)\n```\n')
    guide.write_text('# Données et accès\n\n[Accueil](README.md)\n\n# Données et accès\n')
    assert anchors(guide) == {'données-et-accès', 'données-et-accès-1'}
    assert check(tmp_path, [home, guide])['errors'] == []
    guide.write_text('# Renommé\n')
    assert 'missing anchor' in check(tmp_path, [home, guide])['errors'][0]


def test_relocated_bundle_cannot_point_outside_it(tmp_path):
    home = tmp_path / 'README.md'
    home.write_text('[source](../README.md)\n[Absent](docs/absent.md)\n[Web](https://example.invalid)')
    result = check(tmp_path, [home])
    assert len(result['errors']) == 2
    assert any('escapes distribution' in error for error in result['errors'])
    assert any('missing target' in error for error in result['errors'])
    assert result['external_links_fetched'] is False


def test_explicit_inline_html_anchor_is_checked(tmp_path):
    home = tmp_path / 'README.md'
    home.write_text('# Index\n\n[script](#script-example)\n\n<a id="script-example"></a>\n')
    assert 'script-example' in anchors(home)
    assert check(tmp_path, [home])['errors'] == []


def test_unreachable_guide_is_not_silently_dropped(tmp_path):
    home = tmp_path / 'README.md'
    home.write_text('# Home\n')
    guide = tmp_path / 'docs/orphan.md'
    guide.parent.mkdir()
    guide.write_text('[home](../README.md)')
    result = check(tmp_path, [home, guide], navigation=True)
    assert any('not reachable' in error for error in result['errors'])


def test_distribution_requires_its_entry_and_complete_contract_not_its_own_python(tmp_path):
    assert check(tmp_path, documents(tmp_path, bundle=True), bundle=True)['errors']
    # A relocated bundle is data. Its Python must not supply the checker contract.
    foreign = tmp_path / 'src/harness/product/documentation.py'
    foreign.parent.mkdir(parents=True)
    foreign.write_text('raise RuntimeError("Do not import distribution code")')
    for name in DOCUMENTATION_FILES:
        path = tmp_path / 'docs' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# Guide\n')
    missing_entry = check(tmp_path, documents(tmp_path, bundle=True), bundle=True)
    assert any('distribution entry guide' in error for error in missing_entry['errors'])
    (tmp_path / 'README.md').write_text('[Documentation](docs/README.md)')
    assert check(tmp_path, documents(tmp_path, bundle=True), bundle=True)['errors'] == []
    (tmp_path / 'docs' / DOCUMENTATION_FILES[-1]).unlink()
    missing_guide = check(tmp_path, documents(tmp_path, bundle=True), bundle=True)
    assert any('inventory' in error and DOCUMENTATION_FILES[-1] in error
               for error in missing_guide['errors'])
    (tmp_path / 'docs/private-planning.md').write_text('# Not part of the product')
    extra = check(tmp_path, documents(tmp_path, bundle=True), bundle=True)
    assert any('unexpected' in error and 'private-planning.md' in error for error in extra['errors'])


def test_reachable_guide_needs_navigation_to_another_guide(tmp_path):
    home = tmp_path / 'README.md'
    home.write_text('[guide](docs/guide.md)')
    guide = tmp_path / 'docs/guide.md'
    guide.parent.mkdir()
    guide.write_text('# Guide\n\n[Section](#guide)')
    result = check(tmp_path, [home, guide], navigation=True)
    assert result['errors'] == ['docs/guide.md: no link to another guide']
    guide.write_text(guide.read_text() + '\n[Accueil](../README.md)')
    assert check(tmp_path, [home, guide], navigation=True)['errors'] == []


def test_heading_duplicates_cannot_collide_with_existing_numbered_slugs(tmp_path):
    guide = tmp_path / 'README.md'
    guide.write_text('# Same\n\n# Same\n\n# Same-1\n\n# Same\n\n# Same-1\n')
    assert anchors(guide) == {'same', 'same-1', 'same-1-1', 'same-2', 'same-1-2'}
    guide.write_text('# Same-1\n\n# Same\n\n# Same\n')
    assert anchors(guide) == {'same-1', 'same', 'same-2'}
