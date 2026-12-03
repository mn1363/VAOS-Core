"""Dependency-boundary tests for the API composition root.

The API may import bootstrap, core contracts/configuration, and Runtime orchestration.
It must not import storage or application internals directly, and no inner layer may
import the API package.
"""

import ast
from pathlib import Path

import pytest

_SRC_ROOT = Path(__file__).resolve().parents[3] / "src"
_API_ROOT = _SRC_ROOT / "api"

_FORBIDDEN_PREFIXES = (
    "src.domain",
    "src.repository",
    "src.collectors",
    "src.parsers",
    "src.extractors",
    "src.analyzers",
    "src.graph",
    "src.foundation",
    "src.storage",
    "src.vector",
    "src.memory",
    "src.pipeline",
    "src.cli",
    "src.plugins",
)

#: API delivery adapters use application contracts. The API composition root may also
#: use bootstrap and Runtime to construct the application and its managed resources.
_ALLOWED_PREFIXES = ("src.application", "src.bootstrap", "src.core", "src.runtime")


def _source_files(root: Path) -> list[Path]:
    """Every `.py` file under `root`, sorted for deterministic test IDs."""
    return sorted(root.rglob("*.py"))


def _imported_module_names(path: Path) -> list[str]:
    """Every module a single file imports, via `import x` or an absolute `from x import y`."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            names.append(node.module)
    return names


def _relative_id(path: Path) -> str:
    """Render `path` relative to `_API_ROOT`, for readable parametrized test ids."""
    return str(path.relative_to(_API_ROOT))


@pytest.mark.parametrize("path", _source_files(_API_ROOT), ids=_relative_id)
def test_api_module_imports_no_forbidden_layer(path: Path) -> None:
    """No `src.api` module may import from a layer Phase 17 forbids."""
    for module_name in _imported_module_names(path):
        for forbidden in _FORBIDDEN_PREFIXES:
            is_forbidden = module_name == forbidden or module_name.startswith(f"{forbidden}.")
            assert not is_forbidden, f"{path} imports forbidden module '{module_name}'"


@pytest.mark.parametrize("path", _source_files(_API_ROOT), ids=_relative_id)
def test_api_module_imports_only_allowed_layers(path: Path) -> None:
    """Every `src.*` import in `src.api` must resolve to an explicitly allowed layer.

    The API is an outer composition root. It may use bootstrap, core contracts/configuration,
    and Runtime orchestration, but it may not import application or storage internals directly.
    """
    for module_name in _imported_module_names(path):
        if module_name == "src" or module_name.startswith("src."):
            is_allowed = any(
                module_name == allowed or module_name.startswith(f"{allowed}.")
                for allowed in _ALLOWED_PREFIXES
            )
            assert is_allowed, f"{path} imports '{module_name}', not an allowed dependency"


def test_no_other_layer_imports_api() -> None:
    """No module outside `src/api` may import `src.api` -- the dependency direction must remain
    one-way, exactly as every earlier phase's own instruction required for itself. Scans the
    whole `src/` tree rather than relying only on each already-frozen phase's own
    dependency-boundary test."""
    for path in _source_files(_SRC_ROOT):
        if _API_ROOT in path.parents or path.parent == _API_ROOT:
            continue
        for module_name in _imported_module_names(path):
            is_api = module_name == "src.api" or module_name.startswith("src.api.")
            assert not is_api, f"{path} imports 'src.api' -- no other layer may depend on api"


def test_decision_routes_depend_on_application_port_not_bootstrap() -> None:
    """HTTP route logic depends on the application port, not its composition implementation."""
    route_module = _API_ROOT / "architecture_decisions.py"
    imports = _imported_module_names(route_module)
    assert "src.application.architecture_decision_workflow" in imports
    assert not any(name == "src.bootstrap" or name.startswith("src.bootstrap.") for name in imports)
