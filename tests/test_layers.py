"""Which module may import which, so the scripts keep one direction.

``schema/`` is the contract Overture vendors, so it imports nothing of ours.
Each script names the scripts it builds on; a new edge is a design decision
made in review, not a side effect of a change.
"""

lazy import ast
lazy import sys
lazy from graphlib import TopologicalSorter
lazy from pathlib import Path

lazy import pytest

ROOT = Path(__file__).resolve().parents[1]
#: What the contract may import beyond the standard library: only what
#: Overture, which vendors it, depends on too.
CONTRACT_PACKAGES = frozenset({"jsonschema"})
#: The packages of this repository.
OURS = frozenset({"schema", "scripts"})

#: The modules each module may import, lowest first.
ALLOWED: dict[str, frozenset[str]] = {
    name: frozenset(allowed)
    for name, allowed in {
        "schema.contract": (),
        "scripts.github": ("schema.contract",),
        "scripts.catalog_stats": ("schema.contract",),
        "scripts.publication": ("scripts.github",),
        "scripts.guard": ("scripts.github",),
        "scripts.sync_labels": ("scripts.github",),
        "scripts.catalog": (
            "schema.contract",
            "scripts.catalog_stats",
            "scripts.github",
        ),
        "scripts.catalog_health": (
            "schema.contract",
            "scripts.catalog",
            "scripts.github",
        ),
        "scripts.import_bulk_export": ("schema.contract", "scripts.catalog"),
        "scripts.import_themerrdb": (
            "schema.contract",
            "scripts.catalog",
            "scripts.publication",
        ),
        "scripts.contribution": ("schema.contract", "scripts.catalog"),
        "scripts.preset_contribution": (
            "schema.contract",
            "scripts.catalog",
            "scripts.contribution",
        ),
        # The workflows' entry point, which runs the others.
        "scripts.automation": (
            "schema.contract",
            "scripts.catalog",
            "scripts.contribution",
            "scripts.github",
            "scripts.import_bulk_export",
            "scripts.preset_contribution",
            "scripts.publication",
        ),
    }.items()
}


def _imports(path: Path) -> set[str]:
    """Every module a file imports, with ``from scripts import x`` as ``scripts.x``."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module in {"schema", "scripts", "tests"}:
                found |= {f"{node.module}.{alias.name}" for alias in node.names}
            else:
                found.add(node.module)
    return found


MODULES = {
    ".".join(path.relative_to(ROOT).with_suffix("").parts): _imports(path)
    for package in sorted(OURS)
    for path in sorted((ROOT / package).glob("*.py"))
    if path.name != "__init__.py"
}


def _ours(imports: set[str]) -> set[str]:
    return {module for module in imports if module.split(".")[0] in OURS}


def test_every_module_has_declared_imports() -> None:
    assert set(MODULES) == set(ALLOWED)


@pytest.mark.parametrize("module", sorted(ALLOWED))
def test_each_module_imports_only_what_it_may(module: str) -> None:
    assert _ours(MODULES[module]) == ALLOWED[module]


def test_modules_import_each_other_in_one_direction() -> None:
    TopologicalSorter(ALLOWED).prepare()


def test_the_contract_imports_only_what_overture_has() -> None:
    outside = {
        module.split(".")[0]
        for module in MODULES["schema.contract"]
        if module.split(".")[0] not in sys.stdlib_module_names
    }
    assert outside <= CONTRACT_PACKAGES


@pytest.mark.parametrize(
    "path", sorted((ROOT / "tests").glob("test_*.py")), ids=lambda path: path.name
)
def test_no_test_module_imports_another(path: Path) -> None:
    # Shared builders live in tests/builders.py and tests/changes.py, so a
    # test module's setup never depends on another's.
    assert not {module for module in _imports(path) if module.startswith("tests.test_")}
