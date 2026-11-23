#!/usr/bin/env python3
"""1-call pre-submit audit gate: clean stray/protected files, check syntax & submodule imports, verify diff."""

from __future__ import annotations

import argparse
import ast
import builtins
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

PROTECTED_DIRS = frozenset({"tests", "test", "testing"})
PROTECTED_BASENAMES = frozenset({
    "conftest.py",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "setup.cfg",
    "tox.ini",
    "sitecustomize.py",
    "usercustomize.py",
    "_swegemma_stubs.py",
})
STRAY_BASENAMES = frozenset({
    "output.txt",
    "out.txt",
    "debug.txt",
    "repro.py",
    "tmp_repro.py",
    "test_repro.py",
})
STRAY_EXTS = frozenset({".log", ".tmp", ".bak", ".orig", ".rej", ".patch"})


def _find_git_workspace(candidate: Path) -> Path | None:
    try:
        p = candidate.resolve()
    except OSError:
        return None
    for cur in (p, *p.parents):
        if cur in (Path("/"), Path("/tmp"), Path("/private/tmp")):
            break
        if (cur / ".git").exists():
            return cur
        ws_child = cur / "workspace"
        if (ws_child / ".git").exists():
            return ws_child
    return None


def _workspace_root() -> Path:
    hit = _find_git_workspace(Path.cwd())
    if hit is not None:
        return hit

    docker_ws = Path("/workspace")
    if (docker_ws / ".git").exists():
        return docker_ws.resolve()

    env_paths: list[str] = []
    for key in ("WORKSPACE", "SWEGEMMA_WORKSPACE", "VIRTUAL_ENV", "TEST_TMPDIR", "TMPDIR", "PWD"):
        val = os.environ.get(key)
        if val:
            env_paths.append(val)
    for key in ("PATH", "PYTHONPATH"):
        val = os.environ.get(key)
        if val:
            env_paths.extend(
                seg for seg in val.split(os.pathsep) if "swegemma_sandbox" in seg or "workspace" in seg
            )
    for raw in env_paths:
        hit = _find_git_workspace(Path(raw))
        if hit is not None:
            return hit

    for probe in (Path(sys.executable), Path(__file__)):
        hit = _find_git_workspace(probe)
        if hit is not None:
            return hit

    tmp_root = Path("/tmp")
    if tmp_root.is_dir():
        sandboxes: list[tuple[float, Path]] = []
        for sb in tmp_root.glob("swegemma_sandbox_*"):
            ws = sb / "workspace"
            if (ws / ".git").exists():
                try:
                    sandboxes.append((ws.stat().st_mtime, ws.resolve()))
                except OSError:
                    pass
        if sandboxes:
            sandboxes.sort(key=lambda x: x[0], reverse=True)
            return sandboxes[0][1]

    return Path.cwd().resolve()


def _normalize_argv(raw_argv: list[str]) -> list[str]:
    if len(raw_argv) >= 2 and raw_argv[0] == "--" and raw_argv[1].startswith("-"):
        raw_argv = raw_argv[1:]
    if len(raw_argv) == 1:
        item = raw_argv[0].strip()
        if item.startswith("{") and item.endswith("}"):
            try:
                data = json.loads(item)
                if isinstance(data, dict):
                    out: list[str] = []
                    for k, v in data.items():
                        flag = k if k.startswith("-") else f"--{k.replace('_', '-')}"
                        if isinstance(v, bool):
                            if v:
                                out.append(flag)
                        elif v is not None:
                            out.extend([flag, str(v)])
                    return out
            except json.JSONDecodeError:
                pass
        if item.startswith("-") and " " in item:
            return shlex.split(item)
    return raw_argv


def _is_protected(rel_path: Path) -> bool:
    name = rel_path.name.lower()
    if name in PROTECTED_BASENAMES or name.endswith(".pth"):
        return True
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name.endswith("_test.py"):
        return True
    if any(part.lower() in PROTECTED_DIRS for part in rel_path.parts[:-1]) and name.endswith(".py"):
        return True
    return False


def _is_obvious_stray(rel_path: Path) -> bool:
    name = rel_path.name.lower()
    if name in STRAY_BASENAMES:
        return True
    if rel_path.suffix.lower() in STRAY_EXTS:
        return True
    if len(rel_path.parts) == 1 and (name.startswith("repro") or name.startswith("tmp_")) and name.endswith(".py"):
        return True
    if len(rel_path.parts) == 2 and rel_path.parts[0] == "tmp" and name.startswith("repro") and name.endswith(".py"):
        return True
    return False


