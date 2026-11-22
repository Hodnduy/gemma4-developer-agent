#!/usr/bin/env python3
"""AST-based code outline, numbered line viewer, scoped symbol search, and test finder."""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shlex
import sys
from pathlib import Path

MAX_OUTPUT_CHARS = 4400
MAX_VIEW_LINES = 150
SKIP_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "build",
    "dist",
    "docs",
    "docs_src",
    "examples",
    "benchmarks",
})
TEST_DIRS = frozenset({"tests", "test", "testing"})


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


def _resolve_rel(root: Path, raw: str) -> Path:
    cleaned = raw.strip()
    if cleaned.startswith("/workspace/"):
        cleaned = cleaned[len("/workspace/"):]
    elif cleaned == "/workspace":
        cleaned = "."
    cleaned = cleaned.lstrip("/")
    p = Path(cleaned)
    if ".." in p.parts:
        raise ValueError(f"Path traversal forbidden: {raw!r}")
    target = (root / p).resolve()
    target.relative_to(root)
    return target


def _normalize_argv(raw_argv: list[str]) -> list[str]:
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


def _fmt_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    try:
        args_str = ast.unparse(node.args)
    except Exception:
        args_str = "..."
    if len(args_str) > 90:
        args_str = args_str[:87] + "..."
    ret = ""
    if node.returns is not None:
        try:
            r = ast.unparse(node.returns)
            if len(r) <= 40:
                ret = f" -> {r}"
        except Exception:
            pass
    return f"{prefix}{node.name}({args_str}){ret}"


def _collect_ast_symbols(source: str, filepath: str) -> list[dict]:
    tree = ast.parse(source, filename=filepath)
    items: list[dict] = []

    def _visit_body(body: list[ast.stmt], parent: str = "", indent: int = 0) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                qual = f"{parent}.{node.name}" if parent else node.name
                bases = ""
                if node.bases:
                    try:
                        b = ", ".join(ast.unparse(x) for x in node.bases)
                        bases = f"({b})"
                    except Exception:
                        pass
                items.append({
                    "kind": "class",
                    "name": node.name,
                    "qual": qual,
                    "sig": f"class {node.name}{bases}",
                    "start": node.lineno,
                    "end": getattr(node, "end_lineno", node.lineno),
                    "indent": indent,
                })
                _visit_body(node.body, qual, indent + 1)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{parent}.{node.name}" if parent else node.name
                items.append({
                    "kind": "method" if parent else "func",
                    "name": node.name,
                    "qual": qual,
                    "sig": _fmt_signature(node),
                    "start": node.lineno,
                    "end": getattr(node, "end_lineno", node.lineno),
                    "indent": indent,
                })

    _visit_body(tree.body)
    return items


def _numbered_slice(lines: list[str], start: int, end: int) -> str:
    total = len(lines)
    s = max(1, start)
    e = min(total, end)
    if e - s + 1 > MAX_VIEW_LINES:
        e = s + MAX_VIEW_LINES - 1
        truncated = True
    else:
        truncated = False
    out = [f"{ln:4d}: {lines[ln - 1]}" for ln in range(s, e + 1)]
    if truncated:
        out.append(f"... [capped at {MAX_VIEW_LINES} lines; requested {start}-{end} of {total}]")
    return "\n".join(out)


def _iter_py_files(root: Path, pkg: str | None, *, tests_only: bool = False, include_tests: bool = False) -> list[Path]:
    base = _resolve_rel(root, pkg) if pkg else root
    if base.is_file():
        return [base]
    results: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(base):
        rel_dir = Path(dirpath).resolve().relative_to(root)
        parts = set(rel_dir.parts)
        kept = []
        for d in sorted(dirnames):
            if d in SKIP_DIRS or d.startswith(".") or d.endswith(".egg-info"):
                continue
            if not tests_only and not include_tests and d in TEST_DIRS:
                continue
            kept.append(d)
        dirnames[:] = kept

        in_test_dir = bool(parts & TEST_DIRS)
        for fn in sorted(filenames):
            if not fn.endswith(".py"):
                continue
            is_test_file = in_test_dir or fn.startswith("test_") or fn.endswith("_test.py")
            if tests_only and not is_test_file:
                continue
            if not tests_only and not include_tests and is_test_file:
                continue
            results.append(Path(dirpath) / fn)
    return results


