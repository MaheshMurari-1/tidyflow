"""Core domain models for TidyFlow."""

from __future__ import annotations

from dataclasses import dataclass, field, is_dataclass
from pathlib import Path
from typing import Any, Literal

CollisionPolicy = Literal["rename", "skip", "overwrite"]
KeepStrategy = Literal["oldest", "newest", "shortest", "first"]

DEFAULT_IGNORE_PATTERNS: tuple[str, ...] = (
    ".git",
    ".hg",
    ".svn",
    ".tidyflow",
    ".DS_Store",
    "Thumbs.db",
)

DEFAULT_ARTIFACT_PATTERNS: tuple[str, ...] = (
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    "htmlcov",
    ".coverage",
    "node_modules",
    ".next",
    ".nuxt",
    ".turbo",
    ".parcel-cache",
    "dist",
    "build",
    "target",
    "*.egg-info",
)


def serialize_value(value: Any) -> Any:
    """Convert dataclasses, Paths, tuples, and lists into JSON-safe primitives."""
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return {k: serialize_value(getattr(value, k)) for k in value.__dataclass_fields__}
    if isinstance(value, (list, tuple)):
        return [serialize_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): serialize_value(v) for k, v in value.items()}
    return value


@dataclass(frozen=True, slots=True)
class MatchCondition:
    """Criteria used to decide whether a file matches a rule."""

    extensions: tuple[str, ...] = ()
    glob: str | None = None
    regex: str | None = None
    min_size_bytes: int | None = None
    max_size_bytes: int | None = None
    min_age_days: float | None = None
    max_age_days: float | None = None


@dataclass(frozen=True, slots=True)
class Rule:
    """Declarative organization rule mapping matching files to a destination."""

    name: str
    destination: str
    match: MatchCondition
    enabled: bool = True
    priority: int = 100


@dataclass(frozen=True, slots=True)
class CleanConfig:
    """Settings for stale build-artifact detection and cleanup."""

    patterns: tuple[str, ...] = DEFAULT_ARTIFACT_PATTERNS
    older_than_days: float = 0.0
    exclude: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TidyConfig:
    """Top-level TidyFlow configuration loaded from YAML or presets."""

    version: int = 1
    rules: tuple[Rule, ...] = ()
    ignore: tuple[str, ...] = DEFAULT_IGNORE_PATTERNS
    recursive: bool = False
    include_hidden: bool = False
    collision: CollisionPolicy = "rename"
    clean: CleanConfig = field(default_factory=CleanConfig)


@dataclass(slots=True)
class PlannedMove:
    """Single planned or executed file organization action."""

    source: Path
    destination: Path
    rule_name: str
    size_bytes: int
    skipped: bool = False
    skip_reason: str | None = None


@dataclass(slots=True)
class OrganizeResult:
    """Summary of an `organize` execution or dry run."""

    root: Path
    dry_run: bool
    transaction_id: str | None
    planned: list[PlannedMove] = field(default_factory=list)
    moved_count: int = 0
    skipped_count: int = 0
    bytes_moved: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class DuplicateGroup:
    """Set of byte-identical files sharing the same SHA-256 digest."""

    sha256: str
    size_bytes: int
    keep: Path
    duplicates: list[Path]
    reclaimable_bytes: int


@dataclass(slots=True)
class DedupeResult:
    """Summary of duplicate detection and optional cleanup."""

    root: Path
    dry_run: bool
    permanent: bool
    transaction_id: str | None
    groups: list[DuplicateGroup] = field(default_factory=list)
    total_duplicate_files: int = 0
    reclaimable_bytes: int = 0
    removed_count: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ArtifactMatch:
    """Detected build artifact or cache directory/file eligible for cleanup."""

    path: Path
    kind: str
    size_bytes: int
    file_count: int
    age_days: float


@dataclass(slots=True)
class CleanResult:
    """Summary of stale build-artifact detection and cleanup."""

    root: Path
    dry_run: bool
    permanent: bool
    transaction_id: str | None
    artifacts: list[ArtifactMatch] = field(default_factory=list)
    total_bytes: int = 0
    cleaned_count: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class JournalEntry:
    """Single reversible filesystem operation stored in a transaction."""

    action: Literal["move", "trash"]
    source: str
    target: str
    size_bytes: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class TransactionRecord:
    """Batch of reversible filesystem operations from one command run."""

    id: str
    command: str
    created_at: str
    root: str
    undone: bool = False
    undone_at: str | None = None
    entries: list[JournalEntry] = field(default_factory=list)


@dataclass(slots=True)
class UndoResult:
    """Summary of rolling back a recorded transaction."""

    transaction_id: str
    restored_count: int
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class CategoryBreakdown:
    """Aggregated file count and size for one logical category."""

    category: str
    file_count: int
    total_bytes: int


@dataclass(slots=True)
class ScanSummary:
    """Non-destructive workspace health and storage audit."""

    root: Path
    total_files: int
    total_dirs: int
    total_bytes: int
    categories: list[CategoryBreakdown] = field(default_factory=list)
    largest_files: list[tuple[Path, int]] = field(default_factory=list)
    duplicate_groups_count: int = 0
    duplicate_reclaimable_bytes: int = 0
    stale_artifacts_count: int = 0
    stale_artifacts_bytes: int = 0
