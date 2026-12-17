from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
import threading
import uuid

from .archive import Archive, Cancelled, process_planned_tap_resubmission
from .research import Research
from .storage import migrate_task_ids, next_task_display_id, utc_now
from .tap_attempts import plan_resume_retry
from . import series
from .transfer import TransferInterrupted
from .run_failures import describe_exception


SCHEMA="""
CREATE TABLE IF NOT EXISTS job_queue (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES research_runs(id),
 operation TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL, error_type TEXT,
 CHECK(operation IN ('ingest','analyse','full'))
);
CREATE TABLE IF NOT EXISTS job_retries (
 job_id TEXT PRIMARY KEY REFERENCES job_queue(id) ON DELETE CASCADE,
 retries INTEGER NOT NULL CHECK(retries>=0), retry_at TEXT
);
CREATE TABLE IF NOT EXISTS job_failures (
 job_id TEXT PRIMARY KEY REFERENCES job_queue(id) ON DELETE CASCADE,
 info TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_active_job ON job_queue(run_id)
 WHERE state IN ('queued','running');
"""

QUEUE_WITH_CLUSTER = """
SELECT q.*, COALESCE(s.retry_at,b.retry_at) AS retry_at,
 COALESCE(s.retries,b.retries,0) AS retries,r.cluster_id, c.primary_name AS cluster_name FROM job_queue q
JOIN research_runs r ON r.id=q.run_id
JOIN clusters c ON c.id=r.cluster_id
LEFT JOIN series_items s ON s.run_id=q.run_id
LEFT JOIN job_retries b ON b.job_id=q.id
"""


class IncompleteProducts(RuntimeError):pass


class Queue:
    def __init__(self,research:Research):
        self.research=research;self.store=research.store
        with self.store.connection() as db:
            db.executescript(SCHEMA + series.SCHEMA)
            migrate_task_ids(db)

    def enqueue(self,run_id,operation="full", *, retry_tap=None):
        self.research.get(run_id)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing=db.execute("SELECT id FROM job_queue WHERE run_id=? AND state IN ('queued','running')",(run_id,)).fetchone()
            if existing:return existing[0]
            if retry_tap is not None:
                if operation not in ("ingest", "full"):
                    raise ValueError("Повтор TAP возможен только при загрузке.")
                plan_resume_retry(self.store, db, run_id, *retry_tap)
            db.execute("UPDATE series_items SET retry_at=NULL,started_at=NULL WHERE run_id=?",(run_id,))
            return self.insert_job(db,run_id,operation)

    @staticmethod
    def insert_job(db,run_id,operation):
        identity=str(uuid.uuid4());now=utc_now()
        db.execute("DELETE FROM research_archive WHERE run_id=?", (run_id,))
        db.execute("INSERT INTO job_queue (id,run_id,operation,state,created_at,updated_at,display_id) "
                   "VALUES (?,?,?,'queued',?,?,?)",
                   (identity,run_id,operation,now,now,next_task_display_id(db)))
        return identity

    def list(self, *, limit=None, states=(), run_id=None):
        sql = QUEUE_WITH_CLUSTER
        args = []
        filters = []
        if run_id is not None:
            filters.append("q.run_id=?")
            args.append(run_id)
        if states:
            filters.append("q.state IN (" + ",".join("?" for _ in states) + ")")
            args.extend(states)
        if filters:
            sql += " WHERE " + " AND ".join(filters)
        sql += " ORDER BY q.created_at DESC,q.rowid DESC"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        with self.store.connection() as db:
            return [dict(row) for row in db.execute(sql, args)]

    def get(self, identity):
        with self.store.connection() as db:
            row = db.execute(QUEUE_WITH_CLUSTER + " WHERE q.id=? OR q.display_id=?",
                             (identity, identity.upper())).fetchone()
        return dict(row) if row is not None else None

    def has_active(self,run_id):
        with self.store.connection() as db:
            return db.execute("SELECT 1 FROM job_queue WHERE run_id=? AND state IN ('queued','running')",
                              (run_id,)).fetchone() is not None

    def cancel(self,identity):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT id,run_id FROM job_queue WHERE (id=? OR display_id=?) AND state IN ('queued','running')",
                           (identity,identity.upper())).fetchone()
            if not row:return
            self._clear_delay(db,*row)
            db.execute("UPDATE job_queue SET state='cancelled',updated_at=? "
                       "WHERE (id=? OR display_id=?) AND state IN ('queued','running')",
                       (utc_now(), identity, identity.upper()))

    @staticmethod
    def _clear_delay(db,job_id,run_id):
        db.execute("UPDATE job_retries SET retry_at=NULL WHERE job_id=?", (job_id,))
        db.execute("UPDATE series_items SET retry_at=NULL WHERE run_id=?", (run_id,))

    def retry_now(self,identity):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT id,run_id FROM job_queue WHERE id=? AND state='queued'",(identity,)).fetchone()
            if row:self._clear_delay(db,*row)

    def is_cancelled(self,identity):
        with self.store.connection() as db:
            return db.execute("SELECT state FROM job_queue WHERE id=?",(identity,)).fetchone()[0]=="cancelled"

    def work_one(self,settings):
        if process_planned_tap_resubmission(settings,self.store):return True
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("""SELECT q.* FROM job_queue q LEFT JOIN series_items s ON q.run_id=s.run_id
                LEFT JOIN job_retries b ON b.job_id=q.id
                WHERE q.state='queued' AND COALESCE(s.retry_at,b.retry_at,'')<=?
                ORDER BY q.created_at,q.rowid LIMIT 1""",(utc_now(),)).fetchone()
            if not row:return False
            job=dict(row)
            db.execute("UPDATE job_retries SET retry_at=NULL WHERE job_id=?", (job["id"],))
            db.execute("UPDATE series_items SET started_at=COALESCE(started_at,?),retry_at=NULL WHERE run_id=?",
                       (utc_now(),job["run_id"]))
            db.execute("UPDATE job_queue SET state='running',updated_at=? WHERE id=?",(utc_now(),job["id"]))
        downloading=False
        transient=None
        archive=None
        failure=None
        step="start"
        try:
            def check_active():
                if self.is_cancelled(job["id"]):raise Cancelled("Paused between archive requests; checkpoint retained")
            archive=Archive(settings,self.store,before_request=check_active)
            run=self.research.get(job["run_id"])
            data_ready=(run["state"] in ("data_ready","analysing","analysed_unvalidated")
                        and (Path(run["folder"])/"normalized.parquet").is_file())
            with self.store.for_queue_job(job["id"]):
                if job["operation"]=="ingest" or (job["operation"]=="full" and not data_ready):
                    downloading=True
                    step="ingest"
                    result=self.research.ingest(job["run_id"],archive)
                    if result and result.get("retryable_incomplete"):
                        raise TransferInterrupted("Temporary failure in a requested table")
                    downloading=False
                    if self.research.get(job["run_id"])["state"]=="data_ready_partial":
                        raise IncompleteProducts("Resume the requested products before final analysis")
                if self.is_cancelled(job["id"]):raise Cancelled()
                if job["operation"] in ("analyse","full"):
                    step="analyse"
                    self.research.analyse(job["run_id"])
            state,error="complete",None
        except Exception as exc:
            state="cancelled" if isinstance(exc,Cancelled) else "interrupted"
            error=type(exc).__name__
            if state=="interrupted":
                failure=describe_exception(exc,step)
            if downloading and state=="interrupted":
                transient=exc
        finally:
            if archive is not None:archive.session.close()
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if transient is not None and series.retry_later(db,job,transient):
                state="queued"
            changed=db.execute("UPDATE job_queue SET state=?,updated_at=?,error_type=? WHERE id=? AND state='running'",
                               (state,utc_now(),error,job["id"])).rowcount
            if changed and failure:
                db.execute("INSERT OR REPLACE INTO job_failures(job_id,info) VALUES(?,?)",
                           (job["id"],json.dumps(failure)))
                # Some failures (e.g. creating the first checkpoint) precede
                # Research.ingest's own state transition. Never strand the run.
                db.execute("""UPDATE research_runs SET state='interrupted',updated_at=?,error_type=?
                              WHERE id=? AND state IN ('planned','downloading','normalizing','analysing')""",
                           (utc_now(),error,job["run_id"]))
        return True


