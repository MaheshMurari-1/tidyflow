"""End-to-end Typer CLI tests using `CliRunner`."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from tidyflow import __version__
from tidyflow.cli import app

runner = CliRunner()


def test_cli_version_and_help() -> None:
    res = runner.invoke(app, ["--version"])
    assert res.exit_code == 0
    assert __version__ in res.stdout


def test_cli_init_validate_scan_organize_undo_flow(tmp_path: Path) -> None:
    # 1. init
    init_res = runner.invoke(app, ["init", str(tmp_path), "--preset", "developer"])
    assert init_res.exit_code == 0
    cfg_path = tmp_path / "tidyflow.yaml"
    assert cfg_path.is_file()

    # 2. rules validate & rules list
    val_res = runner.invoke(app, ["rules", "validate", str(cfg_path)])
    assert val_res.exit_code == 0
    assert "Valid configuration" in val_res.stdout

    list_res = runner.invoke(app, ["rules", "list", str(tmp_path)])
    assert list_res.exit_code == 0
    assert "Python & Scripts" in list_res.stdout

    # 3. populate files & cache
    (tmp_path / "helper.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    (tmp_path / "dup1.txt").write_text("hello-dup", encoding="utf-8")
    (tmp_path / "dup2.txt").write_text("hello-dup", encoding="utf-8")
    cache_dir = tmp_path / "__pycache__"
    cache_dir.mkdir()
    (cache_dir / "helper.cpython-314.pyc").write_bytes(b"compiled")

    # 4. scan --json
    scan_res = runner.invoke(app, ["scan", str(tmp_path), "--json"])
    assert scan_res.exit_code == 0
    scan_data = json.loads(scan_res.stdout)
    assert scan_data["duplicate_groups_count"] == 1
    assert scan_data["stale_artifacts_count"] == 1

    # 5. dedupe dry-run then --apply
    dedupe_dry = runner.invoke(app, ["dedupe", str(tmp_path), "--json"])
    assert dedupe_dry.exit_code == 0
    assert json.loads(dedupe_dry.stdout)["dry_run"] is True

    dedupe_apply = runner.invoke(app, ["dedupe", str(tmp_path), "--apply", "--keep", "first", "--json"])
    assert dedupe_apply.exit_code == 0
    dedupe_data = json.loads(dedupe_apply.stdout)
    assert dedupe_data["removed_count"] == 1
    assert (tmp_path / "dup1.txt").exists()
    assert not (tmp_path / "dup2.txt").exists()

    # 6. clean --apply
    clean_apply = runner.invoke(app, ["clean", str(tmp_path), "--apply", "--json"])
    assert clean_apply.exit_code == 0
    assert json.loads(clean_apply.stdout)["cleaned_count"] == 1
    assert not cache_dir.exists()

    # 7. organize --dry-run then organize
    org_dry = runner.invoke(app, ["organize", str(tmp_path), "--dry-run", "--json"])
    assert org_dry.exit_code == 0
    assert (tmp_path / "helper.py").exists()

    org_apply = runner.invoke(app, ["organize", str(tmp_path), "--json"])
    assert org_apply.exit_code == 0
    org_data = json.loads(org_apply.stdout)
    assert org_data["moved_count"] == 2
    assert (tmp_path / "Code" / "py" / "helper.py").is_file()
    assert (tmp_path / "Documents" / "txt" / "dup1.txt").is_file()

    # 8. history & undo
    hist_res = runner.invoke(app, ["history", str(tmp_path), "--json"])
    assert hist_res.exit_code == 0
    hist_data = json.loads(hist_res.stdout)
    assert len(hist_data) == 3

    undo_res = runner.invoke(app, ["undo", str(tmp_path), "--json"])
    assert undo_res.exit_code == 0
    assert json.loads(undo_res.stdout)["restored_count"] == 2
    assert (tmp_path / "helper.py").is_file()
    assert (tmp_path / "dup1.txt").is_file()


def test_cli_error_on_missing_dir(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist"
    res = runner.invoke(app, ["scan", str(missing)])
    assert res.exit_code == 1
