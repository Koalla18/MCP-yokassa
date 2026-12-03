"""Automated AST architectural boundary tests enforcing 5-layer Clean Architecture rules."""

import ast
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1] / "app"


def _iter_python_files(subdir: Path) -> list[Path]:
    return sorted(p for p in subdir.rglob("*.py") if "__pycache__" not in p.parts)


def _resolve_imports(path: Path) -> set[str]:
    """Return canonical imported module names (resolving relative imports against backend.app.*)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    rel_parts = path.relative_to(APP_ROOT).with_suffix("").parts
    pkg_parts = ("backend", "app") + (rel_parts[:-1] if rel_parts[-1] != "__init__" else rel_parts[:-1])
    imported: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                if node.module:
                    imported.add(node.module)
                    for alias in node.names:
                        imported.add(f"{node.module}.{alias.name}")
            else:
                base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                prefix = ".".join(base)
                if node.module:
                    full = f"{prefix}.{node.module}"
                    imported.add(full)
                    for alias in node.names:
                        imported.add(f"{full}.{alias.name}")
                else:
                    for alias in node.names:
                        imported.add(f"{prefix}.{alias.name}")
    return imported


def _uses_os_env(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in {"environ", "getenv"}:
            if isinstance(node.value, ast.Name) and node.value.id == "os":
                return True
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            if any(a.name in {"environ", "getenv"} for a in node.names):
                return True
    return False


def _matches_forbidden(imported: set[str], forbidden_prefixes: tuple[str, ...]) -> list[str]:
    hits = []
    for mod in sorted(imported):
        for prefix in forbidden_prefixes:
            if mod == prefix or mod.startswith(prefix + "."):
                hits.append(mod)
    return hits


def test_domain_layer_is_strictly_pure():
    forbidden = (
        "backend.app.application",
        "backend.app.infrastructure",
        "backend.app.presentation",
        "backend.app.bootstrap",
        "backend.app.main",
        "fastapi",
        "starlette",
        "sqlite3",
        "sqlalchemy",
        "psycopg",
        "alembic",
        "httpx",
        "mcp",
        "jsonschema",
    )
    for path in _iter_python_files(APP_ROOT / "domain"):
        violations = _matches_forbidden(_resolve_imports(path), forbidden)
        assert not violations, f"Domain layer violation in {path.relative_to(APP_ROOT)}: {violations}"


def test_application_layer_is_independent_of_infrastructure_and_presentation():
    forbidden = (
        "backend.app.infrastructure",
        "backend.app.presentation",
        "backend.app.bootstrap",
        "backend.app.main",
        "fastapi",
        "starlette",
        "sqlite3",
        "sqlalchemy",
        "psycopg",
        "alembic",
        "httpx",
        "mcp",
        "jsonschema",
    )
    for path in _iter_python_files(APP_ROOT / "application"):
        violations = _matches_forbidden(_resolve_imports(path), forbidden)
        assert not violations, f"Application layer violation in {path.relative_to(APP_ROOT)}: {violations}"


def test_presentation_layer_never_touches_infrastructure_or_reconciliation():
    forbidden = (
        "backend.app.infrastructure",
        "backend.app.domain.reconciliation",
        "sqlite3",
        "sqlalchemy",
        "psycopg",
        "alembic",
        "httpx",
        "mcp",
        "jsonschema",
    )
    for path in _iter_python_files(APP_ROOT / "presentation"):
        violations = _matches_forbidden(_resolve_imports(path), forbidden)
        assert not violations, f"Presentation layer violation in {path.relative_to(APP_ROOT)}: {violations}"


def test_bootstrap_layer_never_depends_on_http_presentation():
    forbidden = (
        "backend.app.presentation",
        "fastapi",
        "starlette",
    )
    for path in _iter_python_files(APP_ROOT / "bootstrap"):
        violations = _matches_forbidden(_resolve_imports(path), forbidden)
        assert not violations, f"Bootstrap layer violation in {path.relative_to(APP_ROOT)}: {violations}"


def test_only_infrastructure_config_reads_environment_variables():
    config_file = APP_ROOT / "infrastructure" / "config.py"
    for path in _iter_python_files(APP_ROOT):
        if path == config_file:
            continue
        assert not _uses_os_env(path), f"Unexpected os.environ/os.getenv usage in {path.relative_to(APP_ROOT)}"


def test_legacy_flat_modules_are_completely_removed():
    obsolete = (
        "workflow.py",
        "desk.py",
        "live.py",
        "ledger.py",
        "storage.py",
        "inputs.py",
        "sample_data.py",
    )
    for name in obsolete:
        assert not (APP_ROOT / name).exists(), f"Legacy flat artifact still exists: backend/app/{name}"
    # A checkout over the previous layout can retain ignored __pycache__ entries.
    assert not _iter_python_files(APP_ROOT / "providers"), "Legacy providers still contains Python source"


def test_importing_main_has_no_eager_app_or_database_side_effects(monkeypatch):
    import backend.app.main as main_mod

    assert main_mod._DEFAULT_APP is None
    assert callable(main_mod.create_app)
