"""Durable groups of normal GCRP research runs. One queue, one worker."""
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
import json
import shutil
import uuid

from .archive import temporary_archive_error
from .transfer import TransferInterrupted
from .cluster_identity import select_references, saved_review
from .fast_models import BUNDLE, references_available, fold_for
from .geometry import default_region
from .research_progress import research_progress
from .storage import utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS research_series (
 id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS series_items (
 series_id TEXT NOT NULL REFERENCES research_series(id) ON DELETE CASCADE,
 run_id TEXT UNIQUE NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
 ordinal INTEGER NOT NULL, started_at TEXT, retries INTEGER NOT NULL DEFAULT 0,
 retry_at TEXT, PRIMARY KEY(series_id,ordinal)
);
"""
DELAYS = (60, 300, 900)


def resolve(catalogue, text):
    items, errors, seen = [], [], set()
    for name in text.replace(",","\n").replace(";","\n").splitlines():
        if not name.strip():
            continue
        try:
            obj = catalogue.resolve_exact(name.strip())
            cluster = catalogue.get(obj["id"])
            if cluster["id"] in seen:
                continue
            region = default_region(cluster)
        except (KeyError,ValueError):
            errors.append(name.strip())
            continue
        seen.add(cluster["id"])
        items.append((cluster,region))
    return items, errors


def model_plan(items, requested):
    import numpy as np
    if not requested:
        raise ValueError("Выберите хотя бы одну модель.")
    manifest = None
    if set(requested)-{"xd"}:
        with np.load(BUNDLE,allow_pickle=False) as file:
            manifest=json.loads(str(file["manifest"]))
    rows=[]
    for cluster,region in items:
        trees = (manifest is not None and references_available(select_references(cluster.get("literature",[])))
                 and fold_for(vars(region),manifest) is not None)
        names = [key for key in requested if trees or key=="xd"]
        rows.append((cluster,region,names))
    return rows


def create_series(queue, plan, title, identity):
    """Publish jobs together. A duplicate submit returns the same group."""
    if not plan or any(not names for _,_,names in plan):
        raise ValueError("Для каждого объекта нужна доступная модель.")
    if len({c["id"] for c,_,_ in plan})!=len(plan):
        raise ValueError("Скопление повторяется.")
    created = []
    try:
        with queue.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM research_series WHERE id=?",(identity,)).fetchone():
                return identity
            db.execute("INSERT INTO research_series VALUES (?,?,?)",(identity,title.strip() or "Серия",utc_now()))
            for i,(cluster,region,names) in enumerate(plan):
                if db.execute("""SELECT 1 FROM research_runs r JOIN job_queue q ON q.run_id=r.id
                     WHERE r.cluster_id=? AND q.state IN ('queued','running')""",(cluster["id"],)).fetchone():
                    raise ValueError(f"{cluster['primary_name']} уже исследуется. Уберите его из списка.")
                run_id = str(uuid.uuid4())
                queue.research.create(cluster["id"],region,products=[],positional=["gaia_source"],
                        associations=False,mode="basic",model={"models":names},_transaction=(db,run_id,created))
                db.execute("INSERT INTO series_items(series_id,run_id,ordinal) VALUES(?,?,?)",(identity,run_id,i))
                queue.insert_job(db,run_id,"full")
    except Exception:
        for directory in created:
            shutil.rmtree(directory,ignore_errors=True)
        raise
    return identity


def retry_later(db, job, error):
    """Never repeat an ambiguous submission or an analysis failure."""
    if not (temporary_archive_error(error) or isinstance(error,TransferInterrupted)):
        return False
    row=db.execute("""SELECT COALESCE(s.retries,b.retries,0),s.series_id FROM job_queue q
        LEFT JOIN series_items s ON s.run_id=q.run_id LEFT JOIN job_retries b ON b.job_id=q.id
        WHERE q.id=? AND q.state='running' AND q.operation IN ('ingest','full')""",(job["id"],)).fetchone()
    if not row or row[0]>=len(DELAYS):
        return False
    if db.execute("""SELECT 1 FROM tasks t JOIN task_queue_links l ON l.task_id=t.id
        WHERE l.queue_job_id=? AND t.state IN ('submitting','submission_uncertain')""",(job["id"],)).fetchone():
        return False
    when=datetime.fromisoformat(utc_now())+timedelta(seconds=DELAYS[row[0]])
    if row[1] is not None:
        db.execute("UPDATE series_items SET retry_at=?,retries=retries+1 WHERE run_id=?",(when.isoformat(),job["run_id"]))
    else:
        db.execute("""INSERT INTO job_retries(job_id,retries,retry_at) VALUES (?,?,?)
            ON CONFLICT(job_id) DO UPDATE SET retries=excluded.retries,retry_at=excluded.retry_at""",
            (job["id"],row[0]+1,when.isoformat()))
    return True


def pause(queue, identity):
    with queue.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""UPDATE job_queue SET state='cancelled', updated_at=? WHERE state IN ('running','queued')
            AND run_id IN (SELECT run_id FROM series_items WHERE series_id=?)""",(utc_now(),identity))
        db.execute("UPDATE series_items SET retry_at=NULL WHERE series_id=?",(identity,))