def _find_related_tests(root: Path, keywords: list[str], limit: int = 8) -> list[str]:
    clean_kws = [k.lower() for k in keywords if len(k) >= 3]
    if not clean_kws:
        return []
    scored: list[tuple[int, Path, list[str]]] = []
    for tpath in _iter_py_files(root, None, tests_only=True):
        rel = str(tpath.relative_to(root))
        rel_l = rel.lower()
        score = sum(4 for k in clean_kws if k in rel_l)
        matched_tests: list[str] = []
        try:
            text = tpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        text_l = text.lower()
        content_hits = sum(2 for k in clean_kws if k in text_l)
        if score == 0 and content_hits == 0:
            continue
        score += content_hits
        for m in re.finditer(r"^\s*(?:async\s+)?def\s+(test_[A-Za-z0-9_]+)\s*\(", text, re.MULTILINE):
            tname = m.group(1)
            ln = text.count("\n", 0, m.start()) + 1
            if any(k in tname.lower() for k in clean_kws) or len(matched_tests) < 4:
                matched_tests.append(f"{tname}:L{ln}")
            if len(matched_tests) >= 6:
                break
        scored.append((score, tpath, matched_tests))
    scored.sort(key=lambda x: (-x[0], str(x[1])))
    lines: list[str] = []
    for _, tpath, mtests in scored[:limit]:
        rel = str(tpath.relative_to(root))
        suffix = f"  [{', '.join(mtests[:5])}]" if mtests else ""
        lines.append(f"  - {rel}{suffix}")
    return lines


def _handle_file(root: Path, filepath: str, symbol: str | None, lines_spec: str | None) -> list[str]:
    target = _resolve_rel(root, filepath)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {filepath}")
    rel = str(target.relative_to(root))
    text = target.read_text(encoding="utf-8", errors="replace")
    raw_lines = text.splitlines()
    out: list[str] = [f"=== FILE: {rel} ({len(raw_lines)} lines) ==="]

    if lines_spec:
        m = re.fullmatch(r"\s*(\d+)\s*[:\-]\s*(\d+)\s*", lines_spec)
        if not m:
            raise ValueError(f"Invalid --lines format {lines_spec!r}; use START:END (e.g. 100:220)")
        s, e = int(m.group(1)), int(m.group(2))
        out.append(_numbered_slice(raw_lines, s, e))
        return out

    symbols: list[dict] = []
    try:
        symbols = _collect_ast_symbols(text, rel)
    except SyntaxError as exc:
        out.append(f"[SyntaxError while parsing AST at line {exc.lineno}: {exc.msg}]")

    if symbol:
        sym_l = symbol.lower()
        exact = [it for it in symbols if it["qual"].lower() == sym_l or it["name"].lower() == sym_l]
        matched = exact or [it for it in symbols if sym_l in it["qual"].lower()]
        if matched:
            out.append(f"Matched {len(matched)} AST symbol(s) for {symbol!r}:")
            for it in matched[:3]:
                out.append(f"\n-- {it['qual']} (L{it['start']}-L{it['end']}) --")
                out.append(_numbered_slice(raw_lines, it["start"], it["end"]))
        else:
            hits = [i + 1 for i, ln in enumerate(raw_lines) if sym_l in ln.lower()]
            if hits:
                out.append(f"Text matches for {symbol!r} at lines: {hits[:15]}")
                first = hits[0]
                out.append(_numbered_slice(raw_lines, max(1, first - 15), min(len(raw_lines), first + 65)))
            else:
                out.append(f"No symbol or text match for {symbol!r} in {rel}.")
    else:
        if symbols:
            out.append("AST Outline:")
            for it in symbols[:120]:
                pad = "  " * it["indent"]
                out.append(f"{pad}L{it['start']}-L{it['end']}: {it['sig']}")
            if len(symbols) > 120:
                out.append(f"... [{len(symbols) - 120} more symbols omitted; pass --symbol or --lines]")
        else:
            out.append(_numbered_slice(raw_lines, 1, min(len(raw_lines), 80)))

    stem_kws = [p for p in re.split(r"[^A-Za-z0-9]+", Path(rel).stem) if len(p) >= 3]
    if symbol:
        stem_kws.extend(p for p in re.split(r"[^A-Za-z0-9]+", symbol) if len(p) >= 3)
    rel_tests = _find_related_tests(root, list(dict.fromkeys(stem_kws)), limit=5)
    if rel_tests:
        out.append("\nRelated Tests:")
        out.extend(rel_tests)
    return out


