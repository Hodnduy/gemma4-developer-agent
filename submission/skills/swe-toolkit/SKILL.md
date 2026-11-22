---
name: swe-toolkit
description: Compact AST code locator, syntax-checked auto-rollback editor, and pre-submit audit gate for /workspace Python repositories.
---

# SWE Toolkit (`swe-toolkit`)

Use `run_skill_script` with `skill_name="swe-toolkit"` and `file_path` set to one of the three scripts below (`args` as CLI flags list). All scripts run inside `/workspace`, enforce protected-file rules, and cap output to protect context.

## 1. `scripts/locate.py` — AST Outline, Symbol Read & Test Finder
Use first to map a file or locate symbols + closest tests in ONE call:
- Outline a file with exact `Lstart-Lend` ranges:
  `args=["--file", "pkg/mod.py"]`
- Outline + print line-numbered source of a symbol:
  `args=["--file", "pkg/mod.py", "--symbol", "MyClass.method"]`
- Read exact numbered lines:
  `args=["--file", "pkg/mod.py", "--lines", "120:220"]`
- Search symbol/keyword across source + list matching test files & `test_*` functions:
  `args=["--query", "symbol_or_error_text", "--pkg", "pkg"]`

## 2. `scripts/safe_edit.py` — Backup Line-Range / Syntax-Gated Editor
Use built-in `edit_file` first for standard replacements. Use `scripts/safe_edit.py` for exact line-range edits, new files, or when `edit_file` fails — it runs `ast.parse` on `.py` files and **automatically rolls back** on any `SyntaxError`:
- Exact 1-indexed inclusive line-range replace (use `--insert-before` to insert at `--start-line`):
  `args=["--file", "pkg/mod.py", "--start-line", "120", "--end-line", "135", "--new-file", "/tmp/chunk.py"]`
- Exact/flexible text replace (auto-handles escaped newlines):
  `args=["--file", "pkg/mod.py", "--old", "<old snippet>", "--new", "<new snippet>"]`
- Create a new source file (auto-creates parent dirs, syntax-checked):
  `args=["--file", "pkg/new_mod.py", "--create", "--new-file", "/tmp/new_mod.py"]`

## 3. `scripts/preflight.py` — 1-Call Pre-Submit Audit Gate
Run right before `submit_patch()`:
- `args=[]` (or `args=["--import", "pkg.mod"]` to verify a specific module import).
- Automatically reverts accidental edits to protected test/config files, cleans obvious scratch files (`output.txt`, `repro*.py`, `*.log`, `*.bak`), checks `ast.parse` + `py_compile` on every changed `.py` file, runs an import smoke test, and prints `git status -s` + `git diff --stat`.
