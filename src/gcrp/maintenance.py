from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import sqlite3
import stat

from .storage import Store


def _local_entry(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    return info


def size_bytes(path: Path) -> int:
    pending = [path]
    total = 0
    while pending:
        item = pending.pop()
        info = _local_entry(item)
        if info is None:
            continue
        if stat.S_ISDIR(info.st_mode):
            try:
                pending.extend(item.iterdir())
            except FileNotFoundError:
                continue
        elif stat.S_ISREG(info.st_mode):
            total += info.st_size
    return total


def storage_sizes(store: Store) -> dict[str, int]:
    sqlite_files = ("gcrp.sqlite", "gcrp.sqlite-wal", "gcrp.sqlite-shm", "gcrp.sqlite-journal")
    sizes = {"SQLite": sum(size_bytes(store.root / name) for name in sqlite_files)}
    sizes.update({item.name: size_bytes(item) for item in sorted(store.root.iterdir())
                  if item.name not in sqlite_files})
    return sizes


def vacuum_database(store: Store) -> tuple[int, int]:
    database = store.root / "gcrp.sqlite"
    before = size_bytes(database)
    with store.connection() as db:
        db.execute("PRAGMA busy_timeout=2500")
        db.execute("VACUUM")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return before, size_bytes(database)


@dataclass(frozen=True)
class CleanupCandidate:
    relative: str
    bytes: int


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _protected_paths(store: Store, db: sqlite3.Connection) -> tuple[set[Path], bool]:
    paths = {Path(row[0]) for row in db.execute("SELECT path FROM datasets")}
    paths.update(Path(row[0]) for row in db.execute("SELECT result_path FROM tasks WHERE result_path IS NOT NULL"))
    paths.update(Path(row[0]) for row in db.execute("SELECT report_path FROM audit_runs"))
    if _has_table(db, "research_runs"):
        for row in db.execute("SELECT folder FROM research_runs"):
            folder = Path(row[0])
            paths.add(folder)
            marker = folder / "archive_schema_reference.json"
            if marker.exists() or marker.is_symlink():
                try:
                    paths.add(Path(json.loads(marker.read_text(encoding="utf-8"))["path"]))
                except (OSError, ValueError, KeyError, TypeError):
                    return paths, False
    return {(store.root / path).resolve() for path in paths}, True


def _cleanup_candidates(store: Store, db: sqlite3.Connection) -> list[CleanupCandidate]:
    protected, complete = _protected_paths(store, db)
    if not complete:
        return []
    patterns = {"backups": r"relocation-[0-9a-f-]{36}",
                "schema_snapshots": r"[0-9a-f]{64}\.json"}
    candidates = []
    for name, pattern in patterns.items():
        directory = store.root / name
        container = _local_entry(directory)
        if container is None or not stat.S_ISDIR(container.st_mode):
            continue
        for item in sorted(directory.iterdir()):
            if not re.fullmatch(pattern, item.name):
                continue
            info = _local_entry(item)
            if info is None or any(item == path or item in path.parents for path in protected):
                continue
            expected = stat.S_ISDIR(info.st_mode) if name == "backups" else stat.S_ISREG(info.st_mode)
            if expected:
                candidates.append(CleanupCandidate(item.relative_to(store.root).as_posix(), size_bytes(item)))
    return candidates


def cleanup_candidates(store: Store) -> list[CleanupCandidate]:
    with store.connection() as db:
        return _cleanup_candidates(store, db)


def remove_candidates(store: Store, selected: list[str]) -> list[CleanupCandidate]:
    with store.connection() as db:
        # Coordinate with Run.create(), which pins its snapshot in this same transaction.
        db.execute("BEGIN IMMEDIATE")
        candidates = {candidate.relative: candidate for candidate in _cleanup_candidates(store, db)}
        if not set(selected) <= candidates.keys():
            raise ValueError("The cleanup list changed; refresh before retrying")
        removed = []
        for relative in dict.fromkeys(selected):
            path = store.root / relative
            if _local_entry(path) is None or _local_entry(path.parent) is None:
                continue
            if relative.startswith("backups/"):
                shutil.rmtree(path)
            else:
                path.unlink()
            removed.append(candidates[relative])
    return removed
