#!/usr/bin/env python3
"""Reject secrets and generated/local artifacts from Git release candidates."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import sys
from typing import Iterable


DEFAULT_MAX_FILE_BYTES = 10 * 1024 * 1024

_GENERATED_SUFFIXES = {
    ".engine",
    ".hef",
    ".joblib",
    ".onnx",
    ".pt",
    ".pth",
    ".tflite",
}
_DATABASE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
_EVIDENCE_SUFFIXES = {".jpeg", ".jpg", ".png", ".webp"}
_EVIDENCE_PARTS = {"evidence", "results", "roadwatch_state", "runs"}
_SECRET_PATTERNS = (
    re.compile(rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----"),
    re.compile(rb"\brw_(?:live_)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(rb"\bAIza[0-9A-Za-z_-]{30,}\b"),
    re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
)
_ALLOWED_PLACEHOLDERS = (b"rw_replace_with_registered_device_key",)


@dataclass(frozen=True, order=True)
class Finding:
    code: str
    path: str
    detail: str


def _relative_path(root: Path, path: Path) -> tuple[Path | None, str]:
    try:
        relative = path.resolve().relative_to(root.resolve())
    except ValueError:
        return None, str(path)
    return relative, relative.as_posix()


def _artifact_code(relative: Path) -> str | None:
    suffix = relative.suffix.lower()
    parts = {part.lower() for part in relative.parts}
    if suffix in _GENERATED_SUFFIXES:
        return "generated-artifact"
    if suffix in _DATABASE_SUFFIXES or suffix in {".wal", ".shm"}:
        return "local-state"
    if suffix in _EVIDENCE_SUFFIXES and parts & _EVIDENCE_PARTS:
        return "local-state"
    return None


def check_paths(
    root: Path,
    paths: Iterable[Path],
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> list[Finding]:
    root = root.resolve()
    findings: list[Finding] = []
    for supplied_path in paths:
        path = Path(supplied_path)
        if not path.is_absolute():
            path = root / path
        relative, display = _relative_path(root, path)
        if relative is None:
            findings.append(Finding("outside-root", display, "path resolves outside repository"))
            continue
        if not path.is_file():
            continue
        artifact_code = _artifact_code(relative)
        if artifact_code is not None:
            findings.append(Finding(artifact_code, display, "generated or local-only artifact"))
            continue
        size = path.stat().st_size
        if size > max_file_bytes:
            findings.append(Finding("oversized", display, f"file is {size} bytes"))
            continue
        if size == 0:
            continue
        content = path.read_bytes()
        for placeholder in _ALLOWED_PLACEHOLDERS:
            content = content.replace(placeholder, b"")
        if any(pattern.search(content) for pattern in _SECRET_PATTERNS):
            findings.append(Finding("secret", display, "content resembles a credential"))
    return sorted(findings, key=lambda finding: (finding.path, finding.code))


def _git_candidates(root: Path) -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root,
        check=True,
        stdout=subprocess.PIPE,
    )
    return [root / item.decode("utf-8") for item in result.stdout.split(b"\0") if item]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--max-file-bytes", type=int, default=DEFAULT_MAX_FILE_BYTES)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    paths = args.paths or _git_candidates(root)
    findings = check_paths(root, paths, max_file_bytes=args.max_file_bytes)
    for finding in findings:
        print(f"{finding.code}: {finding.path}: {finding.detail}")
    if findings:
        print(f"release hygiene failed: {len(findings)} finding(s)", file=sys.stderr)
        return 1
    print(f"release hygiene passed: {len(paths)} candidate file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
