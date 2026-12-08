"""Transactional operation journal and safe quarantine/undo manager."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import uuid
from pathlib import Path

from tidyflow.models import JournalEntry, TransactionRecord, UndoResult
from tidyflow.safety import ensure_within_root, resolve_collision


def _utc_now_iso() -> str:
    return dt.datetime.now(tz=dt.timezone.utc).replace(microsecond=0).isoformat()


def _move_path(src: Path, dst: Path) -> None:
    """Move a file or directory across directories or filesystems cleanly."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))


class JournalManager:
    """Persists reversible file operations in `.tidyflow/journal.json`."""

    def __init__(self, root: Path, state_dir: Path | None = None) -> None:
        self.root = root.resolve()
        self.state_dir = (state_dir or (self.root / ".tidyflow")).resolve()
        self.journal_path = self.state_dir / "journal.json"
        self.trash_root = self.state_dir / "trash"

    @staticmethod
    def new_transaction_id() -> str:
        """Create a compact sortable transaction identifier."""
        stamp = dt.datetime.now(tz=dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        suffix = uuid.uuid4().hex[:6]
        return f"{stamp}-{suffix}"

    def _to_record_path(self, path: Path) -> str:
        resolved = path.resolve()
        try:
            return resolved.relative_to(self.root).as_posix()
        except ValueError:
            return str(resolved)

    def _from_record_path(self, stored: str) -> Path:
        candidate = Path(stored)
        if candidate.is_absolute():
            return candidate
        return ensure_within_root(self.root / candidate, self.root)

    def load_transactions(self) -> list[TransactionRecord]:
        """Load recorded transactions in chronological order."""
        if not self.journal_path.is_file():
            return []
        raw = json.loads(self.journal_path.read_text(encoding="utf-8"))
        records: list[TransactionRecord] = []
        for item in raw.get("transactions", []):
            entries = [
                JournalEntry(
                    action=entry["action"],
                    source=entry["source"],
                    target=entry["target"],
                    size_bytes=int(entry.get("size_bytes", 0)),
                    metadata=dict(entry.get("metadata", {})),
                )
                for entry in item.get("entries", [])
            ]
            records.append(
                TransactionRecord(
                    id=item["id"],
                    command=item["command"],
                    created_at=item["created_at"],
                    root=item["root"],
                    undone=bool(item.get("undone", False)),
                    undone_at=item.get("undone_at"),
                    entries=entries,
                )
            )
        return records

    def save_transactions(self, records: list[TransactionRecord]) -> None:
        """Atomically persist all transactions to disk."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "transactions": [
                {
                    "id": rec.id,
                    "command": rec.command,
                    "created_at": rec.created_at,
                    "root": rec.root,
                    "undone": rec.undone,
                    "undone_at": rec.undone_at,
                    "entries": [
                        {
                            "action": e.action,
                            "source": e.source,
                            "target": e.target,
                            "size_bytes": e.size_bytes,
                            "metadata": e.metadata,
                        }
                        for e in rec.entries
                    ],
                }
                for rec in records
            ],
        }
        tmp_path = self.journal_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp_path, self.journal_path)

    def create_transaction(self, command: str) -> TransactionRecord:
        """Instantiate an unsaved transaction bound to this workspace."""
        return TransactionRecord(
            id=self.new_transaction_id(),
            command=command,
            created_at=_utc_now_iso(),
            root=str(self.root),
        )

    def commit_transaction(self, tx: TransactionRecord) -> None:
        """Append a non-empty transaction to the persistent journal."""
        if not tx.entries:
            return
        records = self.load_transactions()
        records.append(tx)
        self.save_transactions(records)

    def make_move_entry(self, source: Path, destination: Path, size_bytes: int = 0) -> JournalEntry:
        """Build a `move` journal entry using canonical relative paths."""
        return JournalEntry(
            action="move",
            source=self._to_record_path(source),
            target=self._to_record_path(destination),
            size_bytes=size_bytes,
        )

    def trash_target_for(self, source: Path, tx_id: str) -> Path:
        """Compute an isolated quarantine destination inside `.tidyflow/trash/<tx_id>`."""
        resolved = source.resolve()
        try:
            rel = resolved.relative_to(self.root)
        except ValueError:
            rel = Path(resolved.name)
        candidate = self.trash_root / tx_id / rel
        resolved_candidate, _ = resolve_collision(candidate, "rename")
        if resolved_candidate is None:
            raise RuntimeError(f"Could not allocate quarantine path for {source}")
        return resolved_candidate

    def quarantine(self, source: Path, tx_id: str, size_bytes: int = 0) -> JournalEntry:
        """Move `source` (file or directory) into recoverable quarantine storage."""
        target = self.trash_target_for(source, tx_id)
        _move_path(source, target)
        return JournalEntry(
            action="trash",
            source=self._to_record_path(source),
            target=self._to_record_path(target),
            size_bytes=size_bytes,
        )

    def undo(self, tx_id: str | None = None) -> UndoResult:
        """Rollback the target transaction (or latest active transaction)."""
        records = self.load_transactions()
        target_tx: TransactionRecord | None = None

        if tx_id is not None:
            for rec in records:
                if rec.id == tx_id:
                    target_tx = rec
                    break
            if target_tx is None:
                raise KeyError(f"Transaction {tx_id!r} not found.")
            if target_tx.undone:
                raise ValueError(f"Transaction {tx_id!r} was already undone.")
        else:
            for rec in reversed(records):
                if not rec.undone:
                    target_tx = rec
                    break
            if target_tx is None:
                raise ValueError("No active transactions available to undo.")

        restored = 0
        errors: list[str] = []

        for entry in reversed(target_tx.entries):
            src_original = self._from_record_path(entry.source)
            dst_current = self._from_record_path(entry.target)
            if not dst_current.exists():
                errors.append(f"Missing target for restore: {dst_current}")
                continue

            restore_dest, skip_reason = resolve_collision(src_original, "rename")
            if restore_dest is None:
                errors.append(f"Cannot restore {dst_current} -> {src_original}: {skip_reason}")
                continue
            try:
                _move_path(dst_current, restore_dest)
                restored += 1
            except OSError as exc:
                errors.append(f"Failed restoring {dst_current} -> {restore_dest}: {exc}")

        if not errors:
            target_tx.undone = True
            target_tx.undone_at = _utc_now_iso()
            tx_trash = self.trash_root / target_tx.id
            if tx_trash.exists():
                shutil.rmtree(tx_trash, ignore_errors=True)
        self.save_transactions(records)

        return UndoResult(
            transaction_id=target_tx.id,
            restored_count=restored,
            errors=errors,
        )
