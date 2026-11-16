TEST_WORKERS ?= 4

.PHONY: install test check demo release
install:
	uv sync --locked --inexact --extra dev --extra data --extra mcp --extra product
	uv run python tools/cache_core_dependencies.py --download
	npm --prefix apps/console ci --ignore-scripts
test:
	uv run pytest -n $(TEST_WORKERS) --dist=loadfile
check:
	uv run ruff check src tests tools product/connectors
	uv run pytest -n $(TEST_WORKERS) --dist=loadfile
	uv run python tools/source_inventory.py --check
	uv run python tools/permission_inventory.py --check
	uv run python tools/documentation_inventory.py --check
	uv run python tools/check_documentation.py
	uv run python tools/check_parity.py
	npm --prefix apps/console run typecheck
	npm --prefix apps/console test
demo:
	uv run harness demo
release:
	uv run python tools/build_release.py --output dist/releases

.PHONY: product-build product-e2e product-release product-native-check product-state-check
product-build:
	npm --prefix apps/console run build

.PHONY: product-dependencies
product-dependencies:
	uv run python tools/cache_core_dependencies.py --profile product --download
	npm --prefix apps/console run licenses
product-e2e: product-build
	npm --prefix apps/console run test:e2e
product-native-check:
	uv run python tools/product_native_probe.py --output dist/qualification/codex-native.json
product-state-check:
	uv run python tools/qualify_shared_persistence.py --output dist/qualification/shared-state-$$(date -u +%Y%m%dT%H%M%SZ).json
product-release: product-build
	uv run python tools/build_product_release.py --output dist/product-releases