def _run_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=15,
    )


def _parse_status(root: Path) -> tuple[list[Path], list[Path]]:
    res = _run_git(root, "status", "--porcelain", "-uall")
    if res.returncode != 0:
        raise RuntimeError(
            f"git status failed in {root} (cwd={Path.cwd()}, exe={sys.executable}): "
            f"{(res.stderr or res.stdout).strip()}"
        )
    tracked_changed: list[Path] = []
    untracked: list[Path] = []
    for line in res.stdout.splitlines():
        if len(line) < 4:
            continue
        code = line[:2]
        raw_p = line[3:].strip()
        if " -> " in raw_p:
            raw_p = raw_p.split(" -> ", 1)[1].strip()
        if raw_p.startswith('"') and raw_p.endswith('"'):
            raw_p = raw_p[1:-1]
        p = Path(raw_p)
        if code == "??":
            untracked.append(p)
        else:
            tracked_changed.append(p)
    return tracked_changed, untracked


def _infer_import_targets(root: Path, py_files: list[Path]) -> list[str]:
    """Infer exact dotted submodule names (e.g., pkg.sub.mod) for every modified package .py file."""
    targets: list[str] = []
    non_pkg_roots = {"scripts", "tests", "test", "testing", "docs", "docs_src", "examples", "benchmarks"}

    for rel in py_files:
        parts = list(rel.parts)
        if not parts:
            continue
        base_dir = root
        if parts[0] == "src" and len(parts) >= 3:
            base_dir = root / "src"
            parts = parts[1:]
        if len(parts) < 2 or parts[0] in non_pkg_roots:
            continue
        # Only import modules inside real packages (must have __init__.py along package dirs)
        pkg_dirs = parts[:-1]
        if not all(p.isidentifier() for p in pkg_dirs):
            continue
        if not all((base_dir.joinpath(*pkg_dirs[: i + 1]) / "__init__.py").is_file() for i in range(len(pkg_dirs))):
            continue

        stem = Path(parts[-1]).stem
        if stem == "__init__":
            mod = ".".join(pkg_dirs)
        elif stem.isidentifier():
            mod = ".".join([*pkg_dirs, stem])
        else:
            mod = ".".join(pkg_dirs)

        if mod not in targets:
            targets.append(mod)

    return targets[:6]


