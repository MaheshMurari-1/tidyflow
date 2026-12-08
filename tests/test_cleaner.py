"""Tests for stale build-artifact detection, age filtering, and quarantine/undo."""

from __future__ import annotations

import os
import time
from pathlib import Path

from tidyflow.cleaner import clean_workspace, find_stale_artifacts
from tidyflow.journal import JournalManager
from tidyflow.models import CleanConfig


def test_clean_ignores_git_and_respects_older_than_days(tmp_path: Path) -> None:
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    old_cache = tmp_path / "pkg" / "__pycache__"
    old_cache.mkdir(parents=True)
    old_pyc = old_cache / "mod.cpython-314.pyc"
    old_pyc.write_bytes(b"0" * 512)

    fresh_dist = tmp_path / "dist"
    fresh_dist.mkdir()
    fresh_file = fresh_dist / "pkg-0.1.0.whl"
    fresh_file.write_bytes(b"1" * 1024)

    now = time.time()
    old_ts = now - (10 * 86400)
    os.utime(old_pyc, (old_ts, old_ts))
    os.utime(old_cache, (old_ts, old_ts))

    cfg = CleanConfig(patterns=("__pycache__", "dist"), older_than_days=5.0)
    matches = find_stale_artifacts(tmp_path, cfg, now_ts=now)
    assert len(matches) == 1
    assert matches[0].path == old_cache.resolve()
    assert matches[0].size_bytes == 512


def test_clean_quarantine_and_undo_restores_directory(tmp_path: Path) -> None:
    nm = tmp_path / "web" / "node_modules"
    nm.mkdir(parents=True)
    dep = nm / "leftpad" / "index.js"
    dep.parent.mkdir()
    dep.write_text("module.exports = {};", encoding="utf-8")

    cfg = CleanConfig(patterns=("node_modules",), older_than_days=0.0)
    dry = clean_workspace(tmp_path, cfg, dry_run=True)
    assert len(dry.artifacts) == 1
    assert dep.exists()

    applied = clean_workspace(tmp_path, cfg, dry_run=False, permanent=False)
    assert applied.cleaned_count == 1
    assert applied.transaction_id is not None
    assert not nm.exists()

    undo_res = JournalManager(tmp_path).undo()
    assert undo_res.errors == []
    assert dep.is_file()


def test_clean_respects_exclude_and_no_double_count_nested(tmp_path: Path) -> None:
    nm = tmp_path / "node_modules"
    nested = nm / "pkg" / "dist"
    nested.mkdir(parents=True)
    (nested / "bundle.js").write_text("x", encoding="utf-8")

    excluded_build = tmp_path / "keep_build"
    excluded_build.mkdir()
    (excluded_build / "out.bin").write_bytes(b"abc")

    cfg = CleanConfig(
        patterns=("node_modules", "dist", "keep_build"),
        exclude=("keep_build",),
    )
    matches = find_stale_artifacts(tmp_path, cfg)
    assert [m.path for m in matches] == [nm.resolve()]
