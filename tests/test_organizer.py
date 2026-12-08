"""Tests for rule-based workspace organization, collision handling, and undo."""

from __future__ import annotations

from pathlib import Path

from tidyflow.config import parse_config_dict, render_preset_yaml
from tidyflow.journal import JournalManager
from tidyflow.organizer import organize_workspace


def _make_cfg(collision: str = "rename", recursive: bool = False):
    return parse_config_dict(
        {
            "version": 1,
            "collision": collision,
            "recursive": recursive,
            "rules": [
                {
                    "name": "Python",
                    "destination": "Code/py",
                    "priority": 10,
                    "match": {"extensions": [".py"]},
                },
                {
                    "name": "Docs",
                    "destination": "Docs",
                    "priority": 20,
                    "match": {"extensions": [".md", ".txt"]},
                },
            ],
        }
    )


def test_organize_dry_run_makes_no_changes(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("# Notes\n", encoding="utf-8")

    result = organize_workspace(tmp_path, _make_cfg(), dry_run=True)
    assert result.dry_run is True
    assert result.transaction_id is None
    assert result.moved_count == 0
    assert len(result.planned) == 2
    assert (tmp_path / "app.py").exists()
    assert not (tmp_path / "Code" / "py" / "app.py").exists()


def test_organize_apply_and_undo_roundtrip(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("# Notes\n", encoding="utf-8")
    (tmp_path / "tidyflow.yaml").write_text(render_preset_yaml("developer"), encoding="utf-8")

    result = organize_workspace(tmp_path, _make_cfg(), dry_run=False)
    assert result.moved_count == 2
    assert result.transaction_id is not None
    assert (tmp_path / "Code" / "py" / "app.py").is_file()
    assert (tmp_path / "Docs" / "notes.md").is_file()
    # Config file must never be relocated.
    assert (tmp_path / "tidyflow.yaml").is_file()

    undo_res = JournalManager(tmp_path).undo()
    assert undo_res.errors == []
    assert undo_res.restored_count == 2
    assert (tmp_path / "app.py").is_file()
    assert (tmp_path / "notes.md").is_file()
    assert not (tmp_path / "Code" / "py" / "app.py").exists()


def test_organize_in_batch_and_existing_collision_rename(tmp_path: Path) -> None:
    (tmp_path / "Docs").mkdir()
    (tmp_path / "Docs" / "readme.txt").write_text("existing", encoding="utf-8")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "readme.txt").write_text("from-a", encoding="utf-8")
    (tmp_path / "b" / "readme.txt").write_text("from-b", encoding="utf-8")

    res = organize_workspace(
        tmp_path,
        _make_cfg(collision="rename", recursive=True),
        dry_run=False,
        prune_empty_dirs=True,
    )
    assert res.moved_count == 2
    assert (tmp_path / "Docs" / "readme.txt").read_text(encoding="utf-8") == "existing"
    assert (tmp_path / "Docs" / "readme_1.txt").read_text(encoding="utf-8") == "from-a"
    assert (tmp_path / "Docs" / "readme_2.txt").read_text(encoding="utf-8") == "from-b"
    assert not (tmp_path / "a").exists()
    assert not (tmp_path / "b").exists()


def test_organize_collision_skip_preserves_source(tmp_path: Path) -> None:
    (tmp_path / "Docs").mkdir()
    (tmp_path / "Docs" / "todo.txt").write_text("old", encoding="utf-8")
    (tmp_path / "todo.txt").write_text("new", encoding="utf-8")

    res = organize_workspace(tmp_path, _make_cfg(collision="skip"), dry_run=False)
    assert res.moved_count == 0
    assert res.skipped_count == 1
    assert (tmp_path / "todo.txt").read_text(encoding="utf-8") == "new"
    assert (tmp_path / "Docs" / "todo.txt").read_text(encoding="utf-8") == "old"
