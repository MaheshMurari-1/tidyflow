"""Non-destructive workspace storage, category, duplicate, and artifact scanner."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from tidyflow.cleaner import find_stale_artifacts
from tidyflow.dedupe import find_duplicates
from tidyflow.models import CategoryBreakdown, ScanSummary, TidyConfig
from tidyflow.safety import walk_workspace

_CATEGORY_BY_EXT: dict[str, str] = {
    # Code & Scripts
    ".py": "Code", ".js": "Code", ".jsx": "Code", ".ts": "Code", ".tsx": "Code",
    ".go": "Code", ".rs": "Code", ".java": "Code", ".c": "Code", ".cpp": "Code",
    ".h": "Code", ".hpp": "Code", ".cs": "Code", ".rb": "Code", ".php": "Code",
    ".sh": "Code", ".ps1": "Code", ".bat": "Code", ".sql": "Code", ".html": "Code",
    ".css": "Code", ".scss": "Code",
    # Config & Data
    ".json": "Config & Data", ".yaml": "Config & Data", ".yml": "Config & Data",
    ".toml": "Config & Data", ".ini": "Config & Data", ".env": "Config & Data",
    ".csv": "Config & Data", ".tsv": "Config & Data", ".xml": "Config & Data",
    ".parquet": "Config & Data",
    # Documents
    ".md": "Documents", ".txt": "Documents", ".pdf": "Documents", ".docx": "Documents",
    ".doc": "Documents", ".pptx": "Documents", ".xlsx": "Documents", ".rst": "Documents",
    # Media
    ".png": "Media", ".jpg": "Media", ".jpeg": "Media", ".webp": "Media",
    ".gif": "Media", ".svg": "Media", ".ico": "Media", ".mp4": "Media",
    ".mov": "Media", ".mkv": "Media", ".mp3": "Media", ".wav": "Media",
    # Archives & Binaries
    ".zip": "Archives & Binaries", ".tar": "Archives & Binaries", ".gz": "Archives & Binaries",
    ".7z": "Archives & Binaries", ".rar": "Archives & Binaries", ".whl": "Archives & Binaries",
    ".exe": "Archives & Binaries", ".msi": "Archives & Binaries", ".dmg": "Archives & Binaries",
    # Logs
    ".log": "Logs",
}


def classify_extension(path: Path) -> str:
    """Map a file's suffix to a high-level workspace category."""
    return _CATEGORY_BY_EXT.get(path.suffix.lower(), "Other")


def scan_workspace(
    root: Path,
    config: TidyConfig,
    *,
    include_hidden: bool = False,
    top_n: int = 5,
    check_duplicates: bool = True,
    check_artifacts: bool = True,
) -> ScanSummary:
    """Compute a comprehensive non-destructive health summary of `root`."""
    resolved_root = root.resolve()
    files, total_dirs = walk_workspace(
        resolved_root,
        recursive=True,
        include_hidden=include_hidden,
        ignore_patterns=config.ignore,
    )
    total_files = 0
    total_bytes = 0
    cat_counts: dict[str, int] = defaultdict(int)
    cat_bytes: dict[str, int] = defaultdict(int)
    file_sizes: list[tuple[Path, int]] = []

    for fpath in files:
        try:
            size = fpath.stat().st_size
        except OSError:
            continue
        total_files += 1
        total_bytes += size
        category = classify_extension(fpath)
        cat_counts[category] += 1
        cat_bytes[category] += size
        file_sizes.append((fpath, size))

    categories = [
        CategoryBreakdown(category=cat, file_count=cat_counts[cat], total_bytes=cat_bytes[cat])
        for cat in sorted(cat_counts, key=lambda c: (-cat_bytes[c], c))
    ]
    file_sizes.sort(key=lambda item: (-item[1], item[0].as_posix()))
    largest = file_sizes[: max(0, top_n)]

    dup_groups = (
        find_duplicates(
            resolved_root,
            include_hidden=include_hidden,
            ignore_patterns=config.ignore,
        )
        if check_duplicates
        else []
    )
    artifacts = (
        find_stale_artifacts(resolved_root, config.clean)
        if check_artifacts
        else []
    )

    return ScanSummary(
        root=resolved_root,
        total_files=total_files,
        total_dirs=total_dirs,
        total_bytes=total_bytes,
        categories=categories,
        largest_files=largest,
        duplicate_groups_count=len(dup_groups),
        duplicate_reclaimable_bytes=sum(g.reclaimable_bytes for g in dup_groups),
        stale_artifacts_count=len(artifacts),
        stale_artifacts_bytes=sum(a.size_bytes for a in artifacts),
    )
