#!/usr/bin/env python3
"""Validate, verify, and package the submission.zip archive for Gemma 4 Developer Agent."""

from __future__ import annotations

import argparse
import ast
import os
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import yaml

# Competition constraints (synced with HARNESS_README.md)
DEFAULT_MAX_SUBMISSION_SIZE_BYTES = 3 * 1024 * 1024 * 1024  # 3 GiB
DEFAULT_MAX_FILE_COUNT = 10_000
DEFAULT_MAX_YAML_FILES = 1_000
DEFAULT_MAX_YAML_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_SKILL_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_INSTRUCTION_CHARS = 1_000_000
DEFAULT_MAX_TOTAL_INSTRUCTION_CHARS = 10_000_000
DEFAULT_MAX_AGENTS = 500
DEFAULT_MAX_SUB_AGENT_DEPTH = 50
DEFAULT_MAX_INCLUDE_DEPTH = 10
MAX_CONTEXT_TOKENS = 32_768

DEFAULT_ALLOWED_EXTENSIONS = frozenset({
    ".yaml",
    ".yml",
    ".md",
    ".txt",
    ".py",
    ".json",
    ".safetensors",
})

ALLOWED_MODEL_NAMES = frozenset({
    "gemma-4-31b-it-qat-w4a16-ct",
    "gemma-4-12b-it-qat-w4a16-ct",
    "gemma-4-e4b-it-qat-w4a16-ct",
    "gemma-4-e2b-it-qat-w4a16-ct",
})

FORBIDDEN_GEN_CONFIG_FIELDS = frozenset({
    "tools",
    "system_instruction",
    "http_options",
    "safety_settings",
    "response_schema",
})

ROOT_CONFIG_CANDIDATES = ("agent.yaml", "agent.yml", "root_agent.yaml", "root_agent.yml")
IGNORED_FILENAMES = {".ds_store", "thumbs.db", ".gitkeep"}
IGNORED_DIRS = {"__pycache__", ".git", ".ipynb_checkpoints"}
MODEL_PREFIXES = ("openai/", "google/", "hosted_vllm/", "custom/")
ADK_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
SAFE_ADAPTER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SKILL_KEBAB_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SKILL_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)

# Try importing competition constants if swegemma is installed (e.g. on Kaggle)
try:
    from swegemma.config import (  # type: ignore
        ALLOWED_SUBMISSION_EXTENSIONS,
        MAX_SUBMISSION_SIZE_BYTES,
    )
except ImportError:
    ALLOWED_SUBMISSION_EXTENSIONS = DEFAULT_ALLOWED_EXTENSIONS
    MAX_SUBMISSION_SIZE_BYTES = DEFAULT_MAX_SUBMISSION_SIZE_BYTES


class SubmissionValidationError(ValueError):
    """Raised when submission directory fails static competition contract checks."""


def normalize_model_name(raw_model: str) -> str:
    model = raw_model.strip()
    for prefix in MODEL_PREFIXES:
        if model.startswith(prefix):
            return model[len(prefix):]
    return model


def _resolve_include_path(source_root: Path, current_file: Path, raw_rel: str) -> Path:
    if "\x00" in raw_rel:
        raise SubmissionValidationError(f"Null byte in !include path inside {current_file}")
    rel = Path(raw_rel)
    if rel.is_absolute() or ".." in rel.parts:
        raise SubmissionValidationError(
            f"Illegal !include path {raw_rel!r} in {current_file.relative_to(source_root)}: traversal/absolute paths forbidden"
        )
    candidate = current_file.parent / rel
    if candidate.is_symlink():
        raise SubmissionValidationError(f"Symlink !include target forbidden: {candidate}")
    resolved_root = source_root.resolve()
    resolved_target = candidate.resolve()
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise SubmissionValidationError(
            f"!include target escapes submission root: {raw_rel!r}"
        ) from exc
    if not resolved_target.is_file():
        raise SubmissionValidationError(
            f"Missing !include target {raw_rel!r} referenced by {current_file.relative_to(source_root)}"
        )
    return resolved_target


