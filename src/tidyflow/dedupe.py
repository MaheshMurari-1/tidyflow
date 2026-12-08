"""Multi-stage SHA-256 duplicate file finder and safe quarantine cleaner."""

from __future__ import annotations

import hashlib
import os
from collections import defaultdict
from pathlib import Path

from tidyflow.journal import JournalManager
from tidyflow.models import DedupeResult, DuplicateGroup, KeepStrategy
from tidyflow.safety import walk_workspace

_PARTIAL_CHUNK_BYTES = 64 * 1024
_STREAM_CHUNK_BYTES = 1024 * 1024


def _partial_digest(path: Path, size: int) -> str:
    """Hash size + head/tail 64 KiB blocks to eliminate non-matches cheaply."""
    hasher = hashlib.sha256()
    hasher.update(size.to_bytes(8, "big"))
    with path.open("rb") as handle:
        head = handle.read(_PARTIAL_CHUNK_BYTES)
        hasher.update(head)
        if size > _PARTIAL_CHUNK_BYTES * 2:
            handle.seek(-_PARTIAL_CHUNK_BYTES, os.SEEK_END)
            hasher.update(handle.read(_PARTIAL_CHUNK_BYTES))
        elif size > _PARTIAL_CHUNK_BYTES:
            handle.seek(_PARTIAL_CHUNK_BYTES)
            hasher.update(handle.read())
    return hasher.hexdigest()


def _full_sha256(path: Path) -> str:
    """Compute the full SHA-256 hex digest of `path`."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_STREAM_CHUNK_BYTES):
            hasher.update(chunk)
    return hasher.hexdigest()


def pick_keeper(paths: list[Path], strategy: KeepStrategy) -> tuple[Path, list[Path]]:
    """Select one canonical file to preserve and mark the rest as duplicates."""
    if len(paths) < 2:
        raise ValueError("Duplicate group requires at least two files.")

    def _mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0

    if strategy == "oldest":
        ordered = sorted(paths, key=lambda p: (_mtime(p), p.as_posix()))
    elif strategy == "newest":
        ordered = sorted(paths, key=lambda p: (-_mtime(p), p.as_posix()))
    elif strategy == "shortest":
        ordered = sorted(paths, key=lambda p: (len(str(p)), p.as_posix()))
    elif strategy == "first":
        ordered = sorted(paths, key=lambda p: p.as_posix())
    else:
        raise ValueError(f"Unknown keep strategy: {strategy!r}")

    return ordered[0], ordered[1:]


def find_duplicates(
    root: Path,
    *,
    min_size: int = 1,
    include_hidden: bool = False,
    ignore_patterns: tuple[str, ...] = (),
    keep: KeepStrategy = "oldest",
) -> list[DuplicateGroup]:
    """Discover exact byte-identical duplicate file groups inside `root`."""
    resolved_root = root.resolve()
    by_size: dict[int, list[Path]] = defaultdict(list)

    files, _ = walk_workspace(
        resolved_root,
        recursive=True,
        include_hidden=include_hidden,
        ignore_patterns=ignore_patterns,
    )
    for fpath in files:
        try:
            size = fpath.stat().st_size
        except OSError:
            continue
        if size >= min_size:
            by_size[size].append(fpath)

    groups: list[DuplicateGroup] = []
    for size, size_candidates in by_size.items():
        if len(size_candidates) < 2:
            continue

        by_partial: dict[str, list[Path]] = defaultdict(list)
        for path in size_candidates:
            try:
                digest = _partial_digest(path, size)
            except OSError:
                continue
            by_partial[digest].append(path)

        for partial_candidates in by_partial.values():
            if len(partial_candidates) < 2:
                continue
            by_full: dict[str, list[Path]] = defaultdict(list)
            for path in partial_candidates:
                try:
                    full_digest = _full_sha256(path)
                except OSError:
                    continue
                by_full[full_digest].append(path)

            for full_digest, identical in by_full.items():
                if len(identical) < 2:
                    continue
                keeper, dupes = pick_keeper(identical, keep)
                groups.append(
                    DuplicateGroup(
                        sha256=full_digest,
                        size_bytes=size,
                        keep=keeper,
                        duplicates=dupes,
                        reclaimable_bytes=size * len(dupes),
                    )
                )

    groups.sort(key=lambda g: (-g.reclaimable_bytes, g.sha256))
    return groups


def dedupe_workspace(
    root: Path,
    *,
    dry_run: bool = True,
    permanent: bool = False,
    min_size: int = 1,
    include_hidden: bool = False,
    ignore_patterns: tuple[str, ...] = (),
    keep: KeepStrategy = "oldest",
    state_dir: Path | None = None,
) -> DedupeResult:
    """Find and optionally remove or quarantine duplicate files in `root`."""
    resolved_root = root.resolve()
    groups = find_duplicates(
        resolved_root,
        min_size=min_size,
        include_hidden=include_hidden,
        ignore_patterns=ignore_patterns,
        keep=keep,
    )

    total_dupes = sum(len(g.duplicates) for g in groups)
    reclaimable = sum(g.reclaimable_bytes for g in groups)

    result = DedupeResult(
        root=resolved_root,
        dry_run=dry_run,
        permanent=permanent,
        transaction_id=None,
        groups=groups,
        total_duplicate_files=total_dupes,
        reclaimable_bytes=reclaimable,
    )

    if dry_run or not groups:
        return result

    journal = None if permanent else JournalManager(resolved_root, state_dir=state_dir)
    tx = None if journal is None else journal.create_transaction("dedupe")

    for group in groups:
        for dup in group.duplicates:
            try:
                if permanent:
                    dup.unlink()
                else:
                    assert journal is not None and tx is not None
                    entry = journal.quarantine(dup, tx.id, size_bytes=group.size_bytes)
                    tx.entries.append(entry)
                result.removed_count += 1
            except OSError as exc:
                result.errors.append(f"Failed removing duplicate {dup}: {exc}")

    if journal is not None and tx is not None and tx.entries:
        journal.commit_transaction(tx)
        result.transaction_id = tx.id

    return result
