"""Architectural dependency guardrails enforcing strict one-way layering.

Allowed dependency direction:
    server       -> texbang, nexttex
    texbang_cli  -> texbang, nexttex
    texbang      -> nexttex
    nexttex      -> (none of texbang, server, texbang_cli)

Every import, including function-local lazy imports, is inspected via Python AST
so circular dependencies cannot hide behind deferred imports.
"""

from __future__ import annotations

import ast
from graphlib import TopologicalSorter
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
MANAGED_ROOTS = ("nexttex", "texbang", "server", "texbang_cli")


def _module_name(path: Path) -> str:
    rel = path.relative_to(ROOT).with_suffix("").as_posix()
    if rel.endswith("/__init__"):
        rel = rel[: -len("/__init__")]
    return rel.replace("/", ".")


def _collect_imports(*, runtime_only: bool = False) -> tuple[dict[str, Path], dict[str, list[tuple[str, int]]]]:
    files: list[Path] = []
    for pkg in ("nexttex", "texbang", "server"):
        files.extend(sorted((ROOT / pkg).rglob("*.py")))
    cli = ROOT / "texbang_cli.py"
    if cli.is_file():
        files.append(cli)

    all_mods = {_module_name(p): p for p in files}
    edges: dict[str, list[tuple[str, int]]] = defaultdict(list)

    for mod, path in all_mods.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        pkg_parts = mod.split(".")[:-1] if path.name != "__init__.py" else mod.split(".")

        if runtime_only:
            for branch in ast.walk(tree):
                if isinstance(branch, ast.If) and isinstance(branch.test, ast.Name) and branch.test.id == "TYPE_CHECKING":
                    branch.body.clear()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in MANAGED_ROOTS:
                        edges[mod].append((alias.name, node.lineno))
            elif isinstance(node, ast.ImportFrom):
                base_mod = node.module or ""
                if node.level > 0:
                    prefix = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                    full = ".".join(prefix + ([base_mod] if base_mod else []))
                else:
                    full = base_mod
                top = full.split(".")[0] if full else ""
                if top not in MANAGED_ROOTS:
                    continue
                matched_sub = False
                for alias in node.names:
                    cand = f"{full}.{alias.name}" if full else alias.name
                    if cand in all_mods:
                        edges[mod].append((cand, node.lineno))
                        matched_sub = True
                if not matched_sub or full in all_mods:
                    edges[mod].append((full, node.lineno))
    return all_mods, edges


def test_strict_one_way_package_layering() -> None:
    """Enforce `server -> texbang -> nexttex` and `texbang_cli -> texbang -> nexttex`."""
    _all_mods, edges = _collect_imports()
    assert len(_all_mods) > 50, "expected full repository source tree"
    violations: list[str] = []

    forbidden: dict[str, set[str]] = {
        "nexttex": {"texbang", "server", "texbang_cli"},
        "texbang": {"server", "texbang_cli"},
        "texbang_cli": {"server"},
    }

    for src, targets in sorted(edges.items()):
        src_pkg = src.split(".")[0]
        banned = forbidden.get(src_pkg)
        if not banned:
            continue
        for dst, lineno in targets:
            dst_pkg = dst.split(".")[0]
            if dst_pkg in banned:
                violations.append(f"{src}:{lineno} imports forbidden layer {dst}")

    assert not violations, "Layering violations detected:\n" + "\n".join(violations)


def test_runtime_imports_have_no_cycles_even_within_each_package() -> None:
    """Include deferred imports while allowing types to refer to their owners."""
    modules, edges = _collect_imports(runtime_only=True)
    graph = TopologicalSorter()
    for src, targets in edges.items():
        graph.add(src, *(dst for dst, _ in targets if dst in modules and dst != src))
    # CycleError names a concrete dependency path if an edge closes a loop.
    graph.prepare()


def test_server_main_is_pure_assembly() -> None:
    """Keep server/main.py as thin FastAPI assembly (<250 lines) rather than a monolith."""
    line_count = len((ROOT / "server" / "main.py").read_text(encoding="utf-8").splitlines())
    assert line_count < 250, f"server/main.py grew to {line_count} lines (limit: 250)"


def test_routers_are_independent_of_main_and_each_other() -> None:
    """Domain routers depend on server.runtime/context/deps, never server.main or sibling routers."""
    _all_mods, edges = _collect_imports()
    violations: list[str] = []
    for src, targets in sorted(edges.items()):
        if not src.startswith("server.routers."):
            continue
        for dst, lineno in targets:
            if dst == "server.main" or dst.startswith("server.main."):
                violations.append(f"{src}:{lineno} imports {dst}")
            elif dst.startswith("server.routers.") and dst != src:
                violations.append(f"{src}:{lineno} imports sibling router {dst}")
    assert not violations, "Router boundary violations:\n" + "\n".join(violations)