def load_yaml_with_includes(
    yaml_path: Path,
    source_root: Path,
    *,
    depth: int = 0,
    stack: tuple[Path, ...] = (),
) -> Any:
    """Parse a YAML file resolving !include directives within source_root."""
    resolved = yaml_path.resolve()
    if depth > DEFAULT_MAX_INCLUDE_DEPTH:
        raise SubmissionValidationError(f"Exceeded max !include depth ({DEFAULT_MAX_INCLUDE_DEPTH}) at {yaml_path}")
    if resolved in stack:
        cycle = " -> ".join(str(p.relative_to(source_root.resolve())) for p in (*stack, resolved))
        raise SubmissionValidationError(f"Cyclic !include detected: {cycle}")
    if yaml_path.stat().st_size > DEFAULT_MAX_YAML_BYTES:
        raise SubmissionValidationError(f"YAML exceeds 50 MiB limit: {yaml_path}")

    class _IncludeLoader(yaml.SafeLoader):
        pass

    def _construct_include(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
        raw_rel = loader.construct_scalar(node)
        target = _resolve_include_path(source_root, yaml_path, str(raw_rel))
        ext = target.suffix.lower()
        if ext in {".md", ".txt"}:
            return target.read_text(encoding="utf-8")
        if ext in {".yaml", ".yml"}:
            return load_yaml_with_includes(
                target,
                source_root,
                depth=depth + 1,
                stack=(*stack, resolved),
            )
        raise SubmissionValidationError(
            f"Unsupported !include extension {ext!r} in {yaml_path.relative_to(source_root)}"
        )

    _IncludeLoader.add_constructor("!include", _construct_include)
    text = yaml_path.read_text(encoding="utf-8")
    return yaml.load(text, Loader=_IncludeLoader)


def _should_ignore_file(filename: str) -> bool:
    lower = filename.lower()
    return (
        lower in IGNORED_FILENAMES
        or lower.endswith(".pyc")
        or filename.startswith("._")
    )


def validate_source(source_dir: Path) -> tuple[list[Path], list[str]]:
    """Validate submission directory structure, YAML contracts, and ADK safety rules.

    Returns (files_to_pack, warnings).
    """
    if not source_dir.exists() or not source_dir.is_dir():
        raise SubmissionValidationError(f"Source directory does not exist: {source_dir}")

    root_configs = [source_dir / name for name in ROOT_CONFIG_CANDIDATES if (source_dir / name).exists()]
    if len(root_configs) == 0:
        raise SubmissionValidationError(
            f"No root config found in {source_dir} (expected one of {ROOT_CONFIG_CANDIDATES})"
        )
    if len(root_configs) > 1:
        raise SubmissionValidationError(
            f"Multiple root configs found in {source_dir}: {[p.name for p in root_configs]}"
        )
    root_config = root_configs[0]
    if root_config.stat().st_size == 0:
        raise SubmissionValidationError(f"Root config '{root_config.name}' is empty (0 bytes).")

    files_to_pack: list[Path] = []
    disallowed: list[str] = []
    symlinks: list[str] = []
    total_size = 0
    yaml_count = 0

    for root, dirs, files in os.walk(source_dir, followlinks=False):
        root_path = Path(root)
        kept_dirs = []
        for d in dirs:
            if d.lower() in IGNORED_DIRS:
                continue
            dpath = root_path / d
            if dpath.is_symlink():
                symlinks.append(str(dpath.relative_to(source_dir)))
            else:
                kept_dirs.append(d)
        dirs[:] = kept_dirs

        for f in files:
            file_path = root_path / f
            if _should_ignore_file(f):
                continue
            if file_path.is_symlink():
                symlinks.append(str(file_path.relative_to(source_dir)))
                continue

            ext = file_path.suffix.lower()
            rel_path = file_path.relative_to(source_dir)
            if ext not in ALLOWED_SUBMISSION_EXTENSIONS:
                disallowed.append(f"{rel_path} (unsupported extension: {ext!r})")
            else:
                files_to_pack.append(file_path)
                total_size += file_path.stat().st_size
                if ext in {".yaml", ".yml"}:
                    yaml_count += 1

    if symlinks:
        raise SubmissionValidationError(f"Symlinks are forbidden in submissions: {symlinks}")
    if disallowed:
        raise SubmissionValidationError("Disallowed files:\n  - " + "\n  - ".join(disallowed))
    if len(files_to_pack) > DEFAULT_MAX_FILE_COUNT:
        raise SubmissionValidationError(f"File count {len(files_to_pack)} exceeds {DEFAULT_MAX_FILE_COUNT}")
    if yaml_count > DEFAULT_MAX_YAML_FILES:
        raise SubmissionValidationError(f"YAML file count {yaml_count} exceeds {DEFAULT_MAX_YAML_FILES}")
    if total_size > MAX_SUBMISSION_SIZE_BYTES:
        raise SubmissionValidationError(
            f"Total unpacked size {total_size} exceeds {MAX_SUBMISSION_SIZE_BYTES} bytes (3 GiB)"
        )

    warnings: list[str] = []
    declared_models: set[str] = set()
    output_keys: set[str] = set()
    instructions_to_check: list[tuple[str, str]] = []
    total_instruction_chars = 0
    agent_count = 0

    def _inspect_agent(cfg: dict[str, Any], cfg_path: Path, depth: int) -> None:
        nonlocal agent_count, total_instruction_chars
        if not isinstance(cfg, dict):
            raise SubmissionValidationError(f"Agent config must be a YAML mapping: {cfg_path}")
        agent_count += 1
        if agent_count > DEFAULT_MAX_AGENTS:
            raise SubmissionValidationError(f"Total agents exceed {DEFAULT_MAX_AGENTS}")
        if depth > DEFAULT_MAX_SUB_AGENT_DEPTH:
            raise SubmissionValidationError(f"Sub-agent nesting exceeds {DEFAULT_MAX_SUB_AGENT_DEPTH}")

        name = cfg.get("name")
        if not name or not isinstance(name, str):
            raise SubmissionValidationError(f"Agent missing valid 'name' in {cfg_path.relative_to(source_dir)}")

        agent_class = cfg.get("agent_class", "LlmAgent")
        if agent_class == "LlmAgent":
            raw_model = cfg.get("model")
            if raw_model:
                declared_models.add(normalize_model_name(str(raw_model)))

        adapter_name = cfg.get("adapter")
        if adapter_name is not None:
            if not isinstance(adapter_name, str) or not SAFE_ADAPTER_NAME_RE.fullmatch(adapter_name):
                raise SubmissionValidationError(f"Invalid adapter name {adapter_name!r} in {cfg_path}")
            adapter_dir = source_dir / "adapters" / adapter_name
            if not (adapter_dir / "adapter_config.json").is_file() or not (adapter_dir / "adapter_model.safetensors").is_file():
                raise SubmissionValidationError(
                    f"Adapter {adapter_name!r} missing adapter_config.json or adapter_model.safetensors under {adapter_dir}"
                )

        if cfg.get("output_key"):
            output_keys.add(str(cfg["output_key"]))

        for field in ("instruction", "global_instruction"):
            val = cfg.get(field)
            if isinstance(val, str):
                if len(val) > DEFAULT_MAX_INSTRUCTION_CHARS:
                    raise SubmissionValidationError(f"{field} in {name} exceeds {DEFAULT_MAX_INSTRUCTION_CHARS} chars")
                total_instruction_chars += len(val)
                instructions_to_check.append((f"{name}.{field}", val))

        gen_cfg = cfg.get("generate_content_config")
        if isinstance(gen_cfg, dict):
            forbidden = sorted(FORBIDDEN_GEN_CONFIG_FIELDS.intersection(gen_cfg.keys()))
            if forbidden:
                raise SubmissionValidationError(
                    f"Forbidden fields in generate_content_config of {name}: {forbidden}"
                )
            max_out = gen_cfg.get("max_output_tokens")
            if max_out is not None and not (1 <= int(max_out) <= MAX_CONTEXT_TOKENS):
                raise SubmissionValidationError(
                    f"max_output_tokens={max_out} in {name} must be in [1, {MAX_CONTEXT_TOKENS}]"
                )
            tcfg = gen_cfg.get("thinking_config")
            if isinstance(tcfg, dict):
                tbudget = tcfg.get("thinking_budget")
                if tbudget is not None and not (0 <= int(tbudget) <= MAX_CONTEXT_TOKENS):
                    raise SubmissionValidationError(
                        f"thinking_budget={tbudget} in {name} must be in [0, {MAX_CONTEXT_TOKENS}]"
                    )
                if adapter_name is not None and tcfg.get("thinking_level"):
                    warnings.append(
                        f"{name}: omit thinking_level when using LoRA on vLLM; use thinking_budget + include_thoughts instead."
                    )

        skills = cfg.get("skills")
        if skills is not None:
            if not isinstance(skills, list):
                raise SubmissionValidationError(f"'skills' must be a list in {name}")
            for srel in skills:
                sdir = _resolve_skill_dir(source_dir, str(srel))
                _validate_skill_dir(sdir, str(srel))
                skill_size = sum(p.stat().st_size for p in sdir.rglob("*") if p.is_file())
                if skill_size > DEFAULT_MAX_SKILL_BYTES:
                    raise SubmissionValidationError(f"Skill {srel!r} exceeds 50 MiB limit")

        for sub in cfg.get("sub_agents") or []:
            if isinstance(sub, dict) and "config_path" in sub:
                sub_path = _resolve_rel_config(source_dir, sub["config_path"])
                _inspect_agent(load_yaml_with_includes(sub_path, source_dir), sub_path, depth + 1)
            elif isinstance(sub, dict):
                _inspect_agent(sub, cfg_path, depth + 1)

        for tool in cfg.get("tools") or []:
            if isinstance(tool, dict) and isinstance(tool.get("agent_tool"), dict):
                at = tool["agent_tool"]
                if "config_path" in at:
                    sub_path = _resolve_rel_config(source_dir, at["config_path"])
                    _inspect_agent(load_yaml_with_includes(sub_path, source_dir), sub_path, depth + 1)
            elif isinstance(tool, str) and tool == "get_code_subgraph":
                warnings.append(
                    f"{name}: tool 'get_code_subgraph' takes list[str]; known Kaggle vLLM gemma4_tool_parser array bug may hang on some outputs."
                )

    root_data = load_yaml_with_includes(root_config, source_dir)
    _inspect_agent(root_data, root_config, 0)

    if total_instruction_chars > DEFAULT_MAX_TOTAL_INSTRUCTION_CHARS:
        raise SubmissionValidationError(
            f"Total instruction chars {total_instruction_chars} exceeds {DEFAULT_MAX_TOTAL_INSTRUCTION_CHARS}"
        )

    if len(declared_models) != 1:
        raise SubmissionValidationError(
            f"Single Base Model Rule violated: expected 1 unique model, found {sorted(declared_models)}"
        )
    model_name = next(iter(declared_models))
    if model_name not in ALLOWED_MODEL_NAMES:
        raise SubmissionValidationError(
            f"Model {model_name!r} is not in ALLOWED_MODEL_NAMES {sorted(ALLOWED_MODEL_NAMES)}"
        )

    valid_state_vars = {"problem_description", "hints"} | output_keys
    for loc, text in instructions_to_check:
        bad_vars = sorted({m.group(1) for m in ADK_PLACEHOLDER_RE.finditer(text)} - valid_state_vars)
        if bad_vars:
            raise SubmissionValidationError(
                f"ADK template hazard in {loc}: unescaped {{var}} placeholders {bad_vars} not in session.state {sorted(valid_state_vars)}"
            )

    for eval_name in ("eval_config.yaml", "eval_config.yml"):
        eval_path = source_dir / eval_name
        if eval_path.is_file():
            eval_raw = load_yaml_with_includes(eval_path, source_dir) or {}
            eval_sec = eval_raw.get("evaluation", eval_raw)
            if not isinstance(eval_sec, dict):
                raise SubmissionValidationError(f"{eval_name} must contain a mapping")
            max_min = eval_sec.get("max_time_minutes")
            if max_min is not None and float(max_min) > 6.5:
                warnings.append(
                    f"{eval_name}: max_time_minutes={max_min} risks the 12h (~720m / ~116-120 tasks) timeout if many tasks stall."
                )
            break

    return files_to_pack, warnings


def _resolve_rel_config(source_root: Path, raw_rel: str) -> Path:
    rel = Path(raw_rel)
    if rel.is_absolute() or ".." in rel.parts:
        raise SubmissionValidationError(f"Illegal config_path {raw_rel!r}")
    candidate = (source_root / rel).resolve()
    try:
        candidate.relative_to(source_root.resolve())
    except ValueError as exc:
        raise SubmissionValidationError(f"config_path escapes root: {raw_rel!r}") from exc
    if not candidate.is_file():
        raise SubmissionValidationError(f"Missing referenced agent config: {raw_rel!r}")
    return candidate


def _resolve_skill_dir(source_root: Path, raw_rel: str) -> Path:
    rel = Path(raw_rel)
    if rel.is_absolute() or ".." in rel.parts:
        raise SubmissionValidationError(f"Illegal skill path {raw_rel!r}")
    candidate = (source_root / rel).resolve()
    try:
        candidate.relative_to(source_root.resolve())
    except ValueError as exc:
        raise SubmissionValidationError(f"Skill path escapes root: {raw_rel!r}") from exc
    if not candidate.is_dir():
        raise SubmissionValidationError(f"Missing skill directory: {raw_rel!r}")
    return candidate


def _validate_skill_dir(skill_dir: Path, raw_rel: str) -> None:
    """Validate Google ADK SkillToolset SKILL.md frontmatter and script syntax."""
    manifest = skill_dir / "SKILL.md"
    if not manifest.is_file():
        raise SubmissionValidationError(f"Skill {raw_rel!r} is missing SKILL.md")

    text = manifest.read_text(encoding="utf-8")
    m = SKILL_FRONTMATTER_RE.match(text)
    if not m:
        raise SubmissionValidationError(
            f"Skill {raw_rel!r} SKILL.md must start with YAML frontmatter enclosed by '---'"
        )
    frontmatter = yaml.safe_load(m.group(1))
    if not isinstance(frontmatter, dict):
        raise SubmissionValidationError(f"Skill {raw_rel!r} SKILL.md frontmatter must be a YAML mapping")

    sname = frontmatter.get("name")
    if not isinstance(sname, str) or not SKILL_KEBAB_NAME_RE.fullmatch(sname) or len(sname) > 64:
        raise SubmissionValidationError(
            f"Skill {raw_rel!r} invalid 'name' {sname!r}: must be kebab-case [a-z0-9-] (<=64 chars)"
        )
    if sname != skill_dir.name:
        raise SubmissionValidationError(
            f"Skill {raw_rel!r} frontmatter name {sname!r} must match directory name {skill_dir.name!r}"
        )

    sdesc = frontmatter.get("description")
    if not isinstance(sdesc, str) or not sdesc.strip() or len(sdesc) > 1024:
        raise SubmissionValidationError(
            f"Skill {raw_rel!r} must declare non-empty 'description' (<=1024 chars) in SKILL.md frontmatter"
        )

    scripts_dir = skill_dir / "scripts"
    if scripts_dir.is_dir():
        for py_file in sorted(scripts_dir.rglob("*.py")):
            src = py_file.read_text(encoding="utf-8")
            try:
                ast.parse(src, filename=str(py_file))
                compile(src, str(py_file), "exec")
            except SyntaxError as exc:
                raise SubmissionValidationError(
                    f"Skill script syntax error in {py_file.relative_to(skill_dir.parent.parent)}:L{exc.lineno}: {exc.msg}"
                ) from exc


def create_submission_zip(source_dir: Path, output_zip: Path, files: list[Path]) -> None:
    """Create a clean zip archive with agent.yaml at the archive root."""
    if output_zip.exists():
        output_zip.unlink()
    output_zip.parent.mkdir(parents=True, exist_ok=True)

    print(f"Packaging {len(files)} files into {output_zip.name}...")
    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fpath in sorted(files):
            arcname = str(fpath.relative_to(source_dir))
            zf.write(fpath, arcname=arcname)
            size_kb = fpath.stat().st_size / 1024
            print(f"  + {arcname:<45} ({size_kb:8.2f} KB)")


def validate_archive(zip_path: Path) -> None:
    """Verify archive integrity against competition constraints."""
    if not zip_path.exists():
        raise SubmissionValidationError(f"Archive not found: {zip_path}")

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        total_size = sum(i.file_size for i in infos)
        if total_size > MAX_SUBMISSION_SIZE_BYTES:
            raise SubmissionValidationError(
                f"Archive total size {total_size} bytes exceeds limit of {MAX_SUBMISSION_SIZE_BYTES} bytes (3 GiB)."
            )
        names = set(zf.namelist())
        if not any(name in names for name in ROOT_CONFIG_CANDIDATES):
            raise SubmissionValidationError("Root config (agent.yaml) is missing from the root of zip archive!")

        for info in infos:
            if not info.is_dir():
                ext = Path(info.filename).suffix.lower()
                if ext not in ALLOWED_SUBMISSION_EXTENSIONS:
                    raise SubmissionValidationError(f"Disallowed file extension inside archive: {info.filename}")

    zip_size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"\nValidation SUCCESS: {zip_path.name} is ready for submission!")
    print(f"Archive Size: {zip_size_mb:.2f} MiB")
    print(f"Total Uncompressed: {total_size / (1024 * 1024):.2f} MiB")
    print(f"Files inside archive: {len(infos)}")


