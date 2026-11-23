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

MAX_OUTPUT_CHARS = 4800
MAX_OUTLINE_CHARS = 3500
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
GENERIC_STEMS = frozenset({
    "__init__",
    "init",
    "utils",
    "util",
    "helpers",
    "helper",
    "base",
    "core",
    "models",
    "model",
    "types",
    "typing",
    "common",
    "exceptions",
    "errors",
    "cli",
    "main",
    "constants",
    "config",
    "compat",
    "internal",
})
GENERIC_DIR_PARTS = frozenset({"src", "lib", "pkg", "packages"})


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


def _short_annotation(ann: ast.AST | None, max_len: int = 24) -> str:
    if ann is None:
        return ""
    # Unwrap PEP 593 Annotated[T, metadata...] so verbose Doc(...) metadata never bloats signatures
    if isinstance(ann, ast.Subscript):
        val = ann.value
        is_annotated = (isinstance(val, ast.Name) and val.id == "Annotated") or (
            isinstance(val, ast.Attribute) and val.attr == "Annotated"
        )
        if is_annotated and isinstance(ann.slice, ast.Tuple) and ann.slice.elts:
            return _short_annotation(ann.slice.elts[0], max_len=max_len)
    try:
        rendered = ast.unparse(ann).strip()
    except Exception:
        return ""
    if "\n" in rendered or "\r" in rendered or len(rendered) > max_len:
        return ""
    return rendered


def _short_default(node: ast.AST | None) -> str:
    if node is None:
        return ""
    if isinstance(node, ast.Constant) and isinstance(node.value, (type(None), bool, int, float)):
        return f"={node.value!r}"
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) <= 10 and "\n" not in node.value:
        return f"={node.value!r}"
    return "=..."


def _fmt_arg(arg: ast.arg, default: ast.AST | None = None, prefix: str = "") -> str:
    ann = _short_annotation(arg.annotation, max_len=20)
    base = f"{prefix}{arg.arg}: {ann}" if ann else f"{prefix}{arg.arg}"
    return f"{base}{_short_default(default)}"


def _fmt_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    a = node.args
    parts: list[str] = []

    pos_all = [*a.posonlyargs, *a.args]
    num_pos_defaults = len(a.defaults)
    default_start = len(pos_all) - num_pos_defaults
    for idx, arg in enumerate(pos_all):
        default = a.defaults[idx - default_start] if idx >= default_start else None
        parts.append(_fmt_arg(arg, default))
        if a.posonlyargs and idx == len(a.posonlyargs) - 1:
            parts.append("/")

    if a.vararg is not None:
        parts.append(_fmt_arg(a.vararg, prefix="*"))
    elif a.kwonlyargs:
        parts.append("*")

    for arg, default in zip(a.kwonlyargs, a.kw_defaults):
        parts.append(_fmt_arg(arg, default))

    if a.kwarg is not None:
        parts.append(_fmt_arg(a.kwarg, prefix="**"))

    args_str = ", ".join(parts)
    if len(args_str) > 72:
        args_str = args_str[:69].rstrip(", ") + "..."
    ret_ann = _short_annotation(node.returns, max_len=28)
    ret = f" -> {ret_ann}" if ret_ann else ""
    sig = f"{prefix}{node.name}({args_str}){ret}"
    return re.sub(r"\s+", " ", sig)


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
            if not fn.endswith(".py") or fn.startswith("."):
                continue
            is_test_file = in_test_dir or fn.startswith("test_") or fn.endswith("_test.py")
            if tests_only and not is_test_file:
                continue
            if not tests_only and not include_tests and is_test_file:
                continue
            results.append(Path(dirpath) / fn)
    return results


def _fmt_symbol_line(it: dict, *, compact: bool = False) -> str:
    pad = "  " * it["indent"]
    if compact:
        return f"{pad}L{it['start']}-L{it['end']}: {it['kind']} {it['name']}"
    return f"{pad}L{it['start']}-L{it['end']}: {it['sig']}"


def _render_ast_outline(symbols: list[dict], max_chars: int = MAX_OUTLINE_CHARS) -> list[str]:
    """Render AST outline guaranteeing all top-level classes/functions stay visible in large files."""
    if not symbols:
        return []
    full_lines = [_fmt_symbol_line(it) for it in symbols]
    if sum(len(ln) + 1 for ln in full_lines) <= max_chars:
        return full_lines

    # Group into top-level blocks (indent == 0) + nested children (indent > 0)
    blocks: list[tuple[dict, list[dict]]] = []
    for it in symbols:
        if it["indent"] == 0 or not blocks:
            blocks.append((it, []))
        else:
            blocks[-1][1].append(it)

    top_lines = [_fmt_symbol_line(top) for top, _ in blocks]
    if sum(len(ln) + 1 for ln in top_lines) > max_chars:
        top_lines = [_fmt_symbol_line(top, compact=True) for top, _ in blocks]

    # Reserve budget for top-level lines plus potential per-class omission summary lines
    used = sum(len(ln) + 1 for ln in top_lines)
    summary_reserve = sum(64 for _, kids in blocks if kids)
    child_budget = max(0, max_chars - used - summary_reserve)

    # Fair round-robin allocation of nested methods across classes
    chosen_counts = [0] * len(blocks)
    if child_budget > 0:
        max_kids = max((len(kids) for _, kids in blocks), default=0)
        spent = 0
        for depth_idx in range(max_kids):
            added_any = False
            for b_idx, (_, kids) in enumerate(blocks):
                if depth_idx >= len(kids):
                    continue
                cand = _fmt_symbol_line(kids[depth_idx])
                cost = len(cand) + 1
                if spent + cost <= child_budget:
                    chosen_counts[b_idx] += 1
                    spent += cost
                    added_any = True
            if not added_any:
                break

    out: list[str] = []
    for b_idx, (top, kids) in enumerate(blocks):
        out.append(top_lines[b_idx])
        take = chosen_counts[b_idx]
        for k in kids[:take]:
            out.append(_fmt_symbol_line(k))
        omitted = len(kids) - take
        if omitted > 0:
            out.append(f"  ... [+{omitted} more methods in {top['name']}; pass --symbol {top['name']}]")
    return out