def _handle_query(root: Path, query: str, pkg: str | None, include_tests: bool) -> list[str]:
    q = query.strip()
    q_l = q.lower()
    py_files = _iter_py_files(root, pkg, include_tests=include_tests)

    ast_hits: list[tuple[int, str]] = []
    text_hits: list[str] = []
    for p in py_files:
        rel = str(p.relative_to(root))
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if q_l not in text.lower():
            continue
        try:
            for it in _collect_ast_symbols(text, rel):
                ql = it["qual"].lower()
                nl = it["name"].lower()
                if ql == q_l or nl == q_l:
                    ast_hits.append((0, f"  {rel}:L{it['start']}-L{it['end']}  {it['sig']}"))
                elif q_l in ql:
                    ast_hits.append((1, f"  {rel}:L{it['start']}-L{it['end']}  {it['sig']}"))
        except SyntaxError:
            pass

        if len(text_hits) < 30:
            for idx, line in enumerate(text.splitlines(), start=1):
                if q_l in line.lower():
                    snippet = line.strip()[:110]
                    text_hits.append(f"  {rel}:{idx}: {snippet}")
                    if len(text_hits) >= 30:
                        break

    out: list[str] = [f"=== QUERY: {q!r} (scope={pkg or '.'}, scanned {len(py_files)} py files) ==="]
    if ast_hits:
        ast_hits.sort(key=lambda x: (x[0], x[1]))
        out.append("AST Symbol Matches:")
        out.extend(line for _, line in ast_hits[:25])
    if text_hits:
        out.append("Source Line Matches:")
        out.extend(text_hits[:25])
    if not ast_hits and not text_hits:
        out.append("No source matches found.")

    kws = [k for k in re.split(r"[^A-Za-z0-9]+", q) if len(k) >= 3]
    rel_tests = _find_related_tests(root, kws or [q], limit=6)
    if rel_tests:
        out.append("Related Tests:")
        out.extend(rel_tests)
    return out


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="AST outline, numbered slice reader, and symbol/test locator.")
    parser.add_argument("--file", "-f", help="Relative path to target Python file")
    parser.add_argument("--symbol", "-s", help="Symbol name (e.g. ClassName.method or func) within --file")
    parser.add_argument("--lines", "-l", help="1-indexed inclusive range START:END within --file")
    parser.add_argument("--query", "-q", help="Symbol or keyword to search across repository source")
    parser.add_argument("--pkg", "-p", help="Optional package subdirectory scope for --query")
    parser.add_argument("--include-tests", action="store_true", help="Include test files in --query scan")
    parser.add_argument("positional", nargs="*", help="Optional positional <file_or_query> [symbol]")
    args = parser.parse_args(_normalize_argv(raw))

    root = _workspace_root()
    if not args.file and not args.query and args.positional:
        cand = args.positional[0]
        try:
            if _resolve_rel(root, cand).is_file():
                args.file = cand
                if len(args.positional) >= 2 and not args.symbol:
                    args.symbol = args.positional[1]
            else:
                args.query = cand
        except Exception:
            args.query = cand

    if not args.file and not args.query:
        parser.error("Provide --file <path> or --query <symbol_or_keyword>")

    sections: list[str] = []
    try:
        if args.file:
            sections.extend(_handle_file(root, args.file, args.symbol, args.lines))
        if args.query:
            if sections:
                sections.append("")
            sections.extend(_handle_query(root, args.query, args.pkg, args.include_tests))
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    rendered = "\n".join(sections)
    if len(rendered) > MAX_OUTPUT_CHARS:
        rendered = rendered[:MAX_OUTPUT_CHARS] + "\n... [output truncated to protect context; narrow --symbol/--lines/--pkg]"
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
