"""Tests for multi-stage SHA-256 duplicate detection and quarantine/undo."""

from __future__ import annotations

import os
import time
from pathlib import Path

from tidyflow.dedupe import dedupe_workspace, find_duplicates
from tidyflow.journal import JournalManager


def test_find_duplicates_handles_large_partial_hash_distinction(tmp_path: Path) -> None:
    # Two files share identical size and head/tail 64KB, differing only in the middle.
    head = b"A" * (70 * 1024)
    tail = b"Z" * (70 * 1024)
    f1 = tmp_path / "same_ends_1.bin"
    f2 = tmp_path / "same_ends_2.bin"
    f1.write_bytes(head + b"1111" + tail)
    f2.write_bytes(head + b"2222" + tail)

    # Exact duplicate pair
    d1 = tmp_path / "exact_a.bin"
    d2 = tmp_path / "sub" / "exact_b.bin"
    d2.parent.mkdir()
    payload = head + b"SAME" + tail
    d1.write_bytes(payload)
    d2.write_bytes(payload)

    groups = find_duplicates(tmp_path)
    assert len(groups) == 1
    assert {groups[0].keep, *groups[0].duplicates} == {d1.resolve(), d2.resolve()}


def test_dedupe_keep_strategies(tmp_path: Path) -> None:
    older = tmp_path / "z_older.txt"
    newer = tmp_path / "a_longer_name_newer.txt"
    older.write_text("identical-content", encoding="utf-8")
    newer.write_text("identical-content", encoding="utf-8")

    now = time.time()
    os.utime(older, (now - 1000, now - 1000))
    os.utime(newer, (now, now))

    assert find_duplicates(tmp_path, keep="oldest")[0].keep == older.resolve()
    assert find_duplicates(tmp_path, keep="newest")[0].keep == newer.resolve()
    assert find_duplicates(tmp_path, keep="shortest")[0].keep == older.resolve()
    assert find_duplicates(tmp_path, keep="first")[0].keep == newer.resolve()


def test_dedupe_quarantine_and_undo(tmp_path: Path) -> None:
    orig = tmp_path / "a.txt"
    dupe = tmp_path / "b.txt"
    orig.write_text("duplicate-data", encoding="utf-8")
    dupe.write_text("duplicate-data", encoding="utf-8")

    now = time.time()
    os.utime(orig, (now - 500, now - 500))
    os.utime(dupe, (now, now))

    dry = dedupe_workspace(tmp_path, dry_run=True)
    assert dry.total_duplicate_files == 1
    assert dupe.exists()

    applied = dedupe_workspace(tmp_path, dry_run=False, permanent=False)
    assert applied.removed_count == 1
    assert applied.transaction_id is not None
    assert orig.exists()
    assert not dupe.exists()

    undo_res = JournalManager(tmp_path).undo()
    assert undo_res.errors == []
    assert dupe.is_file()
    assert dupe.read_text(encoding="utf-8") == "duplicate-data"


def test_dedupe_permanent_delete(tmp_path: Path) -> None:
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("same", encoding="utf-8")
    b.write_text("same", encoding="utf-8")

    res = dedupe_workspace(tmp_path, dry_run=False, permanent=True, keep="first")
    assert res.removed_count == 1
    assert res.transaction_id is None
    assert a.exists() and not b.exists()
