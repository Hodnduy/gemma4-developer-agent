#!/usr/bin/env python3
"""Syntax-gated, auto-rollback file editor for /workspace source files."""

from __future__ import annotations

import argparse
import ast
import difflib
import json
import os
import re
import shlex
import sys
from pathlib import Path

MAX_DIFF_CHARS = 3500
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
    cleaned = cleaned.lstrip("/")
    p = Path(cleaned)
    if not cleaned or ".." in p.parts:
        raise ValueError(f"Illegal workspace path: {raw!r}")
    target = (root / p).resolve()
    target.relative_to(root)
    return target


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


def _reindent_block(new_block: str, target_indent: str) -> str:
    new_lines = new_block.splitlines(keepends=True)
    non_empty = [ln for ln in new_lines if ln.strip()]
    if not non_empty:
        return new_block
    min_indent = min(len(ln) - len(ln.lstrip(" \t")) for ln in non_empty)
    rebuilt: list[str] = []
    for ln in new_lines:
        if ln.strip():
            rebuilt.append(target_indent + ln[min_indent:])
        else:
            rebuilt.append(ln.lstrip(" \t"))
    return "".join(rebuilt)


def _unescape_literal_newlines(text: str) -> str:
    """Decode literal \\n and \\t when an LLM emits escaped single-line strings in CLI args."""
    if "\n" not in text and ("\\n" in text or "\\t" in text):
        text = re.sub(r"(?<!\\)\\n", "\n", text)
        text = re.sub(r"(?<!\\)\\t", "\t", text)
    return text


def _apply_text_replace_once(content: str, old_text: str, new_text: str, allow_all: bool) -> tuple[str, str, int]:
    norm_content = content.replace("\r\n", "\n")
    norm_old = old_text.replace("\r\n", "\n")
    norm_new = new_text.replace("\r\n", "\n")
    if not norm_old:
        raise ValueError("--old must be non-empty")

    # Tier 1: exact substring match
    cnt = norm_content.count(norm_old)
    if cnt > 0:
        if cnt > 1 and not allow_all:
            raise ValueError(f"--old matched {cnt} occurrences; add 3-5 lines of context or pass --all")
        updated = norm_content.replace(norm_old, norm_new) if allow_all else norm_content.replace(norm_old, norm_new, 1)
        return updated, "exact", cnt if allow_all else 1

    # Tier 2: stripped line-by-line match preserving target base indentation
    src_lines = norm_content.splitlines(keepends=True)
    old_lines = norm_old.splitlines()
    old_stripped = [ln.strip() for ln in old_lines]
    n = len(old_stripped)
    matches: list[int] = []
    for i in range(0, len(src_lines) - n + 1):
        if all(src_lines[i + j].strip() == old_stripped[j] for j in range(n)):
            matches.append(i)
    if not matches:
        raise ValueError("--old not found (tried exact and whitespace-flexible matching)")
    if len(matches) > 1 and not allow_all:
        line_nums = [m + 1 for m in matches[:10]]
        raise ValueError(f"--old matched {len(matches)} blocks (lines {line_nums}); add context or pass --all")

    chosen = matches if allow_all else [matches[0]]
    out_lines = list(src_lines)
    for idx in reversed(chosen):
        first_non_empty = next((src_lines[idx + j] for j in range(n) if src_lines[idx + j].strip()), "")
        base_indent = first_non_empty[: len(first_non_empty) - len(first_non_empty.lstrip(" \t"))]
        repl = _reindent_block(norm_new, base_indent)
        if repl and not repl.endswith("\n") and (idx + n < len(src_lines) or src_lines[idx + n - 1].endswith("\n")):
            repl += "\n"
        out_lines[idx : idx + n] = repl.splitlines(keepends=True)
    return "".join(out_lines), "flexible", len(chosen)


def _apply_text_replace(content: str, old_text: str, new_text: str, allow_all: bool) -> tuple[str, str, int]:
    try:
        return _apply_text_replace_once(content, old_text, new_text, allow_all)
    except ValueError as first_err:
        if "not found" in str(first_err) and "\n" not in old_text and ("\\n" in old_text or "\\t" in old_text):
            unesc_old = _unescape_literal_newlines(old_text)
            unesc_new = _unescape_literal_newlines(new_text)
            updated, strat, occ = _apply_text_replace_once(content, unesc_old, unesc_new, allow_all)
            return updated, f"unescaped-{strat}", occ
        raise


def _apply_line_edit(
    content: str,
    start_line: int,
    end_line: int | None,
    new_text: str,
    insert_before: bool,
) -> tuple[str, str, int]:
    lines = content.replace("\r\n", "\n").splitlines(keepends=True)
    total = len(lines)
    if start_line < 1 or start_line > total + (1 if insert_before else 0):
        raise ValueError(f"--start-line={start_line} out of range (file has {total} lines)")

    norm_new = new_text.replace("\r\n", "\n")
    if norm_new and not norm_new.endswith("\n"):
        norm_new += "\n"
    new_lines = norm_new.splitlines(keepends=True) if norm_new else []

    if insert_before:
        idx = start_line - 1
        updated = lines[:idx] + new_lines + lines[idx:]
        return "".join(updated), f"insert-before:L{start_line}", 1

    eff_end = start_line if end_line is None else end_line
    if eff_end < start_line or eff_end > total:
        raise ValueError(f"--end-line={eff_end} invalid for start={start_line}, total={total}")
    updated = lines[: start_line - 1] + new_lines + lines[eff_end:]
    return "".join(updated), f"line-range:L{start_line}-L{eff_end}", 1


