#!/usr/bin/env python3
"""Build and validate the submission.zip archive for Kaggle Gemma 4 Developer Agent."""

import argparse
import os
import shutil
import sys
import zipfile
from pathlib import Path

# Fallback constraints if swegemma is not installed (e.g. running on local machine)
DEFAULT_MAX_SUBMISSION_SIZE_BYTES = 3 * 1024 * 1024 * 1024  # 3 GiB
DEFAULT_ALLOWED_EXTENSIONS = {
    ".yaml",
    ".yml",
    ".json",
    ".md",
    ".txt",
    ".py",
    ".safetensors",
    ".bin",
    ".pt",
    ".pth",
    ".jinja",
    ".jinja2",
    ".toml",
}

# Try importing competition constraints if swegemma is available
try:
    from swegemma.config import (  # type: ignore
        ALLOWED_SUBMISSION_EXTENSIONS,
        MAX_SUBMISSION_SIZE_BYTES,
    )
except ImportError:
    ALLOWED_SUBMISSION_EXTENSIONS = DEFAULT_ALLOWED_EXTENSIONS
    MAX_SUBMISSION_SIZE_BYTES = DEFAULT_MAX_SUBMISSION_SIZE_BYTES

IGNORED_FILENAMES = {".ds_store", "thumbs.db", ".gitkeep"}
IGNORED_DIRS = {"__pycache__", ".git", ".ipynb_checkpoints"}


def parse_args() -> argparse.Namespace:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Build and validate submission.zip")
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
        "--check-only",
        action="store_true",
        help="Validate source directory without creating zip file",
    )
    return parser.parse_args()


def validate_source(source_dir: Path) -> list[Path]:
    """Validate source directory structure and return files to package."""
    if not source_dir.exists() or not source_dir.is_dir():
        print(f"Error: Source directory does not exist: {source_dir}", file=sys.stderr)
        sys.exit(1)

    agent_yaml = source_dir / "agent.yaml"
    if not agent_yaml.exists():
        print(
            f"Error: Required file 'agent.yaml' not found at {source_dir}/agent.yaml",
            file=sys.stderr,
        )
        sys.exit(1)

    if agent_yaml.stat().st_size == 0:
        print(
            f"Error: 'agent.yaml' is empty (0 bytes). Fill in agent configuration first.",
            file=sys.stderr,
        )
        sys.exit(1)

    files_to_pack: list[Path] = []
    disallowed: list[str] = []

    for root, dirs, files in os.walk(source_dir):
        dirs[:] = [d for d in dirs if d.lower() not in IGNORED_DIRS]
        for f in files:
            file_path = Path(root) / f
            fname_lower = f.lower()

            if fname_lower in IGNORED_FILENAMES or fname_lower.endswith(".pyc"):
                continue

            ext = file_path.suffix.lower()
            rel_path = file_path.relative_to(source_dir)

            if ext not in ALLOWED_SUBMISSION_EXTENSIONS:
                disallowed.append(f"{rel_path} (unsupported extension: '{ext}')")
            else:
                files_to_pack.append(file_path)

    if disallowed:
        print("Error: Found files with disallowed extensions:", file=sys.stderr)
        for item in disallowed:
            print(f"  - {item}", file=sys.stderr)
        sys.exit(1)

    return files_to_pack


def create_submission_zip(source_dir: Path, output_zip: Path, files: list[Path]) -> None:
    """Create a clean zip archive with agent.yaml at the archive root."""
    if output_zip.exists():
        output_zip.unlink()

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
        print(f"Error: Archive not found: {zip_path}", file=sys.stderr)
        sys.exit(1)

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        total_size = sum(i.file_size for i in infos)

        if total_size > MAX_SUBMISSION_SIZE_BYTES:
            print(
                f"Error: Archive total size {total_size} bytes exceeds limit of "
                f"{MAX_SUBMISSION_SIZE_BYTES} bytes (3 GiB).",
                file=sys.stderr,
            )
            sys.exit(1)

        names = zf.namelist()
        if "agent.yaml" not in names:
            print("Error: 'agent.yaml' is missing from the root of zip archive!", file=sys.stderr)
            sys.exit(1)

        for info in infos:
            if not info.is_dir():
                ext = Path(info.filename).suffix.lower()
                if ext not in ALLOWED_SUBMISSION_EXTENSIONS:
                    print(
                        f"Error: Disallowed file extension inside archive: {info.filename}",
                        file=sys.stderr,
                    )
                    sys.exit(1)

    zip_size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"\nValidation SUCCESS: {zip_path.name} is ready for submission!")
    print(f"Archive Size: {zip_size_mb:.2f} MiB")
    print(f"Total Uncompressed: {total_size / (1024 * 1024):.2f} MiB")
    print(f"Files inside archive: {len(infos)}")


def main() -> None:
    args = parse_args()
    print(f"Checking submission source: {args.source}")
    files_to_pack = validate_source(args.source)

    if args.check_only:
        print(f"Validation passed: {len(files_to_pack)} valid files found.")
        return

    create_submission_zip(args.source, args.output, files_to_pack)
    validate_archive(args.output)


if __name__ == "__main__":
    main()