"""Declarative YAML configuration loader, validator, presets, and rule matcher."""

from __future__ import annotations

import datetime as dt
import fnmatch
import re
import time
from pathlib import Path
from typing import Any

import yaml

from tidyflow.models import (
    DEFAULT_ARTIFACT_PATTERNS,
    DEFAULT_IGNORE_PATTERNS,
    CleanConfig,
    CollisionPolicy,
    MatchCondition,
    Rule,
    TidyConfig,
)
from tidyflow.safety import ensure_within_root, file_age_days, parse_size

CONFIG_FILENAMES: tuple[str, ...] = ("tidyflow.yaml", "tidyflow.yml")
VALID_COLLISION_POLICIES: tuple[CollisionPolicy, ...] = ("rename", "skip", "overwrite")

_TEMPLATE_FIELDS: frozenset[str] = frozenset(
    {"ext", "ext_no_dot", "name", "stem", "year", "month", "day", "rule"}
)


class ConfigError(ValueError):
    """Raised when a TidyFlow YAML configuration file is missing or malformed."""


PRESET_DATA: dict[str, dict[str, Any]] = {
    "developer": {
        "version": 1,
        "recursive": False,
        "include_hidden": False,
        "collision": "rename",
        "ignore": list(DEFAULT_IGNORE_PATTERNS),
        "clean": {
            "older_than_days": 0,
            "patterns": list(DEFAULT_ARTIFACT_PATTERNS),
            "exclude": [],
        },
        "rules": [
            {
                "name": "Python & Scripts",
                "destination": "Code/{ext_no_dot}",
                "priority": 10,
                "match": {"extensions": [".py", ".sh", ".ps1", ".bat", ".rb", ".lua"]},
            },
            {
                "name": "Web & Systems Code",
                "destination": "Code/{ext_no_dot}",
                "priority": 20,
                "match": {
                    "extensions": [
                        ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java",
                        ".c", ".cpp", ".h", ".hpp", ".cs", ".html", ".css", ".sql",
                    ]
                },
            },
            {
                "name": "Config & Structured Data",
                "destination": "Data/{ext_no_dot}",
                "priority": 30,
                "match": {
                    "extensions": [
                        ".json", ".yaml", ".yml", ".toml", ".ini", ".csv", ".tsv", ".xml", ".parquet"
                    ]
                },
            },
            {
                "name": "Documents & Notes",
                "destination": "Documents/{ext_no_dot}",
                "priority": 40,
                "match": {"extensions": [".pdf", ".md", ".txt", ".docx", ".doc", ".pptx", ".xlsx"]},
            },
            {
                "name": "Images & Design",
                "destination": "Media/Images",
                "priority": 50,
                "match": {"extensions": [".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ico"]},
            },
            {
                "name": "Archives & Bundles",
                "destination": "Archives",
                "priority": 60,
                "match": {"extensions": [".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar", ".whl"]},
            },
            {
                "name": "Installers & Binaries",
                "destination": "Installers",
                "priority": 70,
                "match": {"extensions": [".exe", ".msi", ".dmg", ".pkg", ".deb", ".rpm", ".appimage"]},
            },
            {
                "name": "Logs",
                "destination": "Logs/{year}-{month}",
                "priority": 80,
                "match": {"extensions": [".log"]},
            },
        ],
    },
    "downloads": {
        "version": 1,
        "recursive": False,
        "include_hidden": False,
        "collision": "rename",
        "ignore": list(DEFAULT_IGNORE_PATTERNS),
        "clean": {
            "older_than_days": 14,
            "patterns": list(DEFAULT_ARTIFACT_PATTERNS),
            "exclude": [],
        },
        "rules": [
            {
                "name": "Documents",
                "destination": "Documents/{year}",
                "priority": 10,
                "match": {"extensions": [".pdf", ".docx", ".doc", ".txt", ".md", ".rtf"]},
            },
            {
                "name": "Spreadsheets & Data",
                "destination": "Data",
                "priority": 20,
                "match": {"extensions": [".csv", ".xlsx", ".xls", ".json", ".yaml", ".yml"]},
            },
            {
                "name": "Images",
                "destination": "Images/{year}-{month}",
                "priority": 30,
                "match": {"extensions": [".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"]},
            },
            {
                "name": "Audio & Video",
                "destination": "Media",
                "priority": 40,
                "match": {"extensions": [".mp4", ".mov", ".mkv", ".mp3", ".wav", ".flac"]},
            },
            {
                "name": "Archives",
                "destination": "Archives",
                "priority": 50,
                "match": {"extensions": [".zip", ".tar", ".gz", ".7z", ".rar"]},
            },
            {
                "name": "Installers",
                "destination": "Installers",
                "priority": 60,
                "match": {"extensions": [".exe", ".msi", ".dmg", ".deb", ".iso"]},
            },
        ],
    },
    "media": {
        "version": 1,
        "recursive": True,
        "include_hidden": False,
        "collision": "rename",
        "ignore": list(DEFAULT_IGNORE_PATTERNS),
        "clean": {"older_than_days": 0, "patterns": [], "exclude": []},
        "rules": [
            {
                "name": "Photos",
                "destination": "Photos/{year}/{month}",
                "priority": 10,
                "match": {"extensions": [".jpg", ".jpeg", ".png", ".heic", ".raw", ".dng", ".webp"]},
            },
            {
                "name": "Videos",
                "destination": "Videos/{year}/{month}",
                "priority": 20,
                "match": {"extensions": [".mp4", ".mov", ".avi", ".mkv", ".webm"]},
            },
            {
                "name": "Audio",
                "destination": "Audio",
                "priority": 30,
                "match": {"extensions": [".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a"]},
            },
            {
                "name": "Vectors & Design",
                "destination": "Design",
                "priority": 40,
                "match": {"extensions": [".svg", ".fig", ".psd", ".ai"]},
            },
        ],
    },
    "minimal": {
        "version": 1,
        "recursive": False,
        "include_hidden": False,
        "collision": "rename",
        "ignore": list(DEFAULT_IGNORE_PATTERNS),
        "clean": {
            "older_than_days": 7,
            "patterns": ["__pycache__", ".pytest_cache", "node_modules", "dist", "build"],
            "exclude": [],
        },
        "rules": [
            {
                "name": "Documents",
                "destination": "Documents",
                "priority": 10,
                "match": {"extensions": [".pdf", ".md", ".txt"]},
            },
            {
                "name": "Archives",
                "destination": "Archives",
                "priority": 20,
                "match": {"extensions": [".zip", ".tar", ".gz"]},
            },
        ],
    },
}