class Worker:
    """Single local worker, durable queue; file lock also excludes CLI workers."""
    def __init__(self,queue,settings):
        self.queue=queue;self.settings=settings;self.stop=threading.Event();self.lock=None
        self.waiting_for_worker = threading.Event()
        self.settings_lock = threading.Lock()
        self.thread=threading.Thread(target=self.loop,daemon=True,name="gcrp-worker")

    def update_settings(self, settings):
        with self.settings_lock:
            self.settings = settings

    def acquire(self):
        lock=(self.queue.store.root/"worker.lock").open("a+b")
        try:
            import os
            if os.name=="nt":
                import msvcrt
                lock.seek(0,os.SEEK_END)
                if not lock.tell():
                    lock.write(b"0");lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            lock.close()
            return False
        try:
            with self.queue.store.connection() as db:
                now=utc_now()
                db.execute("UPDATE job_queue SET state='queued',updated_at=? WHERE state='running'",(now,))
                db.execute("""UPDATE research_runs SET state='interrupted',updated_at=?,error_type='Cancelled'
                    WHERE state IN ('downloading','normalizing','analysing') AND
                    (SELECT state FROM job_queue WHERE run_id=research_runs.id
                     ORDER BY created_at DESC,id LIMIT 1)='cancelled' AND NOT EXISTS (
                        SELECT 1 FROM job_queue WHERE run_id=research_runs.id AND state IN ('queued','running'))""",(now,))
        except BaseException:
            lock.close()
            raise
        self.lock=lock
        self.waiting_for_worker.clear()
        return True

    def loop(self):
        try:
            while not self.stop.is_set():
                try:
                    if self.lock is None:
                        if self.stop.wait(2):return
                        if not self.acquire():continue
                    with self.settings_lock:
                        settings = self.settings
                    if not self.queue.work_one(settings):self.stop.wait(2)
                except sqlite3.OperationalError:
                    # All synchronous work has unwound. Reacquire the exclusive
                    # lock before recovering a job whose final commit failed.
                    logging.warning("Queue storage unavailable, retrying acquisition")
                    self.waiting_for_worker.set()
                    if self.lock is not None:
                        self.lock.close()
                        self.lock=None
                    self.stop.wait(3)
        finally:
            if self.lock is not None:
                self.lock.close()
                self.lock=None

    def start(self):
        if not self.acquire():
            self.waiting_for_worker.set()
        self.thread.start()
        return self