def resume(queue, identity):
    with queue.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("""SELECT s.run_id FROM series_items s JOIN research_runs r ON r.id=s.run_id
            WHERE s.series_id=? AND r.state!='analysed_unvalidated'
            AND NOT EXISTS(SELECT 1 FROM research_archive a WHERE a.run_id=s.run_id) AND
            (SELECT state FROM job_queue WHERE run_id=s.run_id ORDER BY created_at DESC,rowid DESC LIMIT 1)='cancelled'
            AND NOT EXISTS(SELECT 1 FROM job_queue q JOIN research_runs other ON other.id=q.run_id
                WHERE other.cluster_id=r.cluster_id AND q.state IN ('queued','running'))
            ORDER BY s.ordinal""",(identity,)).fetchall()
        for row in rows:
            db.execute("UPDATE series_items SET started_at=NULL,retry_at=NULL WHERE run_id=?",(row[0],))
            queue.insert_job(db,row[0],"full")
        return len(rows)


def series_status(queue, identity):
    with queue.store.connection() as db:
        rows = [dict(row) for row in db.execute("""SELECT s.*,r.state,r.folder,r.config_json,r.cluster_id,a.archived_at,
          c.primary_name,q.state AS job_state,q.updated_at AS job_updated,q.display_id,q.error_type
          FROM series_items s JOIN research_runs r ON r.id=s.run_id JOIN clusters c ON c.id=r.cluster_id
          LEFT JOIN research_archive a ON a.run_id=s.run_id
          JOIN job_queue q ON q.id=(SELECT j.id FROM job_queue j WHERE j.run_id=s.run_id
             ORDER BY j.created_at DESC,j.rowid DESC LIMIT 1)
          WHERE s.series_id=? ORDER BY s.ordinal""",(identity,))]
    times=[]
    for r in rows:
        job=r["job_state"]
        r["ratio"]=0.
        if job=="complete" and r["state"]=="analysed_unvalidated":
            r["ratio"]=1.
            r["label"]=("Проверьте членство" if saved_review(Path(r["folder"])).get("status")=="failed_scientific_check"
                        else "Результаты готовы")
            if r["started_at"] and not r["retries"]:
                elapsed=(datetime.fromisoformat(r["job_updated"])-datetime.fromisoformat(r["started_at"])).total_seconds()
                if elapsed>0:times.append(elapsed)
        elif job in ("complete","running") or r["state"]!="planned":
            p=research_progress(queue.store.root,{**r,"id":r["run_id"]},{"state":job,"operation":"full"})
            r["ratio"]=p.overall
            r["label"]=p.label
        else:
            r["label"]="В очереди"
        if job=="cancelled":
            r["label"]="Приостановлено"
            if r["archived_at"]:
                r["label"]="В архиве"
                r["job_state"]="archived"
        if job=="interrupted":r["label"]="Требует внимания"
        if job=="queued" and r["retry_at"]:
            minutes=max(0,(datetime.fromisoformat(r["retry_at"])-datetime.fromisoformat(utc_now())).total_seconds()/60)
            r["label"]=f"Ожидает повтора · {minutes:.1f} мин"
    counts=Counter(r["job_state"] for r in rows)
    active=[r for r in rows if r["job_state"] in ("queued","running")]
    eta=None
    if times and active and not any(r["retry_at"] for r in active):
        eta=median(times)*sum(1-r["ratio"] for r in active)
    return rows,counts,sum(r["ratio"] for r in rows)/max(1,len(rows)),eta