def available_presets() -> tuple[str, ...]:
    """Return available configuration preset names."""
    return tuple(PRESET_DATA.keys())


def render_preset_yaml(preset: str = "developer") -> str:
    """Render a commented YAML configuration string for the chosen preset."""
    if preset not in PRESET_DATA:
        valid = ", ".join(available_presets())
        raise ConfigError(f"Unknown preset {preset!r}. Expected one of: {valid}")
    header = (
        "# TidyFlow workspace automation configuration\n"
        "# Docs: https://github.com/MaheshMurari-1/tidyflow (run `tidyflow rules validate` to verify changes)\n"
    )
    body = yaml.safe_dump(PRESET_DATA[preset], sort_keys=False, allow_unicode=False)
    return header + body


def discover_config_path(root: Path) -> Path | None:
    """Return the first `tidyflow.yaml` / `tidyflow.yml` inside `root`, if any."""
    for name in CONFIG_FILENAMES:
        candidate = root / name
        if candidate.is_file():
            return candidate
    return None


def _normalize_extensions(raw: Any, rule_name: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError(f"Rule {rule_name!r}: 'extensions' must be a list.")
    normalized: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"Rule {rule_name!r}: invalid extension entry {item!r}.")
        ext = item.strip().lower()
        if not ext.startswith("."):
            ext = f".{ext}"
        normalized.append(ext)
    return tuple(normalized)