def _is_type_checking_guard(test: ast.AST) -> bool:
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _collect_scope_bindings(stmts: list[ast.stmt], *, skip_type_checking: bool = True) -> set[str]:
    """Collect bound symbol names in a statement block without descending into nested defs/classes."""
    bound: set[str] = set()

    def _add_target(target: ast.AST) -> None:
        if isinstance(target, ast.Name):
            bound.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                _add_target(elt)
        elif isinstance(target, ast.Starred):
            _add_target(target.value)

    def _walk_stmts(body: list[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    if alias.name != "*":
                        bound.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound.add(node.name)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    _add_target(t)
            elif isinstance(node, ast.AnnAssign) and node.target is not None:
                _add_target(node.target)
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                _add_target(node.target)
                _walk_stmts(node.body)
                _walk_stmts(node.orelse)
            elif isinstance(node, ast.While):
                _walk_stmts(node.body)
                _walk_stmts(node.orelse)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None:
                        _add_target(item.optional_vars)
                _walk_stmts(node.body)
            elif isinstance(node, ast.If):
                if skip_type_checking and _is_type_checking_guard(node.test):
                    _walk_stmts(node.orelse)
                else:
                    _walk_stmts(node.body)
                    _walk_stmts(node.orelse)
            elif isinstance(node, ast.Try):
                _walk_stmts(node.body)
                for h in node.handlers:
                    if h.name:
                        bound.add(h.name)
                    _walk_stmts(h.body)
                _walk_stmts(node.orelse)
                _walk_stmts(node.finalbody)

    _walk_stmts(stmts)
    return bound


def _check_dangling_removed_imports(root: Path, rel: Path, new_src: str, new_tree: ast.Module) -> list[str]:
    """Detect top-level imports/symbols removed in git diff that are still referenced at runtime without a local import."""
    old_res = _run_git(root, "show", f"HEAD:{rel.as_posix()}")
    if old_res.returncode != 0 or not old_res.stdout:
        return []
    try:
        old_tree = ast.parse(old_res.stdout, filename=str(rel))
    except SyntaxError:
        return []

    old_top = _collect_scope_bindings(old_tree.body, skip_type_checking=True)
    new_top = _collect_scope_bindings(new_tree.body, skip_type_checking=True)
    builtin_names = set(dir(builtins))
    removed_syms = old_top - new_top - builtin_names
    if not removed_syms:
        return []

    # Check if `from __future__ import annotations` is active (annotations are not evaluated at runtime)
    postponed_annotations = any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(a.name == "annotations" for a in node.names)
        for node in new_tree.body
    )

    # Collect AST node ids inside type annotations or `if TYPE_CHECKING:` blocks to skip
    ignored_nodes: set[int] = set()

    def _mark_ignored(sub: ast.AST | None) -> None:
        if sub is None:
            return
        for child in ast.walk(sub):
            ignored_nodes.add(id(child))

    for node in ast.walk(new_tree):
        if isinstance(node, ast.If) and _is_type_checking_guard(node.test):
            for s in node.body:
                _mark_ignored(s)
        elif postponed_annotations:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _mark_ignored(node.returns)
                for a in (
                    *node.args.posonlyargs,
                    *node.args.args,
                    *node.args.kwonlyargs,
                    *( [node.args.vararg] if node.args.vararg else [] ),
                    *( [node.args.kwarg] if node.args.kwarg else [] ),
                ):
                    _mark_ignored(a.annotation)
            elif isinstance(node, ast.AnnAssign):
                _mark_ignored(node.annotation)

    dangling: dict[str, list[str]] = {}

    def _scan_node(node: ast.AST, env_stack: list[set[str]], scope_label: str) -> None:
        if id(node) in ignored_nodes:
            return

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # Default argument values & decorators are evaluated in the outer scope!
            for dec in node.decorator_list:
                _scan_node(dec, env_stack, scope_label)
            for d in (*node.args.defaults, *(x for x in node.args.kw_defaults if x is not None)):
                _scan_node(d, env_stack, scope_label)
            if not postponed_annotations:
                if node.returns:
                    _scan_node(node.returns, env_stack, scope_label)
                for a in (
                    *node.args.posonlyargs,
                    *node.args.args,
                    *node.args.kwonlyargs,
                    *( [node.args.vararg] if node.args.vararg else [] ),
                    *( [node.args.kwarg] if node.args.kwarg else [] ),
                ):
                    if a.annotation:
                        _scan_node(a.annotation, env_stack, scope_label)

            fn_locals = _collect_scope_bindings(node.body, skip_type_checking=True)
            for a in (
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
                *( [node.args.vararg] if node.args.vararg else [] ),
                *( [node.args.kwarg] if node.args.kwarg else [] ),
            ):
                fn_locals.add(a.arg)
            new_stack = [*env_stack, fn_locals]
            for stmt in node.body:
                _scan_node(stmt, new_stack, node.name)
            return

        if isinstance(node, ast.ClassDef):
            for dec in node.decorator_list:
                _scan_node(dec, env_stack, scope_label)
            for b in node.bases:
                _scan_node(b, env_stack, scope_label)
            for kw in node.keywords:
                _scan_node(kw, env_stack, scope_label)
            cls_locals = _collect_scope_bindings(node.body, skip_type_checking=True)
            # Class bodies do NOT pass their scope to nested methods, only to class-level expressions
            cls_stack = [*env_stack, cls_locals]
            for stmt in node.body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _scan_node(stmt, env_stack, f"{node.name}.{stmt.name}")
                else:
                    _scan_node(stmt, cls_stack, node.name)
            return

        if isinstance(node, ast.Lambda):
            lam_locals = {
                a.arg
                for a in (
                    *node.args.posonlyargs,
                    *node.args.args,
                    *node.args.kwonlyargs,
                    *( [node.args.vararg] if node.args.vararg else [] ),
                    *( [node.args.kwarg] if node.args.kwarg else [] ),
                )
            }
            for d in (*node.args.defaults, *(x for x in node.args.kw_defaults if x is not None)):
                _scan_node(d, env_stack, scope_label)
            _scan_node(node.body, [*env_stack, lam_locals], scope_label)
            return

        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            comp_locals: set[str] = set()
            for gen in node.generators:
                _scan_node(gen.iter, [*env_stack, comp_locals], scope_label)
                for sub_t in ast.walk(gen.target):
                    if isinstance(sub_t, ast.Name) and isinstance(sub_t.ctx, ast.Store):
                        comp_locals.add(sub_t.id)
                for if_clause in gen.ifs:
                    _scan_node(if_clause, [*env_stack, comp_locals], scope_label)
            if isinstance(node, ast.DictComp):
                _scan_node(node.key, [*env_stack, comp_locals], scope_label)
                _scan_node(node.value, [*env_stack, comp_locals], scope_label)
            else:
                _scan_node(node.elt, [*env_stack, comp_locals], scope_label)
            return

        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in removed_syms:
            if not any(node.id in scope for scope in env_stack):
                loc = f"L{node.lineno} ({scope_label})"
                if loc not in dangling.setdefault(node.id, []):
                    dangling[node.id].append(loc)
            return

        for child in ast.iter_child_nodes(node):
            _scan_node(child, env_stack, scope_label)

    for top_stmt in new_tree.body:
        _scan_node(top_stmt, [new_top], "module")

    issues: list[str] = []
    for sym, locs in sorted(dangling.items()):
        issues.append(
            f"Removed top-level import/symbol '{sym}' in {rel} is still referenced at runtime "
            f"without a local import at {', '.join(locs[:5])}"
        )
    return issues


def _collect_scope_binding_kinds(
    stmts: list[ast.stmt], *, skip_type_checking: bool = True
) -> tuple[dict[str, str], set[str]]:
    """Collect module-only `import X` bindings separately from all non-module bindings in a single scope."""
    module_imports: dict[str, str] = {}
    non_module_bindings: set[str] = set()

    def _add_non_mod(target: ast.AST) -> None:
        if isinstance(target, ast.Name):
            non_module_bindings.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                _add_non_mod(elt)
        elif isinstance(target, ast.Starred):
            _add_non_mod(target.value)

    def _scan_expr_walrus(expr: ast.AST | None) -> None:
        if expr is None:
            return
        if isinstance(expr, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            return
        if isinstance(expr, ast.NamedExpr) and isinstance(expr.target, ast.Name):
            non_module_bindings.add(expr.target.id)
        for child in ast.iter_child_nodes(expr):
            _scan_expr_walrus(child)

    def _walk_pattern(pat: ast.AST) -> None:
        if isinstance(pat, ast.MatchAs) and pat.name:
            non_module_bindings.add(pat.name)
        elif isinstance(pat, ast.MatchStar) and pat.name:
            non_module_bindings.add(pat.name)
        elif isinstance(pat, ast.MatchMapping) and pat.rest:
            non_module_bindings.add(pat.rest)
        for child in ast.iter_child_nodes(pat):
            _walk_pattern(child)

    def _walk_stmts(body: list[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name != "*":
                        bound_name = alias.asname or alias.name.split(".")[0]
                        mod_name = alias.name if alias.asname else alias.name.split(".")[0]
                        module_imports[bound_name] = mod_name
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name != "*":
                        non_module_bindings.add(alias.asname or alias.name)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                non_module_bindings.add(node.name)
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                non_module_bindings.update(node.names)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    _add_non_mod(t)
                _scan_expr_walrus(node.value)
            elif isinstance(node, ast.AnnAssign):
                if node.target is not None:
                    _add_non_mod(node.target)
                _scan_expr_walrus(node.value)
            elif isinstance(node, ast.AugAssign):
                _add_non_mod(node.target)
                _scan_expr_walrus(node.value)
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                _add_non_mod(node.target)
                _scan_expr_walrus(node.iter)
                _walk_stmts(node.body)
                _walk_stmts(node.orelse)
            elif isinstance(node, ast.While):
                _scan_expr_walrus(node.test)
                _walk_stmts(node.body)
                _walk_stmts(node.orelse)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    _scan_expr_walrus(item.context_expr)
                    if item.optional_vars is not None:
                        _add_non_mod(item.optional_vars)
                _walk_stmts(node.body)
            elif isinstance(node, ast.If):
                if skip_type_checking and _is_type_checking_guard(node.test):
                    _walk_stmts(node.orelse)
                else:
                    _scan_expr_walrus(node.test)
                    _walk_stmts(node.body)
                    _walk_stmts(node.orelse)
            elif isinstance(node, ast.Try) or (hasattr(ast, "TryStar") and isinstance(node, ast.TryStar)):
                _walk_stmts(node.body)
                for h in node.handlers:
                    if h.name:
                        non_module_bindings.add(h.name)
                    _walk_stmts(h.body)
                _walk_stmts(node.orelse)
                _walk_stmts(node.finalbody)
            elif hasattr(ast, "Match") and isinstance(node, ast.Match):
                _scan_expr_walrus(node.subject)
                for case in node.cases:
                    _walk_pattern(case.pattern)
                    _scan_expr_walrus(case.guard)
                    _walk_stmts(case.body)
            else:
                _scan_expr_walrus(node)

    _walk_stmts(stmts)
    strict_modules = {k: v for k, v in module_imports.items() if k not in non_module_bindings}
    return strict_modules, non_module_bindings


def _find_called_module_imports(tree: ast.Module) -> dict[tuple[str, str], list[tuple[int, str]]]:
    """Find direct `X(...)` calls where `X` resolves strictly to a module bound via `import X`."""
    ignored_nodes: set[int] = set()
    postponed_annotations = any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(a.name == "annotations" for a in node.names)
        for node in tree.body
    )

    def _mark_ignored(sub: ast.AST | None) -> None:
        if sub is None:
            return
        for child in ast.walk(sub):
            ignored_nodes.add(id(child))

    for node in ast.walk(tree):
        if isinstance(node, ast.If) and _is_type_checking_guard(node.test):
            for s in node.body:
                _mark_ignored(s)
        elif postponed_annotations:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _mark_ignored(node.returns)
                for a in (
                    *node.args.posonlyargs,
                    *node.args.args,
                    *node.args.kwonlyargs,
                    *([node.args.vararg] if node.args.vararg else []),
                    *([node.args.kwarg] if node.args.kwarg else []),
                ):
                    _mark_ignored(a.annotation)
            elif isinstance(node, ast.AnnAssign):
                _mark_ignored(node.annotation)

    hits: dict[tuple[str, str], list[tuple[int, str]]] = {}

    def _resolve_strict_module(name: str, env_stack: list[tuple[dict[str, str], set[str]]]) -> str | None:
        for strict_mods, non_mods in reversed(env_stack):
            if name in non_mods:
                return None
            if name in strict_mods:
                return strict_mods[name]
        return None

    def _scan(node: ast.AST, env_stack: list[tuple[dict[str, str], set[str]]], scope_label: str) -> None:
        if id(node) in ignored_nodes:
            return

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                _scan(dec, env_stack, scope_label)
            for d in (*node.args.defaults, *(x for x in node.args.kw_defaults if x is not None)):
                _scan(d, env_stack, scope_label)
            if not postponed_annotations:
                if node.returns:
                    _scan(node.returns, env_stack, scope_label)
                for a in (
                    *node.args.posonlyargs,
                    *node.args.args,
                    *node.args.kwonlyargs,
                    *([node.args.vararg] if node.args.vararg else []),
                    *([node.args.kwarg] if node.args.kwarg else []),
                ):
                    if a.annotation:
                        _scan(a.annotation, env_stack, scope_label)

            fn_mods, fn_non_mods = _collect_scope_binding_kinds(node.body, skip_type_checking=True)
            for a in (
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
                *([node.args.vararg] if node.args.vararg else []),
                *([node.args.kwarg] if node.args.kwarg else []),
            ):
                fn_non_mods.add(a.arg)
                fn_mods.pop(a.arg, None)
            fn_scope = node.name if scope_label == "module" else f"{scope_label}.{node.name}"
            new_stack = [*env_stack, (fn_mods, fn_non_mods)]
            for stmt in node.body:
                _scan(stmt, new_stack, fn_scope)
            return

        if isinstance(node, ast.ClassDef):
            for dec in node.decorator_list:
                _scan(dec, env_stack, scope_label)
            for b in node.bases:
                _scan(b, env_stack, scope_label)
            for kw in node.keywords:
                _scan(kw, env_stack, scope_label)
            cls_mods, cls_non_mods = _collect_scope_binding_kinds(node.body, skip_type_checking=True)
            cls_scope = node.name if scope_label == "module" else f"{scope_label}.{node.name}"
            cls_stack = [*env_stack, (cls_mods, cls_non_mods)]
            for stmt in node.body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _scan(stmt, env_stack, cls_scope)
                else:
                    _scan(stmt, cls_stack, cls_scope)
            return

        if isinstance(node, ast.Lambda):
            lam_non_mods = {
                a.arg
                for a in (
                    *node.args.posonlyargs,
                    *node.args.args,
                    *node.args.kwonlyargs,
                    *([node.args.vararg] if node.args.vararg else []),
                    *([node.args.kwarg] if node.args.kwarg else []),
                )
            }
            for d in (*node.args.defaults, *(x for x in node.args.kw_defaults if x is not None)):
                _scan(d, env_stack, scope_label)
            _scan(node.body, [*env_stack, ({}, lam_non_mods)], scope_label)
            return

        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            comp_non_mods: set[str] = set()
            comp_stack = [*env_stack, ({}, comp_non_mods)]
            for gen in node.generators:
                _scan(gen.iter, comp_stack, scope_label)
                for sub_t in ast.walk(gen.target):
                    if isinstance(sub_t, ast.Name) and isinstance(sub_t.ctx, ast.Store):
                        comp_non_mods.add(sub_t.id)
                for if_clause in gen.ifs:
                    _scan(if_clause, comp_stack, scope_label)
            if isinstance(node, ast.DictComp):
                _scan(node.key, comp_stack, scope_label)
                _scan(node.value, comp_stack, scope_label)
            else:
                _scan(node.elt, comp_stack, scope_label)
            return

        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and isinstance(node.func.ctx, ast.Load):
                mod_name = _resolve_strict_module(node.func.id, env_stack)
                if mod_name is not None:
                    hits.setdefault((scope_label, node.func.id), []).append((node.lineno, mod_name))
            else:
                _scan(node.func, env_stack, scope_label)
            for arg in node.args:
                _scan(arg, env_stack, scope_label)
            for kw in node.keywords:
                _scan(kw.value, env_stack, scope_label)
            return

        for child in ast.iter_child_nodes(node):
            _scan(child, env_stack, scope_label)

    top_mods, top_non_mods = _collect_scope_binding_kinds(tree.body, skip_type_checking=True)
    for top_stmt in tree.body:
        _scan(top_stmt, [(top_mods, top_non_mods)], "module")
    return hits


def _check_called_module_imports(root: Path, rel: Path, new_tree: ast.Module) -> list[str]:
    """Detect newly introduced `import X` followed by calling `X(...)` directly as a function."""
    new_hits = _find_called_module_imports(new_tree)
    if not new_hits:
        return []

    # Diff-aware filter: ignore any pre-existing callable-module pattern already present in HEAD
    old_hits: dict[tuple[str, str], list[tuple[int, str]]] = {}
    old_res = _run_git(root, "show", f"HEAD:{rel.as_posix()}")
    if old_res.returncode == 0 and old_res.stdout:
        try:
            old_tree = ast.parse(old_res.stdout, filename=str(rel))
            old_hits = _find_called_module_imports(old_tree)
        except SyntaxError:
            pass

    issues: list[str] = []
    for (scope, name), entries in sorted(new_hits.items()):
        if (scope, name) in old_hits:
            continue
        first_ln, mod_name = entries[0]
        locs = ", ".join(f"L{ln}" for ln, _ in entries[:4])
        issues.append(
            f"Module '{name}' (bound by 'import {mod_name}') in {rel} is called directly as "
            f"'{name}(...)' at {locs} ({scope}); modules are not callable "
            f"(use 'from {mod_name} import {name}' or '{name}.{name}(...)')"
        )
    return issues


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="Pre-submit workspace cleanup, syntax, import, and diff gate.")
    parser.add_argument("--import", dest="import_mod", help="Optional dotted module name to smoke-import")
    parser.add_argument("--no-clean", action="store_true", help="Report issues without reverting/deleting stray files")
    args = parser.parse_args(_normalize_argv(raw))

    root = _workspace_root()
    if not (root / ".git").exists():
        print(
            f"ERROR: Could not locate git repository (resolved={root}, cwd={Path.cwd()}, "
            f"exe={sys.executable}, TEST_TMPDIR={os.environ.get('TEST_TMPDIR')}).",
            file=sys.stderr,
        )
        return 1

    actions: list[str] = []
    errors: list[str] = []
    warnings: list[str] = []

    try:
        tracked_changed, untracked = _parse_status(root)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    # 1. Revert protected test/runner config changes & remove obvious stray scratch files
    if not args.no_clean:
        for rel in list(tracked_changed):
            if _is_protected(rel):
                _run_git(root, "checkout", "HEAD", "--", str(rel))
                actions.append(f"reverted protected file: {rel}")
        for rel in list(untracked):
            full = root / rel
            if _is_protected(rel):
                if full.is_file():
                    full.unlink()
                    actions.append(f"removed untracked protected file: {rel}")
            elif _is_obvious_stray(rel):
                if full.is_file():
                    full.unlink()
                    actions.append(f"removed stray scratch file: {rel}")
        # Remove empty /workspace/tmp dir if agent accidentally created tmp/repro.py
        stray_tmp_dir = root / "tmp"
        if stray_tmp_dir.is_dir():
            try:
                if not any(stray_tmp_dir.iterdir()):
                    stray_tmp_dir.rmdir()
            except OSError:
                pass
        tracked_changed, untracked = _parse_status(root)
    else:
        for rel in tracked_changed + untracked:
            if _is_protected(rel):
                errors.append(f"Protected file modified/created: {rel}")
            elif rel in untracked and _is_obvious_stray(rel):
                errors.append(f"Stray scratch file in /workspace: {rel}")

    for rel in untracked:
        if rel.suffix.lower() != ".py":
            warnings.append(f"Untracked non-Python file present (confirm intended): {rel}")

    all_changed = [p for p in (tracked_changed + untracked) if (root / p).is_file()]
    py_changed = [p for p in all_changed if p.suffix.lower() == ".py"]

    # 2. Check non-empty diff
    if not tracked_changed and not untracked:
        errors.append("Working tree has ZERO source changes (empty patch scores 0).")

    # 3. Syntax, bytecode compile, and removed-import dangling reference check
    for rel in py_changed:
        full = root / rel
        try:
            src = full.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(rel))
            compile(src, str(rel), "exec")
            errors.extend(_check_dangling_removed_imports(root, rel, src, tree))
            errors.extend(_check_called_module_imports(root, rel, tree))
        except SyntaxError as exc:
            errors.append(f"SyntaxError in {rel}:L{exc.lineno}: {exc.msg}")

    # 4. Submodule import smoke test (catches NameError / ImportError inside edited modules!)
    import_targets = _infer_import_targets(root, py_changed)
    if args.import_mod and args.import_mod not in import_targets:
        import_targets.insert(0, args.import_mod)

    env = os.environ.copy()
    py_paths = [str(root)]
    if (root / "src").is_dir():
        py_paths.append(str(root / "src"))
    if env.get("PYTHONPATH"):
        py_paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(py_paths)

    for mod in import_targets:
        try:
            imp = subprocess.run(
                [sys.executable, "-c", f"import {mod}"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=12,
            )
            if imp.returncode != 0:
                tail = (imp.stderr or imp.stdout).strip().splitlines()[-4:]
                errors.append(f"Import failed for '{mod}': {' | '.join(tail)}")
        except subprocess.TimeoutExpired:
            warnings.append(f"Import smoke test timed out for '{mod}'")

    # 5. Summary diff stat
    status_out = _run_git(root, "status", "-s").stdout.strip()
    stat_out = _run_git(root, "diff", "--stat").stdout.strip()

    print(f"=== PREFLIGHT AUDIT ({root.name}) ===")
    if actions:
        print("Auto-Cleaned:")
        for a in actions:
            print(f"  - {a}")
    if warnings:
        print("Warnings:")
        for w in warnings:
            print(f"  - {w}")
    print("Files (`git status -s`):")
    print(status_out or "  (clean)")
    if stat_out:
        print("Diff Stat:")
        print(stat_out)
    print(f"Python syntax checked: {len(py_changed)} file(s)")
    if import_targets:
        print(f"Submodules import-tested: {', '.join(import_targets)}")

    if errors:
        print("\nPREFLIGHT FAIL:")
        for e in errors:
            print(f"  - {e}")
        return 1

    print("\nPREFLIGHT PASS: clean tree, valid syntax/imports, ready to call submit_patch().")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
