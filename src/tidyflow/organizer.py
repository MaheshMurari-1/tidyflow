"""Rule-based workspace file organizer with collision safety and transaction logging."""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Iterable

from tidyflow.config import CONFIG_FILENAMES, render_destination, rule_matches_file
from tidyflow.journal import JournalManager
from tidyflow.models import CollisionPolicy, OrganizeResult, PlannedMove, TidyConfig
from tidyflow.safety import cleanup_empty_dirs, safe_stat_size, walk_workspace


def _resolve_planned_destination(
    dest: Path,
    policy: CollisionPolicy,
    reserved: set[Path],
) -> tuple[Path | None, str | None]:
    """Resolve destination collisions against both disk state and in-batch targets."""
    resolved_dest = dest.resolve()
    exists = resolved_dest.exists() or resolved_dest in reserved
    if not exists:
        reserved.add(resolved_dest)
        return resolved_dest, None
    if policy == "skip":
        return None, "destination already exists"
    if policy == "overwrite":
        reserved.add(resolved_dest)
        return resolved_dest, None
    if policy == "rename":
        stem = dest.stem
        suffix = dest.suffix
        parent = dest.parent
        for idx in range(1, 10_000):
            candidate = (parent / f"{stem}_{idx}{suffix}").resolve()
            if not candidate.exists() and candidate not in reserved:
                reserved.add(candidate)
                return candidate, None
        return None, "exhausted unique rename suffixes"
    raise ValueError(f"Unsupported collision policy: {policy!r}")


def iter_candidate_files(
    root: Path,
    config: TidyConfig,
    *,
    recursive: bool,
    include_hidden: bool,
    extra_ignore: Iterable[Path] = (),
) -> list[Path]:
    """Collect regular non-ignored files in `root` deterministically."""
    resolved_root = root.resolve()
    protected_files = [p.resolve() for p in extra_ignore]
    for cfg_name in CONFIG_FILENAMES:
        protected_files.append((resolved_root / cfg_name).resolve())

    files, _ = walk_workspace(
        resolved_root,
        recursive=recursive,
        include_hidden=include_hidden,
        ignore_patterns=config.ignore,
        extra_ignore_files=protected_files,
    )
    return files


def plan_organization(
    root: Path,
    config: TidyConfig,
    *,
    recursive: bool | None = None,
    include_hidden: bool | None = None,
    collision: CollisionPolicy | None = None,
    active_config: Path | None = None,
    now_ts: float | None = None,
) -> list[PlannedMove]:
    """Build a deterministic execution plan without modifying the filesystem."""
    resolved_root = root.resolve()
    use_recursive = config.recursive if recursive is None else recursive
    use_hidden = config.include_hidden if include_hidden is None else include_hidden
    use_collision = config.collision if collision is None else collision
    current_ts = time.time() if now_ts is None else now_ts

    extra_ignore = [active_config] if active_config is not None else []
    files = iter_candidate_files(
        resolved_root,
        config,
        recursive=use_recursive,
        include_hidden=use_hidden,
        extra_ignore=extra_ignore,
    )

    reserved: set[Path] = set()
    planned: list[PlannedMove] = []

    for src in files:
        matched_rule = None
        for rule in config.rules:
            if rule_matches_file(rule, src, resolved_root, now_ts=current_ts):
                matched_rule = rule
                break
        if matched_rule is None:
            continue

        raw_dest = render_destination(
            matched_rule.destination,
            src,
            resolved_root,
            matched_rule.name,
        )
        size_bytes = safe_stat_size(src)

        if raw_dest.resolve() == src.resolve():
            planned.append(
                PlannedMove(
                    source=src,
                    destination=raw_dest,
                    rule_name=matched_rule.name,
                    size_bytes=size_bytes,
                    skipped=True,
                    skip_reason="already in target location",
                )
            )
            continue

        final_dest, skip_reason = _resolve_planned_destination(
            raw_dest, use_collision, reserved
        )
        if final_dest is None:
            planned.append(
                PlannedMove(
                    source=src,
                    destination=raw_dest,
                    rule_name=matched_rule.name,
                    size_bytes=size_bytes,
                    skipped=True,
                    skip_reason=skip_reason,
                )
            )
            continue

        planned.append(
            PlannedMove(
                source=src,
                destination=final_dest,
                rule_name=matched_rule.name,
                size_bytes=size_bytes,
            )
        )

    return planned


def organize_workspace(
    root: Path,
    config: TidyConfig,
    *,
    dry_run: bool = False,
    recursive: bool | None = None,
    include_hidden: bool | None = None,
    collision: CollisionPolicy | None = None,
    prune_empty_dirs: bool = False,
    active_config: Path | None = None,
    state_dir: Path | None = None,
) -> OrganizeResult:
    """Organize files in `root` according to `config` rules."""
    resolved_root = root.resolve()
    planned = plan_organization(
        resolved_root,
        config,
        recursive=recursive,
        include_hidden=include_hidden,
        collision=collision,
        active_config=active_config,
    )

    result = OrganizeResult(
        root=resolved_root,
        dry_run=dry_run,
        transaction_id=None,
        planned=planned,
        skipped_count=sum(1 for item in planned if item.skipped),
    )

    if dry_run:
        return result

    journal = JournalManager(resolved_root, state_dir=state_dir)
    tx = journal.create_transaction("organize")
    source_parents: list[Path] = []

    for item in planned:
        if item.skipped:
            continue
        try:
            item.destination.parent.mkdir(parents=True, exist_ok=True)
            source_parents.append(item.source.parent)
            shutil.move(str(item.source), str(item.destination))
            tx.entries.append(
                journal.make_move_entry(
                    item.source,
                    item.destination,
                    size_bytes=item.size_bytes,
                )
            )
            result.moved_count += 1
            result.bytes_moved += item.size_bytes
        except OSError as exc:
            result.errors.append(f"Failed moving {item.source} -> {item.destination}: {exc}")

    if tx.entries:
        journal.commit_transaction(tx)
        result.transaction_id = tx.id

    if prune_empty_dirs and source_parents:
        cleanup_empty_dirs(resolved_root, source_parents, config.ignore)

    return result