def _parse_match(raw: Any, rule_name: str) -> MatchCondition:
    if not isinstance(raw, dict) or not raw:
        raise ConfigError(f"Rule {rule_name!r}: 'match' must be a non-empty mapping.")
    extensions = _normalize_extensions(raw.get("extensions"), rule_name)
    glob_pat = raw.get("glob")
    if glob_pat is not None and not isinstance(glob_pat, str):
        raise ConfigError(f"Rule {rule_name!r}: 'glob' must be a string.")
    regex_pat = raw.get("regex")
    if regex_pat is not None:
        if not isinstance(regex_pat, str):
            raise ConfigError(f"Rule {rule_name!r}: 'regex' must be a string.")
        try:
            re.compile(regex_pat)
        except re.error as exc:
            raise ConfigError(f"Rule {rule_name!r}: invalid regex {regex_pat!r}: {exc}") from exc

    min_size = parse_size(raw["min_size"]) if raw.get("min_size") is not None else None
    max_size = parse_size(raw["max_size"]) if raw.get("max_size") is not None else None
    if min_size is not None and max_size is not None and min_size > max_size:
        raise ConfigError(f"Rule {rule_name!r}: 'min_size' exceeds 'max_size'.")

    min_age = raw.get("min_age_days")
    max_age = raw.get("max_age_days")
    if min_age is not None and float(min_age) < 0:
        raise ConfigError(f"Rule {rule_name!r}: 'min_age_days' cannot be negative.")
    if max_age is not None and float(max_age) < 0:
        raise ConfigError(f"Rule {rule_name!r}: 'max_age_days' cannot be negative.")
    if min_age is not None and max_age is not None and float(min_age) > float(max_age):
        raise ConfigError(f"Rule {rule_name!r}: 'min_age_days' exceeds 'max_age_days'.")

    if not any([extensions, glob_pat, regex_pat, min_size is not None, max_size is not None, min_age is not None, max_age is not None]):
        raise ConfigError(f"Rule {rule_name!r}: 'match' must specify at least one condition.")

    return MatchCondition(
        extensions=extensions,
        glob=glob_pat,
        regex=regex_pat,
        min_size_bytes=min_size,
        max_size_bytes=max_size,
        min_age_days=float(min_age) if min_age is not None else None,
        max_age_days=float(max_age) if max_age is not None else None,
    )


def _validate_template(template: str, rule_name: str) -> None:
    if not template.strip():
        raise ConfigError(f"Rule {rule_name!r}: 'destination' cannot be empty.")
    if Path(template).is_absolute():
        raise ConfigError(f"Rule {rule_name!r}: 'destination' must be relative, got {template!r}.")
    for field_match in re.finditer(r"\{([^}]+)\}", template):
        field_name = field_match.group(1)
        if field_name not in _TEMPLATE_FIELDS:
            allowed = ", ".join(sorted(_TEMPLATE_FIELDS))
            raise ConfigError(
                f"Rule {rule_name!r}: unknown template variable {{{field_name}}}. Allowed: {allowed}"
            )


def parse_config_dict(data: Any) -> TidyConfig:
    """Parse and validate a raw dictionary into a `TidyConfig`."""
    if not isinstance(data, dict):
        raise ConfigError("Configuration root must be a YAML mapping.")

    version = int(data.get("version", 1))
    if version != 1:
        raise ConfigError(f"Unsupported config version {version}; expected 1.")

    collision = data.get("collision", "rename")
    if collision not in VALID_COLLISION_POLICIES:
        raise ConfigError(
            f"Invalid collision policy {collision!r}; expected one of {VALID_COLLISION_POLICIES}."
        )

    raw_ignore = data.get("ignore", list(DEFAULT_IGNORE_PATTERNS))
    if not isinstance(raw_ignore, list) or not all(isinstance(i, str) for i in raw_ignore):
        raise ConfigError("'ignore' must be a list of pattern strings.")

    raw_clean = data.get("clean", {})
    if not isinstance(raw_clean, dict):
        raise ConfigError("'clean' must be a mapping.")
    clean_patterns = raw_clean.get("patterns", list(DEFAULT_ARTIFACT_PATTERNS))
    clean_exclude = raw_clean.get("exclude", [])
    older_than = float(raw_clean.get("older_than_days", 0.0))
    if older_than < 0:
        raise ConfigError("'clean.older_than_days' cannot be negative.")
    if not isinstance(clean_patterns, list) or not all(isinstance(p, str) for p in clean_patterns):
        raise ConfigError("'clean.patterns' must be a list of strings.")
    if not isinstance(clean_exclude, list) or not all(isinstance(p, str) for p in clean_exclude):
        raise ConfigError("'clean.exclude' must be a list of strings.")

    raw_rules = data.get("rules", [])
    if not isinstance(raw_rules, list):
        raise ConfigError("'rules' must be a list of rule mappings.")

    parsed_rules: list[Rule] = []
    for index, raw_rule in enumerate(raw_rules):
        if not isinstance(raw_rule, dict):
            raise ConfigError(f"Rule at index {index} must be a mapping.")
        name = raw_rule.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"Rule at index {index} requires a non-empty 'name'.")
        dest = raw_rule.get("destination")
        if not isinstance(dest, str):
            raise ConfigError(f"Rule {name!r}: 'destination' must be a string.")
        _validate_template(dest, name)
        match = _parse_match(raw_rule.get("match"), name)
        enabled = bool(raw_rule.get("enabled", True))
        priority = int(raw_rule.get("priority", 100 + index))
        parsed_rules.append(
            Rule(name=name.strip(), destination=dest.strip(), match=match, enabled=enabled, priority=priority)
        )

    parsed_rules.sort(key=lambda r: r.priority)

    return TidyConfig(
        version=version,
        rules=tuple(parsed_rules),
        ignore=tuple(raw_ignore),
        recursive=bool(data.get("recursive", False)),
        include_hidden=bool(data.get("include_hidden", False)),
        collision=collision,
        clean=CleanConfig(
            patterns=tuple(clean_patterns),
            older_than_days=older_than,
            exclude=tuple(clean_exclude),
        ),
    )


