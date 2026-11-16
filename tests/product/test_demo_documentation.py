"""The operator package keeps complete, navigable product and demo guides."""
import shutil

import pytest

from harness.product.documentation import DOCUMENTATION_FILES
from tools import build_demo_release
from tools.check_documentation import check, documents


def embedded_product(tmp_path):
    product = tmp_path / 'product'
    for name in DOCUMENTATION_FILES:
        destination = product / 'docs' / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(build_demo_release.ROOT / 'docs' / name, destination)
    destination = product / 'product/connectors/README.md'
    destination.parent.mkdir(parents=True)
    shutil.copyfile(build_demo_release.ROOT / 'product/connectors/README.md', destination)
    return product


def test_packaged_demo_and_embedded_product_links_are_self_contained(tmp_path):
    product = embedded_product(tmp_path)
    bundle = tmp_path / 'demo'
    bundle.mkdir()
    marker = '\nEmbedded product documentation marker.\n'
    with (product / 'docs/README.md').open('a') as stream:
        stream.write(marker)
    build_demo_release.copy_documentation(product, bundle)
    assert marker in (bundle / 'docs/README.md').read_text()
    assert (bundle / 'DEMO/environment/source-provenance.json').is_file()
    assert 'DEMO/README.md' in (bundle / 'README.md').read_text()
    result = check(bundle, documents(bundle, bundle=True))
    assert result['errors'] == []
    assert result['documents'] >= len(DOCUMENTATION_FILES) + 6


def test_missing_embedded_product_guide_is_not_replaced_by_checkout(tmp_path):
    product = embedded_product(tmp_path)
    (product / 'docs/INSTALLATION/DEPLOY.md').unlink()
    bundle = tmp_path / 'demo'
    bundle.mkdir()
    with pytest.raises(ValueError, match='regular build inputs'):
        build_demo_release.copy_documentation(product, bundle)
