"""Read-only test 3 (plan 5.5): network libraries may only be imported where the guarantees live."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# module prefix -> files allowed to import it (relative to the repo root)
ALLOWED = {
    "httpx": {"auditor/safe_client.py"},
    "requests": set(),
    "urllib3": set(),
    "aiohttp": set(),
    "http.client": set(),
    "urllib.request": set(),
    "socket": set(),
    "playwright": {"auditor/browser.py"},
    "groq": {"auditor/ai/llm.py"},
}


def _imports(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
    return names


def _source_files() -> list[Path]:
    files = list((ROOT / "auditor").rglob("*.py"))
    files += [p for p in (ROOT / "audit.py", ROOT / "app.py") if p.exists()]
    return files


def test_network_imports_only_in_allowed_modules():
    problems = []
    for path in _source_files():
        rel = path.relative_to(ROOT).as_posix()
        for name in _imports(ast.parse(path.read_text(encoding="utf-8"))):
            for prefix, allowed in ALLOWED.items():
                if (name == prefix or name.startswith(prefix + ".")) and rel not in allowed:
                    problems.append(f"{rel} imports {name}")
    assert not problems, "\n".join(sorted(set(problems)))


def test_scan_actually_sees_the_client():
    # Guards against the test passing because it scanned nothing.
    names = _imports(ast.parse((ROOT / "auditor/safe_client.py").read_text(encoding="utf-8")))
    assert "httpx" in names