def load_config(config_path: Path | None = None, root: Path | None = None) -> TidyConfig:
    """Load `TidyConfig` from explicit path, workspace root discovery, or default preset."""
    resolved_path = config_path
    if resolved_path is not None:
        if not resolved_path.is_file():
            raise ConfigError(f"Configuration file not found: {resolved_path}")
    elif root is not None:
        resolved_path = discover_config_path(root)

    if resolved_path is None:
        return parse_config_dict(PRESET_DATA["developer"])

    try:
        loaded = yaml.safe_load(resolved_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Failed to parse YAML in {resolved_path}: {exc}") from exc
    return parse_config_dict(loaded or {})


def validate_config_file(config_path: Path) -> tuple[TidyConfig, list[str]]:
    """Validate a YAML config file and return `(config, warnings)`."""
    cfg = load_config(config_path=config_path)
    warnings: list[str] = []
    if not cfg.rules:
        warnings.append("No organization rules are defined; `organize` will perform no moves.")
    disabled = [r.name for r in cfg.rules if not r.enabled]
    if disabled:
        warnings.append(f"Disabled rules: {', '.join(disabled)}")
    seen_names: set[str] = set()
    for rule in cfg.rules:
        if rule.name in seen_names:
            warnings.append(f"Duplicate rule name {rule.name!r} detected.")
        seen_names.add(rule.name)
        if ".." in Path(rule.destination).parts:
            warnings.append(f"Rule {rule.name!r} destination contains '..': {rule.destination}")
    return cfg, warnings


def rule_matches_file(
    rule: Rule,
    file_path: Path,
    root: Path,
    now_ts: float | None = None,
) -> bool:
    """Return True if `file_path` satisfies all configured predicates of `rule`."""
    if not rule.enabled:
        return False

    cond = rule.match
    if cond.extensions and file_path.suffix.lower() not in cond.extensions:
        return False

    if cond.glob is not None:
        try:
            rel_posix = file_path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            rel_posix = file_path.name
        if not (fnmatch.fnmatch(file_path.name, cond.glob) or fnmatch.fnmatch(rel_posix, cond.glob)):
            return False

    if cond.regex is not None and not re.search(cond.regex, file_path.name):
        return False

    try:
        st = file_path.stat()
    except OSError:
        return False

    if cond.min_size_bytes is not None and st.st_size < cond.min_size_bytes:
        return False
    if cond.max_size_bytes is not None and st.st_size > cond.max_size_bytes:
        return False

    if cond.min_age_days is not None or cond.max_age_days is not None:
        age = file_age_days(file_path, now_ts=now_ts if now_ts is not None else time.time())
        if cond.min_age_days is not None and age < cond.min_age_days:
            return False
        if cond.max_age_days is not None and age > cond.max_age_days:
            return False

    return True


def render_destination(
    template: str,
    file_path: Path,
    root: Path,
    rule_name: str,
) -> Path:
    """Render destination directory path for `file_path` and verify workspace containment."""
    try:
        mtime = file_path.stat().st_mtime
    except OSError:
        mtime = time.time()
    modified = dt.datetime.fromtimestamp(mtime, tz=dt.timezone.utc)
    ext = file_path.suffix.lower()
    ext_no_dot = ext.lstrip(".") or "no_ext"
    safe_rule = re.sub(r"[^A-Za-z0-9._-]+", "_", rule_name).strip("_") or "rule"

    rendered_dir = template.format(
        ext=ext or "no_ext",
        ext_no_dot=ext_no_dot,
        name=file_path.name,
        stem=file_path.stem,
        year=f"{modified.year:04d}",
        month=f"{modified.month:02d}",
        day=f"{modified.day:02d}",
        rule=safe_rule,
    )
    dest_file = root / rendered_dir / file_path.name
    return ensure_within_root(dest_file, root)
