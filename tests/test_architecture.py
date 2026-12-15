"""AST 静态架构边界守护：防止双端包耦合与运行时导入评估生成器。"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    return mods


def _scan_dir(rel: str, forbidden_prefixes: tuple[str, ...]) -> list[str]:
    violations: list[str] = []
    for py_file in (ROOT / rel).rglob("*.py"):
        for mod in _imported_modules(py_file):
            if any(mod == prefix or mod.startswith(prefix + ".") for prefix in forbidden_prefixes):
                violations.append(f"{py_file.relative_to(ROOT)} -> {mod}")
    return violations


def test_personal_never_imports_enterprise():
    assert _scan_dir("backend/personal", ("backend.enterprise",)) == []


def test_enterprise_risk_and_agents_never_import_data_gen():
    assert _scan_dir("backend/enterprise/risk", ("data_gen",)) == []
    assert _scan_dir("backend/enterprise/agents", ("data_gen",)) == []


def test_shared_never_imports_personal_or_enterprise():
    assert _scan_dir("backend/shared", ("backend.enterprise", "backend.personal")) == []


def test_data_gen_never_imports_backend():
    assert _scan_dir("data_gen", ("backend",)) == []
