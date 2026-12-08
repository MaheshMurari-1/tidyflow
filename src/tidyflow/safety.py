"""Filesystem safety helpers, collision resolution, and formatting utilities."""

from __future__ import annotations

import fnmatch
import os
import re
import time
from pathlib import Path
from typing import Iterable

from tidyflow.models import CollisionPolicy

PROTECTED_DIR_NAMES: frozenset[str] = frozenset({".git", ".hg", ".svn", ".tidyflow"})

_SIZE_UNITS: dict[str, int] = {
    "b": 1,
    "kb": 1024,
    "kib": 1024,
    "mb": 1024**2,
    "mib": 1024**2,
    "gb": 1024**3,
    "gib": 1024**3,
    "tb": 1024**4,
    "tib": 1024**4,
}
_SIZE_PATTERN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]*)\s*$")


def format_bytes(size: int) -> str:
    """Format a byte count as a concise human-readable string."""
    if size < 0:
        raise ValueError(f"Byte size cannot be negative: {size}")
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB", "PB"):
        value /= 1024.0
        if value < 1024.0 or unit == "PB":
            return f"{value:.1f} {unit}"
    return f"{size} B"


def parse_size(spec: str | int | float) -> int:
    """Parse an integer or human-readable size string (e.g. '10MB') into bytes."""
    if isinstance(spec, bool):
        raise ValueError("Size cannot be a boolean.")
    if isinstance(spec, (int, float)):
        if spec < 0:
            raise ValueError(f"Size cannot be negative: {spec}")
        return int(spec)
    match = _SIZE_PATTERN.match(spec)
    if not match:
        raise ValueError(f"Invalid size specification: {spec!r}")
    amount = float(match.group(1))
    unit = (match.group(2) or "b").lower()
    if unit not in _SIZE_UNITS:
        raise ValueError(f"Unknown size unit {unit!r} in {spec!r}")
    return int(amount * _SIZE_UNITS[unit])


def is_hidden(path: Path, root: Path) -> bool:
    """Return True if any segment of `path` relative to `root` starts with a dot."""
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        rel = path
    return any(part.startswith(".") for part in rel.parts if part not in (".", ""))


def matches_ignore(path: Path, root: Path, ignore_patterns: tuple[str, ...]) -> bool:
    """Return True if `path` is protected or matches any configured ignore pattern."""
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        rel = path

    parts = [p for p in rel.parts if p not in (".", "")]
    if any(part in PROTECTED_DIR_NAMES for part in parts):
        return True

    rel_posix = rel.as_posix()
    for pattern in ignore_patterns:
        if any(fnmatch.fnmatch(part, pattern) for part in parts):
            return True
        if fnmatch.fnmatch(rel_posix, pattern):
            return True
    return False


def ensure_within_root(target: Path, root: Path) -> Path:
    """Resolve `target` and verify it stays inside `root` (prevents path traversal)."""
    resolved_root = root.resolve()
    resolved_target = target.resolve()
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(
            f"Path {resolved_target} escapes workspace root {resolved_root}"
        ) from exc
    return resolved_target


def resolve_collision(
    destination: Path, policy: CollisionPolicy
) -> tuple[Path | None, str | None]:
    """Determine final destination path under a collision policy."""
    if not destination.exists():
        return destination, None
    if policy == "skip":
        return None, "destination already exists"
    if policy == "overwrite":
        return destination, None
    if policy == "rename":
        stem = destination.stem
        suffix = destination.suffix
        parent = destination.parent
        for idx in range(1, 10_000):
            candidate = parent / f"{stem}_{idx}{suffix}"
            if not candidate.exists():
                return candidate, None
        return None, "exhausted unique rename suffixes"
    raise ValueError(f"Unsupported collision policy: {policy!r}")


def file_age_days(path: Path, now_ts: float | None = None) -> float:
    """Compute file or directory age in days from its modification timestamp."""
    current = time.time() if now_ts is None else now_ts
    mtime = path.stat().st_mtime
    return max(0.0, (current - mtime) / 86400.0)


def safe_stat_size(path: Path) -> int:
    """Return file size in bytes, or 0 if inaccessible."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


def directory_stats(path: Path) -> tuple[int, int, float]:
    """Return (total_bytes, file_count, newest_mtime) across a directory subtree."""
    total_bytes = 0
    file_count = 0
    try:
        newest_mtime = path.stat().st_mtime
    except OSError:
        newest_mtime = time.time()

    for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
        dp = Path(dirpath)
        for name in filenames:
            fp = dp / name
            try:
                st = fp.lstat()
            except OSError:
                continue
            file_count += 1
            total_bytes += st.st_size
            if st.st_mtime > newest_mtime:
                newest_mtime = st.st_mtime
    return total_bytes, file_count, newest_mtime


def cleanup_empty_dirs(
    root: Path,
    candidate_dirs: Iterable[Path],
    ignore_patterns: tuple[str, ...] = (),
) -> int:
    """Remove empty directories from deepest to shallowest without removing `root`."""
    resolved_root = root.resolve()
    removed = 0
    seen: set[Path] = set()
    ordered = sorted(
        (d.resolve() for d in candidate_dirs),
        key=lambda p: len(p.parts),
        reverse=True,
    )
    for directory in ordered:
        if directory in seen or directory == resolved_root:
            continue
        seen.add(directory)
        if matches_ignore(directory, resolved_root, ignore_patterns):
            continue
        if not directory.is_dir():
            continue
        try:
            if not any(directory.iterdir()):
                directory.rmdir()
                removed += 1
        except OSError:
            continue
    return removed


def walk_workspace(
    root: Path,
    *,
    recursive: bool = True,
    include_hidden: bool = False,
    ignore_patterns: tuple[str, ...] = (),
    extra_ignore_files: Iterable[Path] = (),
) -> tuple[list[Path], int]:
    """Deterministically collect regular non-ignored files and traversed dir count."""
    resolved_root = root.resolve()
    protected_files = {p.resolve() for p in extra_ignore_files}
    files: list[Path] = []
    dir_count = 0

    if not recursive:
        with os.scandir(resolved_root) as entries:
            for entry in entries:
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                path = Path(entry.path).resolve()
                if path in protected_files:
                    continue
                if not include_hidden and is_hidden(path, resolved_root):
                    continue
                if matches_ignore(path, resolved_root, ignore_patterns):
                    continue
                files.append(path)
    else:
        for dirpath, dirnames, filenames in os.walk(resolved_root, topdown=True, followlinks=False):
            current_dir = Path(dirpath)
            kept_dirs: list[str] = []
            for dname in sorted(dirnames):
                dpath = current_dir / dname
                if dpath.is_symlink():
                    continue
                if not include_hidden and is_hidden(dpath, resolved_root):
                    continue
                if matches_ignore(dpath, resolved_root, ignore_patterns):
                    continue
                kept_dirs.append(dname)
                dir_count += 1
            dirnames[:] = kept_dirs

            for fname in sorted(filenames):
                fpath = (current_dir / fname).resolve()
                if fpath.is_symlink() or fpath in protected_files:
                    continue
                if not include_hidden and is_hidden(fpath, resolved_root):
                    continue
                if matches_ignore(fpath, resolved_root, ignore_patterns):
                    continue
                files.append(fpath)

    files.sort(key=lambda p: p.as_posix())
    return files, dir_count

