from __future__ import annotations

import hashlib
import json

from .config import PRIMARY_ACCOUNT
from .storage import utc_now


MANUAL_RETRY_REASON = "manual_submission_retry"


def manual_retry_fingerprint(fingerprint):
    return hashlib.sha256(f"{fingerprint}:manual-retry".encode()).hexdigest()


def prepare_tap_resubmission(store, previous_id):
    """Record one deliberate new attempt while retaining the original row."""
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        return _plan_retry(store, db, previous_id, MANUAL_RETRY_REASON)


def pending_tap_confirmations(store, job):
    """Only unresolved attempts linked to this interrupted queue entry."""
    if not job or job["state"] != "interrupted" or job["operation"] == "analyse":
        return []
    candidates = store.list_tasks(queue_id=job["id"], kind="tap", state="submission_uncertain")
    return [task for task in candidates if not task["remote_url"] and not tap_resubmission(store, task)]


def plan_resume_retry(store, db, run_id, previous_job_id, task_id):
    """Plan one confirmed retry inside the same transaction as its research job.

    Unlike a journal retry this is consumed only when ingestion reaches this
    query. A cancelled job cannot start a separate background POST.
    """
    latest = db.execute(
        "SELECT id, state, operation FROM job_queue WHERE run_id=? ORDER BY created_at DESC,id LIMIT 1",
        (run_id,),
    ).fetchone()
    if (not latest or latest["id"] != previous_job_id or latest["state"] != "interrupted"
            or latest["operation"] == "analyse" or not db.execute(
                "SELECT 1 FROM task_queue_links WHERE queue_job_id=? AND task_id=?",
                (previous_job_id,task_id),
            ).fetchone()):
        raise ValueError("Состояние исследования изменилось. Обновите карточку.")
    return _plan_retry(store, db, task_id, "confirmed_research_retry")


def _plan_retry(store, db, previous_id, reason):
    previous = db.execute("SELECT * FROM tasks WHERE (id=? OR display_id=?) AND kind='tap'",
                          (previous_id, previous_id.upper())).fetchone()
    if previous is None:
        raise ValueError("TAP-задание не найдено")
    key = manual_retry_fingerprint(previous["fingerprint"])
    linked = db.execute("SELECT * FROM tasks WHERE fingerprint=?", (key,)).fetchone()
    if linked is None:
        if previous["state"] != "submission_uncertain" or previous["remote_url"]:
            raise ValueError("Повтор доступен только для отправки с неподтверждённым исходом")
        detail = json.loads(previous["detail_json"])
        if not isinstance(detail.get("adql"), str) or not detail["adql"].strip():
            raise ValueError("В журнале отсутствует запрос для повторной отправки")
        detail.pop("manual_worker_error", None)
        detail.pop("last_archive_error", None)
        detail.update(
            retry_of=previous["id"],
            first_manual_retry_of=detail.get("first_manual_retry_of", previous["id"]),
            reason=reason,
            resubmitted_by_user_at=utc_now(),
            account_ref=PRIMARY_ACCOUNT,
        )
        linked = store.create_task(db, "tap", key, detail)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='task_queue_links'").fetchone():
        db.execute("INSERT OR IGNORE INTO task_queue_links SELECT queue_job_id,? "
                   "FROM task_queue_links WHERE task_id=?", (linked["id"], previous["id"]))
    return dict(linked)


def tap_resubmission(store, task):
    key = manual_retry_fingerprint(task["fingerprint"])
    with store.connection() as db:
        child = db.execute("SELECT * FROM tasks WHERE fingerprint=?", (key,)).fetchone()
        if child is not None:
            store.link_queue_task(db, child["id"])
    return dict(child) if child is not None else None


def claim_tap_submission(store, task_id):
    """Claim a pending POST before contacting the archive."""
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        result = db.execute(
            "UPDATE tasks SET state='submitting',updated_at=?,detail_json=json_set(detail_json,'$.account_ref',?) "
            "WHERE id=? AND remote_url IS NULL AND state IN ('planned','failed')",
            (utc_now(), PRIMARY_ACCOUNT, task_id),
        )
        task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return result.rowcount == 1, dict(task)
