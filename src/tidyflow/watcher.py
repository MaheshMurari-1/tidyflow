"""Real-time workspace file watcher powered by `watchfiles` with loop protection."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

from watchfiles import Change, watch

from tidyflow.config import CONFIG_FILENAMES, load_config
from tidyflow.models import CollisionPolicy, OrganizeResult, TidyConfig
from tidyflow.organizer import organize_workspace
from tidyflow.safety import is_hidden, matches_ignore


def filter_actionable_paths(
    changes: set[tuple[Change, str]],
    root: Path,
    config: TidyConfig,
    *,
    include_hidden: bool,
    cooldowns: dict[Path, float],
    cooldown_seconds: float = 2.0,
    now: float | None = None,
) -> list[Path]:
    """Filter watchfiles events down to fresh, non-ignored files eligible for organization."""
    resolved_root = root.resolve()
    current_ts = time.monotonic() if now is None else now

    expired = [p for p, ts in cooldowns.items() if current_ts - ts > cooldown_seconds]
    for p in expired:
        cooldowns.pop(p, None)

    protected_names = set(CONFIG_FILENAMES)
    actionable: list[Path] = []
    for change, raw_path in changes:
        if change == Change.deleted:
            continue
        candidate = Path(raw_path).resolve()
        if candidate.name in protected_names:
            continue
        if candidate in cooldowns:
            continue
        if not candidate.is_file() or candidate.is_symlink():
            continue
        if not include_hidden and is_hidden(candidate, resolved_root):
            continue
        if matches_ignore(candidate, resolved_root, config.ignore):
            continue
        actionable.append(candidate)

    actionable.sort(key=lambda p: p.as_posix())
    return actionable


def process_watch_changes(
    changes: set[tuple[Change, str]],
    root: Path,
    config: TidyConfig,
    *,
    dry_run: bool = False,
    recursive: bool | None = None,
    include_hidden: bool | None = None,
    collision: CollisionPolicy | None = None,
    active_config: Path | None = None,
    cooldowns: dict[Path, float] | None = None,
    cooldown_seconds: float = 2.0,
) -> OrganizeResult | None:
    """Process one batch of filesystem changes if any actionable files are present."""
    use_hidden = config.include_hidden if include_hidden is None else include_hidden
    active_cooldowns = cooldowns if cooldowns is not None else {}

    actionable = filter_actionable_paths(
        changes,
        root,
        config,
        include_hidden=use_hidden,
        cooldowns=active_cooldowns,
        cooldown_seconds=cooldown_seconds,
    )
    if not actionable:
        return None

    result = organize_workspace(
        root,
        config,
        dry_run=dry_run,
        recursive=recursive,
        include_hidden=use_hidden,
        collision=collision,
        active_config=active_config,
    )
    now = time.monotonic()
    for move in result.planned:
        if not move.skipped:
            active_cooldowns[move.destination.resolve()] = now
    return result


def watch_directory(
    root: Path,
    *,
    config_path: Path | None = None,
    dry_run: bool = False,
    recursive: bool | None = None,
    include_hidden: bool | None = None,
    collision: CollisionPolicy | None = None,
    debounce_ms: int = 600,
    stop_event: threading.Event | None = None,
    on_batch: Callable[[OrganizeResult], None] | None = None,
    max_batches: int | None = None,
) -> int:
    """Watch `root` continuously and run organization rules on incoming changes."""
    resolved_root = root.resolve()
    cfg = load_config(config_path=config_path, root=resolved_root)
    use_recursive = cfg.recursive if recursive is None else recursive
    cooldowns: dict[Path, float] = {}
    handled_batches = 0

    for changes in watch(
        resolved_root,
        debounce=debounce_ms,
        recursive=use_recursive,
        stop_event=stop_event,
        yield_on_timeout=False,
    ):
        # Reload config on each batch if present so rule edits take effect live.
        cfg = load_config(config_path=config_path, root=resolved_root)
        result = process_watch_changes(
            changes,
            resolved_root,
            cfg,
            dry_run=dry_run,
            recursive=use_recursive,
            include_hidden=include_hidden,
            collision=collision,
            active_config=config_path,
            cooldowns=cooldowns,
        )
        if result is not None and (result.planned or result.errors):
            handled_batches += 1
            if on_batch is not None:
                on_batch(result)
            if max_batches is not None and handled_batches >= max_batches:
                break
        if stop_event is not None and stop_event.is_set():
            break

    return handled_batches
