"""Stale developer build-artifact and cache detector and cleaner."""

from __future__ import annotations

import fnmatch
import os
import shutil
import time
from pathlib import Path

from tidyflow.journal import JournalManager
from tidyflow.models import ArtifactMatch, CleanConfig, CleanResult
from tidyflow.safety import PROTECTED_DIR_NAMES, directory_stats, file_age_days


def _matches_any(name: str, rel_posix: str, patterns: tuple[str, ...]) -> str | None:
    for pattern in patterns:
        if fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(rel_posix, pattern):
            return pattern
    return None


def find_stale_artifacts(
    root: Path,
    clean_config: CleanConfig,
    *,
    older_than_days: float | None = None,
    extra_patterns: tuple[str, ...] = (),
    now_ts: float | None = None,
) -> list[ArtifactMatch]:
    """Locate build directories and cache files matching cleanup criteria."""
    resolved_root = root.resolve()
    patterns = tuple(dict.fromkeys([*clean_config.patterns, *extra_patterns]))
    min_age = clean_config.older_than_days if older_than_days is None else older_than_days
    current_ts = time.time() if now_ts is None else now_ts

    matches: list[ArtifactMatch] = []

    for dirpath, dirnames, filenames in os.walk(resolved_root, topdown=True, followlinks=False):
        current_dir = Path(dirpath)
        kept_dirs: list[str] = []

        for dname in sorted(dirnames):
            if dname in PROTECTED_DIR_NAMES:
                continue
            dpath = current_dir / dname
            if dpath.is_symlink():
                continue
            rel_posix = dpath.relative_to(resolved_root).as_posix()
            if _matches_any(dname, rel_posix, clean_config.exclude):
                continue

            matched_pattern = _matches_any(dname, rel_posix, patterns)
            if matched_pattern is not None:
                size_bytes, file_count, newest_mtime = directory_stats(dpath)
                age_days = max(0.0, (current_ts - newest_mtime) / 86400.0)
                if age_days >= min_age:
                    matches.append(
                        ArtifactMatch(
                            path=dpath.resolve(),
                            kind=matched_pattern,
                            size_bytes=size_bytes,
                            file_count=file_count,
                            age_days=age_days,
                        )
                    )
                # Do not traverse inside a matched artifact directory.
                continue

            kept_dirs.append(dname)

        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            fpath = current_dir / fname
            if fpath.is_symlink():
                continue
            rel_posix = fpath.relative_to(resolved_root).as_posix()
            if _matches_any(fname, rel_posix, clean_config.exclude):
                continue
            matched_pattern = _matches_any(fname, rel_posix, patterns)
            if matched_pattern is None:
                continue
            try:
                size_bytes = fpath.stat().st_size
                age_days = file_age_days(fpath, now_ts=current_ts)
            except OSError:
                continue
            if age_days >= min_age:
                matches.append(
                    ArtifactMatch(
                        path=fpath.resolve(),
                        kind=matched_pattern,
                        size_bytes=size_bytes,
                        file_count=1,
                        age_days=age_days,
                    )
                )

    matches.sort(key=lambda m: (-m.size_bytes, m.path.as_posix()))
    return matches


def clean_workspace(
    root: Path,
    clean_config: CleanConfig,
    *,
    dry_run: bool = True,
    permanent: bool = False,
    older_than_days: float | None = None,
    extra_patterns: tuple[str, ...] = (),
    state_dir: Path | None = None,
) -> CleanResult:
    """Clean stale build artifacts by quarantining (undoable) or permanently deleting."""
    resolved_root = root.resolve()
    artifacts = find_stale_artifacts(
        resolved_root,
        clean_config,
        older_than_days=older_than_days,
        extra_patterns=extra_patterns,
    )
    total_bytes = sum(a.size_bytes for a in artifacts)

    result = CleanResult(
        root=resolved_root,
        dry_run=dry_run,
        permanent=permanent,
        transaction_id=None,
        artifacts=artifacts,
        total_bytes=total_bytes,
    )

    if dry_run or not artifacts:
        return result

    journal = None if permanent else JournalManager(resolved_root, state_dir=state_dir)
    tx = None if journal is None else journal.create_transaction("clean")

    for artifact in artifacts:
        try:
            if permanent:
                if artifact.path.is_dir():
                    shutil.rmtree(artifact.path)
                else:
                    artifact.path.unlink()
            else:
                assert journal is not None and tx is not None
                entry = journal.quarantine(artifact.path, tx.id, size_bytes=artifact.size_bytes)
                tx.entries.append(entry)
            result.cleaned_count += 1
        except OSError as exc:
            result.errors.append(f"Failed cleaning {artifact.path}: {exc}")

    if journal is not None and tx is not None and tx.entries:
        journal.commit_transaction(tx)
        result.transaction_id = tx.id

    return result
