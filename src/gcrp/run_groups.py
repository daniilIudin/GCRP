"""Research list organisation, independent of scientific state and TAP status."""
from .storage import utc_now

GROUPS = ("Активные", "Готовые", "Остановленные", "Архивированные")
ALL = "Все"
IN_PROGRESS = {"downloading", "normalizing", "analysing"}


def group_for(run, job):
    status = (job or {}).get("state")
    if status in ("queued", "running") or (status is None and run["state"] in IN_PROGRESS):
        return GROUPS[0]
    if run.get("archived_at"):
        return GROUPS[3]
    if run["state"] == "analysed_unvalidated":
        return GROUPS[1]
    return GROUPS[2]


def grouped(runs, jobs):
    groups = {key: [] for key in GROUPS}
    for run in sorted(runs, key=lambda r: r["created_at"], reverse=True):
        groups[group_for(run, jobs.get(run["id"]))].append(run)
    return groups


def archive_run(queue, identity, archived):
    """Only a list marker changes. Recheck activity under the worker's write lock."""
    with queue.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if not archived:
            db.execute("DELETE FROM research_archive WHERE run_id=?", (identity,))
            return
        row = db.execute("SELECT state FROM research_runs WHERE id=?", (identity,)).fetchone()
        if not row:
            raise ValueError("Исследование не найдено.")
        if row["state"] in IN_PROGRESS or db.execute(
            "SELECT 1 FROM job_queue WHERE run_id=? AND state IN ('queued','running')", (identity,)
        ).fetchone():
            raise ValueError("Подождите, пока исследование завершится или остановится.")
        db.execute("INSERT OR IGNORE INTO research_archive(run_id,archived_at) VALUES (?,?)",
                   (identity,utc_now()))