def build_submission(
    source_dir: Path,
    output_zip: Path,
    *,
    check_only: bool = False,
    sampling_override: Path | None = None,
) -> list[str]:
    """Validate and optionally package a submission directory."""
    if sampling_override is not None:
        if not sampling_override.is_file():
            raise SubmissionValidationError(f"Sampling override file not found: {sampling_override}")
        with tempfile.TemporaryDirectory(prefix="sub_stage_") as tmp_dir:
            staged = Path(tmp_dir) / "submission"
            shutil.copytree(
                source_dir,
                staged,
                ignore=shutil.ignore_patterns(".DS_Store", "._*", "__pycache__", "*.pyc"),
            )
            target_sampling = staged / "configs" / "sampling.yaml"
            target_sampling.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sampling_override, target_sampling)
            files_to_pack, warnings = validate_source(staged)
            if not check_only:
                create_submission_zip(staged, output_zip, files_to_pack)
                validate_archive(output_zip)
            return warnings

    files_to_pack, warnings = validate_source(source_dir)
    if check_only:
        print(f"Validation passed: {len(files_to_pack)} valid files found.")
        return warnings

    create_submission_zip(source_dir, output_zip, files_to_pack)
    validate_archive(output_zip)
    return warnings


def parse_args() -> argparse.Namespace:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Validate and build submission.zip")
    parser.add_argument(
        "--source",
        "-s",
        type=Path,
        default=repo_root / "submission",
        help="Path to submission directory (default: <repo_root>/submission)",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=repo_root / "submission.zip",
        help="Path to output zip file (default: <repo_root>/submission.zip)",
    )
    parser.add_argument(
        "--sampling-override",
        type=Path,
        default=None,
        help="Optional sampling.yaml override (e.g., evaluation/profiles/sampling_2xgpu_dev.yaml) without mutating source",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Validate source directory without creating zip file",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    print(f"Checking submission source: {args.source}")
    try:
        warnings = build_submission(
            args.source,
            args.output,
            check_only=args.check_only,
            sampling_override=args.sampling_override,
        )
    except SubmissionValidationError as exc:
        print(f"Validation FAILED:\n{exc}", file=sys.stderr)
        sys.exit(1)

    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)


if __name__ == "__main__":
    main()
