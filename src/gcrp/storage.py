from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlsplit
import uuid


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def replace_file(source: Path, destination: Path) -> None:
    """Keep the original file until the Windows reader releases its handle."""
    for delay in (.05, .1, .2, .4, .8, 1.6, None):
        try:
            source.replace(destination)
            return
        except OSError as exc:
            if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name+"."+uuid.uuid4().hex+".part")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2,
                                        allow_nan=False), encoding="utf-8")
        replace_file(temporary, path)
    finally:
        if temporary.exists():
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass  # Preserve the original storage error.


SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS datasets (
 id TEXT PRIMARY KEY, provider TEXT NOT NULL, release TEXT NOT NULL,
 table_name TEXT NOT NULL, query TEXT, retrieved_at TEXT NOT NULL,
 path TEXT NOT NULL UNIQUE, sha256 TEXT NOT NULL, row_count INTEGER,
 metadata_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, fingerprint TEXT NOT NULL UNIQUE,
 state TEXT NOT NULL, remote_url TEXT, result_path TEXT,
 detail_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state);
CREATE TABLE IF NOT EXISTS audit_runs (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
 status TEXT NOT NULL, report_path TEXT NOT NULL
);
"""


def remote_job_id(url: str | None) -> str | None:
    if not url:
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    parts = parsed.path.rstrip("/").split("/")
    if (parsed.scheme == "https" and parsed.hostname and len(parts) >= 3
            and parts[-2] in ("async", "data-delivery")
            and re.fullmatch(r"[A-Za-z0-9_-]+", parts[-1])):
        return parts[-1]
    return None


def next_task_display_id(db) -> str:
    # The caller holds the write transaction for both allocation and insertion.
    row = db.execute("SELECT next_number FROM task_display_counter WHERE singleton=1").fetchone()
    number = row[0]
    db.execute("UPDATE task_display_counter SET next_number=? WHERE singleton=1", (number + 1,))
    return f"GCRP-{number:06d}"


def migrate_task_ids(db):
    db.execute("BEGIN IMMEDIATE")
    db.execute("CREATE TABLE IF NOT EXISTS task_display_counter ("
               "singleton INTEGER PRIMARY KEY CHECK(singleton=1), next_number INTEGER NOT NULL)")
    db.execute("INSERT OR IGNORE INTO task_display_counter VALUES (1,1)")

    has_queue = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='job_queue'").fetchone()
    tables = ("tasks", "job_queue") if has_queue else ("tasks",)
    for table in tables:
        columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
        if "display_id" not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN display_id TEXT")
        db.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS idx_{table}_display_id ON {table}(display_id)")
        if table == "tasks" and "remote_job_id" not in columns:
            db.execute("ALTER TABLE tasks ADD COLUMN remote_job_id TEXT")
            jobs = db.execute("SELECT id, remote_url FROM tasks WHERE remote_url IS NOT NULL").fetchall()
            db.executemany("UPDATE tasks SET remote_job_id=? WHERE id=?",
                           [(remote_job_id(job["remote_url"]), job["id"]) for job in jobs])
    db.execute("CREATE INDEX IF NOT EXISTS idx_tasks_remote_job_id ON tasks(remote_job_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tasks_remote_url ON tasks(remote_url)")

    pending = " UNION ALL ".join(f"SELECT id, created_at, '{table}' AS task_table FROM {table} WHERE display_id IS NULL"
                                 for table in tables)
    for row in db.execute(pending + " ORDER BY created_at, task_table, id").fetchall():
        db.execute(f"UPDATE {row['task_table']} SET display_id=? WHERE id=?",
                   (next_task_display_id(db), row["id"]))

    if has_queue:
        db.execute("CREATE TABLE IF NOT EXISTS task_queue_links ("
                   "queue_job_id TEXT NOT NULL REFERENCES job_queue(id) ON DELETE CASCADE,"
                   "task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,"
                   "PRIMARY KEY (queue_job_id,task_id))")


class Store:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._queue_job = ContextVar("gcrp_queue_job", default=None)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            migrate_task_ids(db)
        location=self.root/"location.json"
        previous=json.loads(location.read_text()) if location.exists() else None
        if previous and previous["data_root"]!=str(self.root):
            from .relocation import relocate_metadata
            relocate_metadata(self.root,previous["data_root"])
        if not previous or previous["data_root"]!=str(self.root):
            atomic_json(location,{"data_root":str(self.root),"path_schema_version":1})

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.root / "gcrp.sqlite", timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def task(self, kind: str, fingerprint: str, detail: dict) -> dict:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tasks WHERE fingerprint=?", (fingerprint,)).fetchone()
            if row is None:
                row = self.create_task(db, kind, fingerprint, detail)
            self.link_queue_task(db, row["id"])
            return dict(row)

    def create_task(self, db, kind, fingerprint, detail):
        identity = str(uuid.uuid4())
        now = utc_now()
        db.execute("INSERT INTO tasks (id,kind,fingerprint,state,detail_json,created_at,updated_at,display_id) "
                   "VALUES (?,?,?,'planned',?,?,?,?)",
                   (identity, kind, fingerprint, json.dumps(detail, ensure_ascii=False), now, now,
                    next_task_display_id(db)))
        return db.execute("SELECT * FROM tasks WHERE id=?", (identity,)).fetchone()

    @contextmanager
    def for_queue_job(self, identity):
        token = self._queue_job.set(identity)
        try:
            yield
        finally:
            self._queue_job.reset(token)

    def link_queue_task(self, db, task_id):
        queue_id = self._queue_job.get()
        if queue_id is not None:
            db.execute("INSERT OR IGNORE INTO task_queue_links VALUES (?,?)", (queue_id, task_id))

    def get_task(self, identity):
        with self.connection() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=? OR display_id=?",
                             (identity, identity.upper())).fetchone()
        return dict(row) if row is not None else None

    def find_tasks(self, identity):
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM tasks WHERE id=? OR display_id=? OR remote_job_id=? OR remote_url=? "
                "ORDER BY created_at DESC,id", (identity, identity.upper(), identity, identity))]

    def request_counts(self, run_id):
        with self.connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='task_queue_links'").fetchone():
                return {}
            rows = db.execute("""WITH linked AS (
                SELECT DISTINCT l.task_id FROM task_queue_links l JOIN job_queue q ON q.id=l.queue_job_id
                WHERE q.run_id=?
            ) SELECT t.kind, COUNT(*) AS total,
                SUM(t.remote_url IS NOT NULL) AS confirmed,
                SUM(t.state='complete') AS saved,
                SUM(t.state='submission_uncertain') AS uncertain
            FROM linked JOIN tasks t ON t.id=linked.task_id GROUP BY t.kind""", (run_id,))
            return {row["kind"]: dict(row) for row in rows}

    def list_tasks(self, *, queue_id=None, run_id=None, lookup=None, kind=None, state=None, states=(),
                   limit=None, offset=0, sort_by_number=False):
        sql = "SELECT t.* FROM tasks t"
        filters = []
        args = []
        with self.connection() as db:
            if queue_id is not None:
                links = db.execute("SELECT 1 FROM sqlite_master WHERE name='task_queue_links'").fetchone()
                if links is None:
                    return []
                sql += " JOIN task_queue_links l ON t.id=l.task_id JOIN job_queue q ON q.id=l.queue_job_id"
                filters.append("(q.id=? OR q.display_id=?)")
                args.extend((queue_id, queue_id.upper()))
            if run_id is not None:
                filters.append("EXISTS (SELECT 1 FROM task_queue_links l JOIN job_queue q ON q.id=l.queue_job_id "
                               "WHERE l.task_id=t.id AND q.run_id=?)")
                args.append(run_id)
            if lookup:
                filters.append("(t.id=? OR t.display_id=? OR t.remote_job_id=? OR t.remote_url=?)")
                args.extend((lookup, lookup.upper(), lookup, lookup))
            if kind is not None:
                filters.append("t.kind=?")
                args.append(kind)
            if state is not None:
                filters.append("t.state=?")
                args.append(state)
            if states:
                filters.append("t.state IN (" + ",".join("?" for _ in states) + ")")
                args.extend(states)
            if filters:
                sql += " WHERE " + " AND ".join(filters)
            sql += (" ORDER BY CAST(SUBSTR(t.display_id,6) AS INTEGER) DESC,t.id" if sort_by_number
                    else " ORDER BY t.created_at DESC,t.id")
            if limit is not None:
                sql += " LIMIT ? OFFSET ?"
                args.extend((limit, offset))
            return [dict(row) for row in db.execute(sql, args)]

    def update_task(self, identity: str, state: str, **fields) -> None:
        allowed = {"remote_url", "result_path", "detail_json"}
        if not set(fields).issubset(allowed):
            raise ValueError("Unknown task fields")
        pairs = {"state": state, "updated_at": utc_now(), **fields}
        if "remote_url" in fields:
            pairs["remote_job_id"] = remote_job_id(fields["remote_url"])
        with self.connection() as db:
            db.execute("UPDATE tasks SET " + ", ".join(f"{k}=?" for k in pairs) + " WHERE id=?",
                       (*pairs.values(), identity))

    def release_unsent_claim(self, identity: str) -> None:
        with self.connection() as db:
            db.execute("UPDATE tasks SET state='planned',updated_at=? "
                       "WHERE id=? AND state='submitting' AND remote_url IS NULL", (utc_now(), identity))

    def register(self, path: Path, table: str, query: str | None,
                 rows: int | None = None, metadata: dict | None = None, *,
                 provider: str = "Gaia@AIP", release: str = "Gaia DR4") -> str:
        identity = str(uuid.uuid4())
        path=Path(path).resolve()
        checksum = digest_file(path)
        with self.connection() as db:
            existing = db.execute("SELECT id,sha256 FROM datasets WHERE path=?", (str(path),)).fetchone()
            if existing:
                if existing["sha256"] != checksum:
                    raise ValueError("Registered immutable input was modified")
                return existing["id"]
            db.execute("INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (identity, provider, release, table, query, utc_now(),
                        str(path.resolve()), checksum, rows,
                        json.dumps(metadata or {}, ensure_ascii=False)))
        return identity