def _syntax_error_context(source: str, exc: SyntaxError) -> str:
    lines = source.splitlines()
    ln = exc.lineno or 1
    lo = max(1, ln - 3)
    hi = min(len(lines), ln + 3)
    ctx = []
    for i in range(lo, hi + 1):
        mark = ">>>" if i == ln else "   "
        ctx.append(f"{mark} {i:4d}: {lines[i - 1]}")
    return f"SyntaxError at line {exc.lineno}, col {exc.offset}: {exc.msg}\n" + "\n".join(ctx)


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="Safe source file editor with AST syntax gate and auto-rollback.")
    parser.add_argument("--file", "-f", required=True, help="Relative path inside /workspace")
    parser.add_argument("--old", help="Exact/flexible text block to replace")
    parser.add_argument("--old-file", help="Path (e.g. /tmp/old.txt) containing text to replace")
    parser.add_argument("--new", help="Replacement or new file content")
    parser.add_argument("--new-file", help="Path (e.g. /tmp/new.txt) containing replacement/new content")
    parser.add_argument("--start-line", type=int, help="1-indexed start line for line-range edit")
    parser.add_argument("--end-line", type=int, help="1-indexed inclusive end line for line-range edit")
    parser.add_argument("--insert-before", action="store_true", help="Insert --new before --start-line")
    parser.add_argument("--create", action="store_true", help="Create or overwrite a new source file")
    parser.add_argument("--all", dest="allow_all", action="store_true", help="Replace all matching occurrences of --old")
    args = parser.parse_args(_normalize_argv(raw))

    root = _workspace_root()
    try:
        target = _resolve_rel(root, args.file)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    rel = target.relative_to(root)
    if _is_protected(rel):
        print(
            f"ERROR: Refusing to modify protected test/config file {rel}. "
            "Put scratch tests in /tmp/repro.py instead.",
            file=sys.stderr,
        )
        return 1

    if args.new_file:
        new_text = Path(args.new_file).read_text(encoding="utf-8")
    elif args.new is not None:
        new_text = args.new
    else:
        print("ERROR: Provide --new or --new-file", file=sys.stderr)
        return 1

    old_text: str | None = None
    if args.old_file:
        old_text = Path(args.old_file).read_text(encoding="utf-8")
    elif args.old is not None:
        old_text = args.old

    existed = target.exists()
    original_bytes = target.read_bytes() if existed else None
    original_text = original_bytes.decode("utf-8", errors="replace") if original_bytes is not None else ""

    def _compute(raw_new: str) -> tuple[str, str, int]:
        if args.create:
            return raw_new.replace("\r\n", "\n"), "create", 1
        if old_text is not None:
            if not existed:
                raise FileNotFoundError(f"Target file does not exist: {rel} (pass --create for new files)")
            return _apply_text_replace(original_text, old_text, raw_new, args.allow_all)
        if args.start_line is not None:
            if not existed:
                raise FileNotFoundError(f"Target file does not exist: {rel} (pass --create for new files)")
            return _apply_line_edit(original_text, args.start_line, args.end_line, raw_new, args.insert_before)
        raise ValueError("Specify one of: --old/--old-file, --start-line, or --create")

    try:
        updated_text, strategy, occ = _compute(new_text)
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    # Write atomically and gate Python files with ast.parse; retry unescaped \\n once before rollback
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(updated_text, encoding="utf-8")

    if target.suffix.lower() == ".py":
        try:
            ast.parse(updated_text, filename=str(rel))
            compile(updated_text, str(rel), "exec")
        except SyntaxError as exc:
            recovered = False
            if "\n" not in new_text and ("\\n" in new_text or "\\t" in new_text):
                try:
                    alt_text, alt_strat, alt_occ = _compute(_unescape_literal_newlines(new_text))
                    ast.parse(alt_text, filename=str(rel))
                    compile(alt_text, str(rel), "exec")
                    target.write_text(alt_text, encoding="utf-8")
                    updated_text = alt_text
                    strategy = f"{alt_strat}+unescaped" if "unescaped" not in alt_strat else alt_strat
                    occ = alt_occ
                    recovered = True
                except Exception:
                    recovered = False
            if not recovered:
                if existed and original_bytes is not None:
                    target.write_bytes(original_bytes)
                elif not existed and target.exists():
                    target.unlink()
                print(
                    f"ROLLBACK: Edit to {rel} rejected due to Python SyntaxError (file restored unchanged).\n"
                    + _syntax_error_context(updated_text, exc),
                    file=sys.stderr,
                )
                return 1

    diff_lines = list(
        difflib.unified_diff(
            original_text.replace("\r\n", "\n").splitlines(),
            updated_text.splitlines(),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
            lineterm="",
            n=2,
        )
    )
    diff_str = "\n".join(diff_lines)
    if len(diff_str) > MAX_DIFF_CHARS:
        diff_str = diff_str[:MAX_DIFF_CHARS] + "\n... [diff truncated]"

    ast_note = "ast.parse=OK" if target.suffix.lower() == ".py" else "non-py"
    print(f"OK: {rel} | strategy={strategy} | occurrences={occ} | {ast_note} | lines={len(updated_text.splitlines())}")
    if diff_str:
        print(diff_str)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
