# TidyFlow

> Smart workspace automation CLI for developers: rule-based file organization, multi-stage SHA-256 duplicate finder, stale build-artifact cleanup, transactional undo journal, and real-time watch mode.

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

---

## Features

- **Workspace Health Scan (`tidyflow scan`)** — Non-destructive breakdown by file category, largest files, duplicate savings, and stale build-artifact space, with optional `--json` output for scripting.
- **Declarative Rule-Based Organizer (`tidyflow organize`)** — Sort files using YAML rules with extension, glob, regex, size, and age filters, dynamic destination templates (`{ext_no_dot}`, `{year}`, `{month}`, `{day}`, `{rule}`, `{stem}`), collision policies (`rename`, `skip`, `overwrite`), and `--dry-run` previews.
- **Multi-Stage Duplicate Finder (`tidyflow dedupe`)** — Fast three-stage pipeline (file size grouping → partial head/tail 64 KiB hash → full streaming SHA-256) with keep strategies (`oldest`, `newest`, `shortest`, `first`).
- **Stale Build-Artifact Cleaner (`tidyflow clean`)** — Detects and reclaims `node_modules`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `dist`, `build`, `target`, `htmlcov`, and custom patterns with `--older-than` day thresholds.
- **Transactional Undo Journal (`tidyflow history` / `tidyflow undo`)** — Every `organize` move and default `dedupe` / `clean` quarantine is recorded in `.tidyflow/journal.json` (with recoverable staging in `.tidyflow/trash/<tx_id>/`), unless `--permanent` is explicitly passed.
- **Real-Time Watch Mode (`tidyflow watch`)** — Powered by `watchfiles` with debounce, cooldown loop protection, and live config reloading.

---

## Installation

Requires **Python 3.11+**.

```bash
pip install -e .
```

For development and running tests:

```bash
pip install -e ".[dev]"
```

You can invoke the CLI via `tidyflow` or `python -m tidyflow`.

---

## Quick Start

1. **Initialize a configuration file** (presets: `developer`, `downloads`, `media`, `minimal`):

   ```bash
   tidyflow init . --preset developer
   ```

2. **Audit your workspace without touching any files:**

   ```bash
   tidyflow scan .
   ```

3. **Preview file organization first (`--dry-run`), then apply:**

   ```bash
   tidyflow organize . --dry-run
   tidyflow organize .
   ```

4. **Check duplicates or stale build artifacts (dry-run by default):**

   ```bash
   tidyflow dedupe .
   tidyflow dedupe . --apply --keep oldest

   tidyflow clean . --older-than 14
   tidyflow clean . --older-than 14 --apply
   ```

5. **Inspect transaction history or roll back the latest change:**

   ```bash
   tidyflow history .
   tidyflow undo .
   ```

6. **Watch a folder in real time (for example `~/Downloads`):**

   ```bash
   tidyflow watch ~/Downloads --debounce-ms 800
   ```

---

## Configuration (`tidyflow.yaml`)

```yaml
version: 1
recursive: false
include_hidden: false
collision: rename # rename | skip | overwrite
ignore:
  - .git
  - .hg
  - .svn
  - .tidyflow
  - .DS_Store
  - Thumbs.db

clean:
  older_than_days: 7
  patterns:
    - __pycache__
    - .pytest_cache
    - node_modules
    - dist
    - build
    - target
  exclude: []

rules:
  - name: Python & Scripts
    destination: Code/{ext_no_dot}
    priority: 10
    match:
      extensions: [".py", ".sh", ".ps1"]

  - name: Large Logs
    destination: Logs/{year}-{month}
    priority: 20
    match:
      extensions: [".log"]
      min_size: 1MB
```

### Supported Template Variables

| Variable | Example | Description |
|---|---|---|
| `{ext}` | `.py` | Lowercase extension with leading dot (or `no_ext`) |
| `{ext_no_dot}` | `py` | Lowercase extension without dot (or `no_ext`) |
| `{stem}` | `report` | File stem without suffix |
| `{name}` | `report.pdf` | Full filename |
| `{year}` / `{month}` / `{day}` | `2026` / `12` / `08` | File modification date (UTC) |
| `{rule}` | `Python_Scripts` | Sanitized rule name |

Validate any config file before running:

```bash
tidyflow rules validate tidyflow.yaml
tidyflow rules list .
```

---

## Safety Guarantees

- **Dry-run by default on destructive commands:** `dedupe` and `clean` never touch files unless `--apply` is passed.
- **Quarantine before permanent delete:** `--apply` moves duplicates and stale artifacts to `.tidyflow/trash/<tx_id>/` so `tidyflow undo` can restore them cleanly; pass `--permanent` only when you want immediate deletion.
- **Workspace containment:** Destination templates are resolved and verified against workspace boundaries to prevent path traversal (`..`).
- **Protected internals:** `.git`, `.hg`, `.svn`, `.tidyflow`, and `tidyflow.yaml` / `tidyflow.yml` are never relocated or wiped.
- **Symlink safety:** Symlinks are skipped during traversal so external targets cannot be mutated unintentionally.

---

## Architecture

```text
src/tidyflow/
├── __init__.py     # Package metadata
├── __main__.py     # `python -m tidyflow` entrypoint
├── cli.py          # Typer + Rich CLI commands & JSON output
├── cleaner.py      # Stale build-artifact & cache detection/cleanup
├── config.py       # YAML loader, validator, presets, rule matching
├── dedupe.py       # Multi-stage SHA-256 duplicate finder
├── journal.py      # Atomic JSON transaction log & quarantine rollback
├── models.py       # Typed domain models & JSON serializer
├── organizer.py    # Deterministic planning & rule execution
├── safety.py       # Path containment, collision resolution, workspace walk
├── scanner.py      # Non-destructive workspace storage/category audit
└── watcher.py      # Real-time watchfiles loop with cooldown guard
```

---

## Development & Testing

```bash
python -m pytest -v
```

## License

[MIT](LICENSE)
