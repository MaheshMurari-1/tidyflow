"""Tests for YAML configuration loading, validation, presets, and rule matching."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from tidyflow.config import (
    ConfigError,
    available_presets,
    load_config,
    parse_config_dict,
    render_destination,
    render_preset_yaml,
    rule_matches_file,
    validate_config_file,
)
from tidyflow.safety import parse_size


def test_presets_render_and_parse_cleanly() -> None:
    for preset in available_presets():
        text = render_preset_yaml(preset)
        cfg = parse_config_dict(load_config_from_text(text))
        assert cfg.version == 1
        assert len(cfg.rules) >= 2


def load_config_from_text(text: str) -> dict:
    import yaml

    return yaml.safe_load(text)


def test_unknown_preset_raises() -> None:
    with pytest.raises(ConfigError, match="Unknown preset"):
        render_preset_yaml("nonexistent")


def test_invalid_template_variable_rejected() -> None:
    raw = {
        "version": 1,
        "rules": [
            {
                "name": "BadRule",
                "destination": "Out/{unknown_var}",
                "match": {"extensions": [".txt"]},
            }
        ],
    }
    with pytest.raises(ConfigError, match="unknown template variable"):
        parse_config_dict(raw)


def test_absolute_destination_rejected() -> None:
    raw = {
        "version": 1,
        "rules": [
            {
                "name": "AbsRule",
                "destination": str(Path("/tmp/somewhere").resolve()),
                "match": {"extensions": [".txt"]},
            }
        ],
    }
    with pytest.raises(ConfigError, match="must be relative"):
        parse_config_dict(raw)


def test_invalid_regex_rejected() -> None:
    raw = {
        "version": 1,
        "rules": [
            {
                "name": "BadRegex",
                "destination": "Out",
                "match": {"regex": "[unclosed"},
            }
        ],
    }
    with pytest.raises(ConfigError, match="invalid regex"):
        parse_config_dict(raw)


def test_rule_matching_combines_ext_glob_size_and_age(tmp_path: Path) -> None:
    cfg = parse_config_dict(
        {
            "version": 1,
            "rules": [
                {
                    "name": "Old Big Logs",
                    "destination": "Logs/{year}",
                    "match": {
                        "extensions": ["log"],
                        "glob": "app-*.log",
                        "min_size": "1KB",
                        "min_age_days": 5,
                    },
                }
            ],
        }
    )
    rule = cfg.rules[0]
    target = tmp_path / "app-prod.log"
    target.write_bytes(b"x" * 2048)

    now = time.time()
    old_mtime = now - (10 * 86400)
    os.utime(target, (old_mtime, old_mtime))

    assert rule_matches_file(rule, target, tmp_path, now_ts=now) is True

    # Too recent
    os.utime(target, (now, now))
    assert rule_matches_file(rule, target, tmp_path, now_ts=now) is False

    # Wrong glob
    other = tmp_path / "other.log"
    other.write_bytes(b"x" * 2048)
    os.utime(other, (old_mtime, old_mtime))
    assert rule_matches_file(rule, other, tmp_path, now_ts=now) is False


def test_render_destination_blocks_path_traversal(tmp_path: Path) -> None:
    sample = tmp_path / "notes.txt"
    sample.write_text("hello", encoding="utf-8")

    with pytest.raises(ValueError, match="escapes workspace root"):
        render_destination("../../escape", sample, tmp_path, "Escape")


def test_load_config_discovers_workspace_yaml(tmp_path: Path) -> None:
    cfg_file = tmp_path / "tidyflow.yaml"
    cfg_file.write_text(render_preset_yaml("minimal"), encoding="utf-8")
    loaded, warnings = validate_config_file(cfg_file)
    assert len(loaded.rules) == 2
    assert warnings == []

    auto_loaded = load_config(root=tmp_path)
    assert len(auto_loaded.rules) == 2


def test_parse_size_units() -> None:
    assert parse_size(128) == 128
    assert parse_size("2KB") == 2048
    assert parse_size("1.5 MB") == int(1.5 * 1024 * 1024)
    with pytest.raises(ValueError):
        parse_size("-10B")
