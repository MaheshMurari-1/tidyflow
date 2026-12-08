"""Tests for workspace scanner, journal error guards, and live watcher logic."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from watchfiles import Change

from tidyflow.config import parse_config_dict
from tidyflow.journal import JournalManager
from tidyflow.organizer import organize_workspace
from tidyflow.scanner import scan_workspace
from tidyflow.watcher import filter_actionable_paths, process_watch_changes, watch_directory


def test_scan_workspace_summarizes_categories_dupes_and_artifacts(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text("print('hello world')\n", encoding="utf-8")
    (tmp_path / "copy1.txt").write_text("same-payload-here", encoding="utf-8")
    (tmp_path / "copy2.txt").write_text("same-payload-here", encoding="utf-8")
    cache = tmp_path / "__pycache__"
    cache.mkdir()
    (cache / "main.cpython-314.pyc").write_bytes(b"0" * 256)

    cfg = parse_config_dict({"version": 1, "rules": []})
    summary = scan_workspace(tmp_path, cfg, top_n=2)

    assert summary.total_files == 4
    assert summary.duplicate_groups_count == 1
    assert summary.duplicate_reclaimable_bytes == len("same-payload-here")
    assert summary.stale_artifacts_count == 1
    assert summary.stale_artifacts_bytes == 256
    assert len(summary.largest_files) == 2
    assert summary.largest_files[0][1] == 256
    categories = {c.category: c.file_count for c in summary.categories}
    assert categories["Code"] == 1
    assert categories["Documents"] == 2
    assert categories["Other"] == 1


def test_journal_undo_guards_against_double_undo_and_missing(tmp_path: Path) -> None:
    (tmp_path / "script.py").write_text("x = 1\n", encoding="utf-8")
    cfg = parse_config_dict(
        {
            "version": 1,
            "rules": [
                {
                    "name": "Py",
                    "destination": "Code",
                    "match": {"extensions": [".py"]},
                }
            ],
        }
    )
    res = organize_workspace(tmp_path, cfg, dry_run=False)
    assert res.transaction_id is not None

    jm = JournalManager(tmp_path)
    undo_res = jm.undo(res.transaction_id)
    assert undo_res.restored_count == 1

    with pytest.raises(ValueError, match="already undone"):
        jm.undo(res.transaction_id)
    with pytest.raises(KeyError, match="not found"):
        jm.undo("missing-tx-id")


def test_watcher_filters_deleted_ignored_and_cooldowns(tmp_path: Path) -> None:
    cfg = parse_config_dict(
        {
            "version": 1,
            "rules": [
                {
                    "name": "Docs",
                    "destination": "Docs",
                    "match": {"extensions": [".txt"]},
                }
            ],
        }
    )
    incoming = tmp_path / "note.txt"
    incoming.write_text("hello", encoding="utf-8")
    deleted = tmp_path / "gone.txt"
    ignored = tmp_path / ".tidyflow" / "journal.json"
    ignored.parent.mkdir()
    ignored.write_text("{}", encoding="utf-8")
    cfg_file = tmp_path / "tidyflow.yaml"
    cfg_file.write_text("version: 1\nrules: []\n", encoding="utf-8")

    cooldowns: dict[Path, float] = {}
    changes = {
        (Change.added, str(incoming)),
        (Change.deleted, str(deleted)),
        (Change.modified, str(ignored)),
        (Change.modified, str(cfg_file)),
    }

    actionable = filter_actionable_paths(
        changes,
        tmp_path,
        cfg,
        include_hidden=False,
        cooldowns=cooldowns,
    )
    assert actionable == [incoming.resolve()]

    result = process_watch_changes(
        changes,
        tmp_path,
        cfg,
        dry_run=False,
        cooldowns=cooldowns,
        cooldown_seconds=5.0,
    )
    assert result is not None
    assert result.moved_count == 1
    moved_dest = (tmp_path / "Docs" / "note.txt").resolve()
    assert moved_dest.is_file()
    assert moved_dest in cooldowns

    # Immediately firing an event for the destination must be suppressed by cooldown.
    follow_up = process_watch_changes(
        {(Change.added, str(moved_dest))},
        tmp_path,
        cfg,
        dry_run=False,
        cooldowns=cooldowns,
        cooldown_seconds=5.0,
    )
    assert follow_up is None


def test_watch_directory_stops_cleanly_on_event(tmp_path: Path) -> None:
    cfg_file = tmp_path / "tidyflow.yaml"
    cfg_file.write_text(
        "version: 1\nrules:\n  - name: Text\n    destination: Docs\n    match:\n      extensions: ['.txt']\n",
        encoding="utf-8",
    )
    stop_event = threading.Event()
    batches = []

    def _writer() -> None:
        time.sleep(0.25)
        (tmp_path / "incoming.txt").write_text("watch-me", encoding="utf-8")
        time.sleep(0.9)
        stop_event.set()

    thread = threading.Thread(target=_writer, daemon=True)
    thread.start()
    count = watch_directory(
        tmp_path,
        debounce_ms=150,
        stop_event=stop_event,
        on_batch=batches.append,
        max_batches=1,
    )
    thread.join(timeout=3.0)

    assert count == 1
    assert len(batches) == 1
    assert (tmp_path / "Docs" / "incoming.txt").is_file()
