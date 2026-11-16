"""Static facts never bootstrap application code; generated blocks are atomic."""

from dataclasses import asdict
import importlib.util

import pytest

from harness.reporting import source_facts as facts
from harness.reporting.documentation import apply, regenerate, render_block
from tools.compatibility_baseline import baseline_path


def oracle():
    path = baseline_path("scripts/doc_facts.py")
    spec = importlib.util.spec_from_file_location("_reference_document_facts", path)
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_static_decorated_contracts_members_and_calls_keep_oracle_semantics(tmp_path):
    target = tmp_path / "target.py"
    target.write_text('''raise RuntimeError("Never execute source while documenting it")
class Service:
    """Service description."""
    def run(self): pass
@mcp.tool()
def fetch(name: str, limit: int = 5) -> str:
    """Fetch description."""
    return name
''')
    (tmp_path / "caller.py").write_text("""from target import fetch, Service
import target as adapter
instance = Service()
def execute():
    fetch("x")
    adapter.fetch("y")
    instance.run()
""")
    old = oracle()
    assert [asdict(item) for item in facts.extract_tools(target)] == [
        asdict(item) for item in old.extract_tools(target)
    ]
    assert [asdict(item) for item in facts.extract_module_members(target)] == [
        asdict(item) for item in old.extract_module_members(target)
    ]
    assert [asdict(item) for item in facts.extract_cross_module_calls("target", tmp_path)] == [
        asdict(item) for item in old.extract_cross_module_calls("target", tmp_path)
    ]


def test_current_contracts_and_component_groups_are_complete_and_real():
    tools = facts.extract_tools()
    assert len(tools) == len({tool.name for tool in tools}) == 72
    assert all(facts.tool_module(tool.name) for tool in tools)
    assert sum(len(facts.tools_for_module(group)) for group in facts.BRIQUES) == 72
    for group in facts.DOCUMENTED_MODULES:
        assert facts.source_files_for(group)
        assert all(path.is_file() for path in facts.source_files_for(group))
    assert "72" in render_block("BRIQUE_TOOL_COUNTS:architecture")


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_only_marked_content_changes_and_unterminated_prose_is_preserved(tmp_path, newline):
    path = tmp_path / "report.md"
    prefix = "Introduction  " + newline + newline
    start = "**[BLOC GÉNÉRÉ AUTOMATIQUEMENT — clé: TOOL_COUNT_TOTAL:server — ne pas éditer à la main]**"
    end = "**[FIN DU BLOC GÉNÉRÉ]**"
    suffix = newline + "Conclusion exacte sans retour final  "
    path.write_bytes((prefix + start + newline + "obsolete" + newline + end + suffix).encode())
    assert apply(path)
    changed = path.read_bytes()
    assert changed.startswith(prefix.encode()) and changed.endswith(suffix.encode())
    assert not apply(path)
    assert path.read_bytes() == changed


@pytest.mark.parametrize(
    "content",
    [
        "**[FIN DU BLOC GÉNÉRÉ]**",
        "**[BLOC GÉNÉRÉ AUTOMATIQUEMENT — clé: TOOL_COUNT_TOTAL:server — ne pas éditer à la main]**\n",
        "**[BLOC GÉNÉRÉ AUTOMATIQUEMENT — clé: UNKNOWN:server — ne pas éditer à la main]**\n**[FIN DU BLOC GÉNÉRÉ]**",
        "**[BLOC GÉNÉRÉ AUTOMATIQUEMENT — clé: TOOL_COUNT_TOTAL:missing — ne pas éditer à la main]**\n**[FIN DU BLOC GÉNÉRÉ]**",
    ],
)
def test_invalid_marker_cannot_partially_replace_a_document(tmp_path, content):
    path = tmp_path / "report.md"
    path.write_text(content)
    before = path.read_bytes()
    with pytest.raises(ValueError):
        apply(path)
    assert path.read_bytes() == before


def test_unmarked_document_is_not_reformatted(tmp_path):
    path = tmp_path / "report.md"
    path.write_bytes(b"First\r\n\r\nLast")
    assert regenerate(path) == "First\r\n\r\nLast"
    assert not apply(path)