def _extract_file_test_keywords(rel_path: Path, symbol: str | None) -> tuple[list[str], str | None]:
    """Build targeted test-lookup keywords and dotted module hint, handling generic filenames & src/ layouts."""
    parts = list(rel_path.parts)
    if parts and parts[0].lower() in GENERIC_DIR_PARTS and len(parts) >= 2:
        mod_parts = parts[1:]
    else:
        mod_parts = parts

    module_hint: str | None = None
    if mod_parts and mod_parts[-1].endswith(".py"):
        stem = Path(mod_parts[-1]).stem
        dotted = mod_parts[:-1] if stem == "__init__" else [*mod_parts[:-1], stem]
        if len(dotted) >= 2 and all(p.isidentifier() for p in dotted):
            module_hint = ".".join(dotted)

    raw_stem = rel_path.stem.lower()
    stem_tokens = [p for p in re.split(r"[^A-Za-z0-9]+", rel_path.stem) if len(p) >= 3 and p.lower() != "init"]
    parent_dirs = [p for p in mod_parts[:-1] if p.lower() not in GENERIC_DIR_PARTS]

    kws: list[str] = []
    if raw_stem in GENERIC_STEMS or not stem_tokens:
        # Prefer immediate subpackage directory names (e.g., `auth` in `src/pkg/auth/utils.py`)
        subpkg_dirs = parent_dirs[1:] if len(parent_dirs) >= 2 else parent_dirs
        for d in reversed(subpkg_dirs):
            kws.extend(p for p in re.split(r"[^A-Za-z0-9]+", d) if len(p) >= 3)
        if not kws:
            kws.extend(stem_tokens)
    else:
        kws.extend(stem_tokens)

    if symbol:
        kws.extend(p for p in re.split(r"[^A-Za-z0-9]+", symbol) if len(p) >= 3)

    return list(dict.fromkeys(kws)), module_hint


def _find_related_tests(
    root: Path,
    keywords: list[str],
    *,
    module_hint: str | None = None,
    limit: int = 8,
) -> list[str]:
    clean_kws = [k.lower() for k in keywords if len(k) >= 3]
    mod_l = module_hint.lower() if module_hint and "." in module_hint else None
    mod_parent_l = mod_l.rsplit(".", 1)[0] if mod_l and mod_l.count(".") >= 2 else None
    if not clean_kws and not mod_l:
        return []

    scored: list[tuple[int, Path, list[str]]] = []
    for tpath in _iter_py_files(root, None, tests_only=True):
        rel = str(tpath.relative_to(root))
        rel_l = rel.lower()
        score = sum(4 for k in clean_kws if k in rel_l)
        try:
            text = tpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        text_l = text.lower()
        content_hits = sum(2 for k in clean_kws if k in text_l)
        if mod_l and mod_l in text_l:
            content_hits += 6
        elif mod_parent_l and mod_parent_l in text_l:
            content_hits += 4
        if score == 0 and content_hits == 0:
            continue
        score += content_hits

        kw_matched: list[str] = []
        fallback_tests: list[str] = []
        for m in re.finditer(r"^\s*(?:async\s+)?def\s+(test_[A-Za-z0-9_]+)\s*\(", text, re.MULTILINE):
            tname = m.group(1)
            ln = text.count("\n", 0, m.start()) + 1
            entry = f"{tname}:L{ln}"
            if any(k in tname.lower() for k in clean_kws):
                if len(kw_matched) < 5:
                    kw_matched.append(entry)
            elif len(fallback_tests) < 3:
                fallback_tests.append(entry)
            if len(kw_matched) >= 5:
                break

        matched_tests = kw_matched if len(kw_matched) >= 3 else [*kw_matched, *fallback_tests][:5]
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
                span_len = it["end"] - it["start"] + 1
                if it["kind"] == "class" and span_len > MAX_VIEW_LINES:
                    prefix_q = it["qual"] + "."
                    members = [
                        {**m, "indent": max(0, m["indent"] - it["indent"] - 1)}
                        for m in symbols
                        if m["qual"].startswith(prefix_q)
                    ]
                    if members:
                        out.append(f"Class Members ({len(members)}; pass --symbol {it['qual']}.<method> to read):")
                        out.extend(_render_ast_outline(members, max_chars=2400))
                        out.append(f"\nClass Header Preview (L{it['start']}-L{min(it['end'], it['start'] + 39)}):")
                        out.append(_numbered_slice(raw_lines, it["start"], min(it["end"], it["start"] + 39)))
                        continue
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
            out.extend(_render_ast_outline(symbols, max_chars=MAX_OUTLINE_CHARS))
        else:
            out.append(_numbered_slice(raw_lines, 1, min(len(raw_lines), 80)))

    stem_kws, module_hint = _extract_file_test_keywords(Path(rel), symbol)
    rel_tests = _find_related_tests(root, stem_kws, module_hint=module_hint, limit=5)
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
