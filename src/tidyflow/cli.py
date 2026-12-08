"""Typer + Rich command-line interface for TidyFlow."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Optional

import typer
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from tidyflow import __version__
from tidyflow.cleaner import clean_workspace
from tidyflow.config import (
    ConfigError,
    available_presets,
    load_config,
    render_preset_yaml,
    validate_config_file,
)
from tidyflow.dedupe import dedupe_workspace
from tidyflow.journal import JournalManager
from tidyflow.models import CollisionPolicy, KeepStrategy, OrganizeResult, serialize_value
from tidyflow.organizer import organize_workspace
from tidyflow.safety import format_bytes, parse_size
from tidyflow.scanner import scan_workspace
from tidyflow.watcher import watch_directory

app = typer.Typer(
    name="tidyflow",
    help="Smart workspace automation: organize files, find duplicates, clean stale build artifacts, and watch folders.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)
rules_app = typer.Typer(help="Inspect and validate TidyFlow configuration rules.")
app.add_typer(rules_app, name="rules")

console = Console()
err_console = Console(stderr=True)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"tidyflow {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Show TidyFlow version and exit.",
    ),
) -> None:
    """TidyFlow developer workspace automation CLI."""


def _validate_dir(path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.exists():
        err_console.print(f"[red]Error:[/red] Path does not exist: {resolved}")
        raise typer.Exit(code=1)
    if not resolved.is_dir():
        err_console.print(f"[red]Error:[/red] Path is not a directory: {resolved}")
        raise typer.Exit(code=1)
    return resolved


def _load_cfg_or_exit(config: Path | None, root: Path):
    try:
        return load_config(config_path=config, root=root)
    except ConfigError as exc:
        err_console.print(f"[red]Configuration error:[/red] {exc}")
        raise typer.Exit(code=1) from exc


def _emit_json(data: object) -> None:
    typer.echo(json.dumps(serialize_value(data), indent=2))


def _rel_display(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


@app.command()
def init(
    path: Path = typer.Argument(Path("."), help="Workspace directory to initialize."),
    preset: str = typer.Option(
        "developer",
        "--preset",
        "-p",
        help="Preset template: developer, downloads, media, or minimal.",
    ),
    force: bool = typer.Option(False, "--force", "-f", help="Overwrite existing tidyflow.yaml."),
) -> None:
    """Generate a starter `tidyflow.yaml` configuration file."""
    root = _validate_dir(path)
    target = root / "tidyflow.yaml"
    if target.exists() and not force:
        err_console.print(
            f"[yellow]Already exists:[/yellow] {target}. Pass --force to overwrite."
        )
        raise typer.Exit(code=1)
    try:
        rendered = render_preset_yaml(preset)
    except ConfigError as exc:
        err_console.print(f"[red]Error:[/red] {exc} (valid: {', '.join(available_presets())})")
        raise typer.Exit(code=1) from exc

    target.write_text(rendered, encoding="utf-8")
    console.print(
        Panel(
            f"Created [bold cyan]{target}[/bold cyan] using preset [bold]{preset}[/bold].\n"
            f"Next: run [green]tidyflow scan {path}[/green] or [green]tidyflow organize {path} --dry-run[/green].",
            title="TidyFlow Initialized",
            border_style="green",
        )
    )


@app.command()
def scan(
    path: Path = typer.Argument(Path("."), help="Workspace directory to inspect."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to YAML config."),
    hidden: bool = typer.Option(False, "--hidden", help="Include hidden files and folders."),
    top: int = typer.Option(5, "--top", min=1, max=50, help="Number of largest files to list."),
    no_dupes: bool = typer.Option(False, "--no-dupes", help="Skip duplicate hashing scan."),
    no_artifacts: bool = typer.Option(False, "--no-artifacts", help="Skip stale artifact scan."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    """Run a non-destructive health and storage audit of a workspace."""
    root = _validate_dir(path)
    cfg = _load_cfg_or_exit(config, root)
    summary = scan_workspace(
        root,
        cfg,
        include_hidden=hidden,
        top_n=top,
        check_duplicates=not no_dupes,
        check_artifacts=not no_artifacts,
    )

    if json_output:
        _emit_json(summary)
        return

    overview = (
        f"[bold]Root:[/bold] {summary.root}\n"
        f"[bold]Files:[/bold] {summary.total_files:,}   "
        f"[bold]Directories:[/bold] {summary.total_dirs:,}   "
        f"[bold]Total Size:[/bold] {format_bytes(summary.total_bytes)}\n"
        f"[bold]Duplicate Groups:[/bold] {summary.duplicate_groups_count} "
        f"({format_bytes(summary.duplicate_reclaimable_bytes)} reclaimable)\n"
        f"[bold]Stale Build Artifacts:[/bold] {summary.stale_artifacts_count} "
        f"({format_bytes(summary.stale_artifacts_bytes)} reclaimable)"
    )
    console.print(Panel(overview, title="Workspace Health Scan", border_style="cyan"))

    if summary.categories:
        cat_table = Table(title="Breakdown by Category", box=box.ROUNDED)
        cat_table.add_column("Category", style="bold")
        cat_table.add_column("Files", justify="right")
        cat_table.add_column("Total Size", justify="right", style="cyan")
        for item in summary.categories:
            cat_table.add_row(item.category, str(item.file_count), format_bytes(item.total_bytes))
        console.print(cat_table)

    if summary.largest_files:
        top_table = Table(title=f"Top {len(summary.largest_files)} Largest Files", box=box.ROUNDED)
        top_table.add_column("File")
        top_table.add_column("Size", justify="right", style="yellow")
        for fpath, size in summary.largest_files:
            top_table.add_row(_rel_display(fpath, root), format_bytes(size))
        console.print(top_table)


def _render_organize_result(result: OrganizeResult) -> None:
    mode_label = "[yellow]DRY RUN[/yellow]" if result.dry_run else "[green]APPLIED[/green]"
    if not result.planned:
        console.print(f"{mode_label} No files matched any organization rules in {result.root}.")
        return

    table = Table(title=f"Organization Plan ({'Preview' if result.dry_run else 'Executed'})", box=box.ROUNDED)
    table.add_column("Source")
    table.add_column("Destination", style="cyan")
    table.add_column("Rule")
    table.add_column("Size", justify="right")
    table.add_column("Status")

    for item in result.planned:
        status = f"[dim]skip ({item.skip_reason})[/dim]" if item.skipped else "[green]move[/green]"
        table.add_row(
            _rel_display(item.source, result.root),
            _rel_display(item.destination, result.root),
            item.rule_name,
            format_bytes(item.size_bytes),
            status,
        )
    console.print(table)

    actionable = sum(1 for p in result.planned if not p.skipped)
    if result.dry_run:
        console.print(
            f"{mode_label} Would move [bold]{actionable}[/bold] file(s) "
            f"(skipped {result.skipped_count}). Re-run without --dry-run to apply."
        )
    else:
        console.print(
            f"{mode_label} Moved [bold]{result.moved_count}[/bold] file(s) "
            f"({format_bytes(result.bytes_moved)}), skipped {result.skipped_count}."
        )
        if result.transaction_id:
            console.print(
                f"Transaction ID: [bold cyan]{result.transaction_id}[/bold cyan] "
                "(undo with [bold]tidyflow undo[/bold])"
            )
    for err in result.errors:
        err_console.print(f"[red]Error:[/red] {err}")


@app.command()
def organize(
    path: Path = typer.Argument(Path("."), help="Workspace directory to organize."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to YAML config."),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview moves without writing."),
    recursive: Optional[bool] = typer.Option(
        None, "--recursive/--no-recursive", "-r", help="Recurse into subdirectories."
    ),
    hidden: Optional[bool] = typer.Option(
        None, "--hidden/--no-hidden", help="Include dot-prefixed files."
    ),
    collision: Optional[str] = typer.Option(
        None, "--collision", help="Collision strategy: rename, skip, or overwrite."
    ),
    prune_empty: bool = typer.Option(
        False, "--prune-empty", help="Remove directories emptied during organization."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    """Organize workspace files using declarative YAML rules."""
    root = _validate_dir(path)
    cfg = _load_cfg_or_exit(config, root)
    policy: CollisionPolicy | None = None
    if collision is not None:
        if collision not in ("rename", "skip", "overwrite"):
            err_console.print(
                f"[red]Error:[/red] Invalid --collision {collision!r} (expected rename, skip, overwrite)."
            )
            raise typer.Exit(code=1)
        policy = collision  # type: ignore[assignment]

    result = organize_workspace(
        root,
        cfg,
        dry_run=dry_run,
        recursive=recursive,
        include_hidden=hidden,
        collision=policy,
        prune_empty_dirs=prune_empty,
        active_config=config,
    )
    if json_output:
        _emit_json(result)
    else:
        _render_organize_result(result)
    if result.errors:
        raise typer.Exit(code=1)


@app.command()
def dedupe(
    path: Path = typer.Argument(Path("."), help="Workspace directory to scan for duplicates."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to YAML config."),
    apply: bool = typer.Option(
        False, "--apply", help="Quarantine (or delete with --permanent) duplicate files."
    ),
    permanent: bool = typer.Option(
        False, "--permanent", help="Permanently delete duplicates instead of quarantining."
    ),
    keep: str = typer.Option(
        "oldest", "--keep", help="Which copy to keep: oldest, newest, shortest, or first."
    ),
    min_size: str = typer.Option(
        "1B", "--min-size", help="Minimum file size to consider (e.g. 1B, 10KB, 1MB)."
    ),
    hidden: bool = typer.Option(False, "--hidden", help="Include hidden files."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    """Find exact byte-identical duplicates via multi-stage SHA-256 verification."""
    root = _validate_dir(path)
    cfg = _load_cfg_or_exit(config, root)
    if keep not in ("oldest", "newest", "shortest", "first"):
        err_console.print(
            f"[red]Error:[/red] Invalid --keep strategy {keep!r} (oldest, newest, shortest, first)."
        )
        raise typer.Exit(code=1)
    try:
        min_bytes = parse_size(min_size)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    keep_strategy: KeepStrategy = keep  # type: ignore[assignment]
    result = dedupe_workspace(
        root,
        dry_run=not apply,
        permanent=permanent,
        min_size=min_bytes,
        include_hidden=hidden,
        ignore_patterns=cfg.ignore,
        keep=keep_strategy,
    )

    if json_output:
        _emit_json(result)
        if result.errors:
            raise typer.Exit(code=1)
        return

    if not result.groups:
        console.print(f"[green]No duplicate files found[/green] in {root}.")
        return

    table = Table(title="Duplicate File Groups", box=box.ROUNDED)
    table.add_column("SHA-256 (short)", style="dim")
    table.add_column("Size", justify="right")
    table.add_column("Keep", style="green")
    table.add_column("Duplicates", style="yellow")

    for group in result.groups:
        dupes_display = "\n".join(_rel_display(d, root) for d in group.duplicates)
        table.add_row(
            group.sha256[:12],
            format_bytes(group.size_bytes),
            _rel_display(group.keep, root),
            dupes_display,
        )
    console.print(table)

    if result.dry_run:
        console.print(
            f"[yellow]DRY RUN[/yellow] Found [bold]{result.total_duplicate_files}[/bold] duplicate(s) "
            f"across {len(result.groups)} group(s), reclaiming [bold]{format_bytes(result.reclaimable_bytes)}[/bold]. "
            "Pass --apply to quarantine them safely."
        )
    else:
        verb = "Deleted" if permanent else "Quarantined"
        console.print(
            f"[green]APPLIED[/green] {verb} [bold]{result.removed_count}[/bold] duplicate file(s) "
            f"({format_bytes(result.reclaimable_bytes)} reclaimed)."
        )
        if result.transaction_id:
            console.print(
                f"Transaction ID: [bold cyan]{result.transaction_id}[/bold cyan] "
                "(undo with [bold]tidyflow undo[/bold])"
            )
    if result.errors:
        for err in result.errors:
            err_console.print(f"[red]Error:[/red] {err}")
        raise typer.Exit(code=1)


@app.command()
def clean(
    path: Path = typer.Argument(Path("."), help="Workspace directory to check for stale artifacts."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to YAML config."),
    apply: bool = typer.Option(
        False, "--apply", help="Quarantine (or delete with --permanent) matched artifacts."
    ),
    permanent: bool = typer.Option(
        False, "--permanent", help="Permanently delete artifacts instead of quarantining."
    ),
    older_than: Optional[float] = typer.Option(
        None, "--older-than", min=0.0, help="Only match artifacts older than N days."
    ),
    pattern: list[str] = typer.Option(
        [], "--pattern", "-p", help="Extra directory/file pattern(s) to include."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    """Detect and safely clean stale build caches and dependency directories."""
    root = _validate_dir(path)
    cfg = _load_cfg_or_exit(config, root)
    result = clean_workspace(
        root,
        cfg.clean,
        dry_run=not apply,
        permanent=permanent,
        older_than_days=older_than,
        extra_patterns=tuple(pattern),
    )

    if json_output:
        _emit_json(result)
        if result.errors:
            raise typer.Exit(code=1)
        return

    if not result.artifacts:
        console.print(f"[green]No stale build artifacts matched[/green] in {root}.")
        return

    table = Table(title="Stale Build Artifacts & Caches", box=box.ROUNDED)
    table.add_column("Path")
    table.add_column("Pattern", style="cyan")
    table.add_column("Files", justify="right")
    table.add_column("Age (days)", justify="right")
    table.add_column("Size", justify="right", style="yellow")

    for art in result.artifacts:
        table.add_row(
            _rel_display(art.path, root),
            art.kind,
            str(art.file_count),
            f"{art.age_days:.1f}",
            format_bytes(art.size_bytes),
        )
    console.print(table)

    if result.dry_run:
        console.print(
            f"[yellow]DRY RUN[/yellow] Matched [bold]{len(result.artifacts)}[/bold] artifact(s) "
            f"totaling [bold]{format_bytes(result.total_bytes)}[/bold]. Pass --apply to quarantine safely."
        )
    else:
        verb = "Deleted" if permanent else "Quarantined"
        console.print(
            f"[green]APPLIED[/green] {verb} [bold]{result.cleaned_count}[/bold] artifact(s) "
            f"({format_bytes(result.total_bytes)} reclaimed)."
        )
        if result.transaction_id:
            console.print(
                f"Transaction ID: [bold cyan]{result.transaction_id}[/bold cyan] "
                "(undo with [bold]tidyflow undo[/bold])"
            )
    if result.errors:
        for err in result.errors:
            err_console.print(f"[red]Error:[/red] {err}")
        raise typer.Exit(code=1)


@app.command()
def watch(
    path: Path = typer.Argument(Path("."), help="Workspace directory to watch in real time."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to YAML config."),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview changes without moving."),
    recursive: Optional[bool] = typer.Option(
        None, "--recursive/--no-recursive", "-r", help="Watch subdirectories recursively."
    ),
    hidden: Optional[bool] = typer.Option(
        None, "--hidden/--no-hidden", help="Include dot-prefixed files."
    ),
    collision: Optional[str] = typer.Option(
        None, "--collision", help="Collision strategy: rename, skip, or overwrite."
    ),
    debounce_ms: int = typer.Option(
        600, "--debounce-ms", min=100, help="Debounce window in milliseconds."
    ),
) -> None:
    """Watch a folder and organize incoming files automatically."""
    root = _validate_dir(path)
    _load_cfg_or_exit(config, root)
    policy: CollisionPolicy | None = None
    if collision is not None:
        if collision not in ("rename", "skip", "overwrite"):
            err_console.print(f"[red]Error:[/red] Invalid --collision {collision!r}.")
            raise typer.Exit(code=1)
        policy = collision  # type: ignore[assignment]

    stop_event = threading.Event()
    mode = "[yellow]DRY RUN[/yellow]" if dry_run else "[green]LIVE[/green]"
    console.print(
        Panel(
            f"Watching [bold cyan]{root}[/bold cyan] ({mode}) — press Ctrl+C to stop.",
            title="TidyFlow Watch",
            border_style="cyan",
        )
    )

    def _on_batch(res: OrganizeResult) -> None:
        _render_organize_result(res)

    try:
        watch_directory(
            root,
            config_path=config,
            dry_run=dry_run,
            recursive=recursive,
            include_hidden=hidden,
            collision=policy,
            debounce_ms=debounce_ms,
            stop_event=stop_event,
            on_batch=_on_batch,
        )
    except KeyboardInterrupt:
        stop_event.set()
        console.print("\n[cyan]Stopped watching.[/cyan]")


@app.command()
def history(
    path: Path = typer.Argument(Path("."), help="Workspace directory containing `.tidyflow`."),
    limit: int = typer.Option(15, "--limit", "-l", min=1, max=100, help="Recent transactions to show."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    """Show recorded reversible workspace transactions."""
    root = _validate_dir(path)
    journal = JournalManager(root)
    records = journal.load_transactions()
    recent = list(reversed(records[-limit:]))

    if json_output:
        _emit_json(recent)
        return

    if not recent:
        console.print(f"No TidyFlow transactions recorded in {root}.")
        return

    table = Table(title="TidyFlow Transaction History", box=box.ROUNDED)
    table.add_column("Transaction ID", style="cyan")
    table.add_column("Command")
    table.add_column("Created (UTC)")
    table.add_column("Entries", justify="right")
    table.add_column("Status")

    for rec in recent:
        status = "[dim]undone[/dim]" if rec.undone else "[green]active[/green]"
        table.add_row(rec.id, rec.command, rec.created_at, str(len(rec.entries)), status)
    console.print(table)


@app.command()
def undo(
    path: Path = typer.Argument(Path("."), help="Workspace directory containing `.tidyflow`."),
    tx_id: Optional[str] = typer.Option(
        None, "--tx-id", help="Specific transaction ID to roll back (defaults to latest active)."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON."),
) -> None:
    """Roll back the latest (or specified) reversible TidyFlow transaction."""
    root = _validate_dir(path)
    journal = JournalManager(root)
    try:
        res = journal.undo(tx_id=tx_id)
    except (KeyError, ValueError) as exc:
        err_console.print(f"[red]Undo failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json(res)
    else:
        console.print(
            f"[green]Rolled back[/green] transaction [bold cyan]{res.transaction_id}[/bold cyan]: "
            f"restored {res.restored_count} item(s)."
        )
        for err in res.errors:
            err_console.print(f"[red]Error:[/red] {err}")

    if res.errors:
        raise typer.Exit(code=1)


@rules_app.command("validate")
def rules_validate(
    config_path: Path = typer.Argument(Path("tidyflow.yaml"), help="Path to YAML config file."),
) -> None:
    """Validate syntax, templates, regexes, and schemas in a `tidyflow.yaml` file."""
    try:
        cfg, warnings = validate_config_file(config_path)
    except ConfigError as exc:
        err_console.print(f"[red]Invalid configuration:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Valid configuration:[/green] {config_path} "
        f"({len(cfg.rules)} rule(s), collision={cfg.collision})."
    )
    for warn in warnings:
        console.print(f"[yellow]Warning:[/yellow] {warn}")


@rules_app.command("list")
def rules_list(
    path: Path = typer.Argument(Path("."), help="Workspace directory."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to YAML config."),
) -> None:
    """Display active organization rules in evaluation order."""
    root = _validate_dir(path)
    cfg = _load_cfg_or_exit(config, root)
    table = Table(title="Configured Organization Rules", box=box.ROUNDED)
    table.add_column("Priority", justify="right", style="dim")
    table.add_column("Name", style="bold")
    table.add_column("Destination", style="cyan")
    table.add_column("Matchers")
    table.add_column("Enabled")

    for rule in cfg.rules:
        parts: list[str] = []
        if rule.match.extensions:
            parts.append(f"ext={','.join(rule.match.extensions)}")
        if rule.match.glob:
            parts.append(f"glob={rule.match.glob}")
        if rule.match.regex:
            parts.append(f"regex={rule.match.regex}")
        if rule.match.min_size_bytes is not None:
            parts.append(f"min={format_bytes(rule.match.min_size_bytes)}")
        if rule.match.max_size_bytes is not None:
            parts.append(f"max={format_bytes(rule.match.max_size_bytes)}")
        if rule.match.min_age_days is not None:
            parts.append(f"min_age={rule.match.min_age_days}d")
        if rule.match.max_age_days is not None:
            parts.append(f"max_age={rule.match.max_age_days}d")
        table.add_row(
            str(rule.priority),
            rule.name,
            rule.destination,
            "; ".join(parts),
            "[green]yes[/green]" if rule.enabled else "[dim]no[/dim]",
        )
    console.print(table)
