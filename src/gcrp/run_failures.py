"""Small, shareable failure records. Never include exception text or user paths."""
from __future__ import annotations

import errno
import json
from pathlib import Path
import platform
import re

from . import __version__


def describe_exception(exc, step):
    info = {"step": step, "version": __version__, "system": platform.system()}
    for key in ("errno", "winerror", "status_code", "sqlite_errorcode"):
        value = getattr(exc, key, None)
        if type(value) is int:
            info[key] = value
    if str(exc) == "Insufficient local disk space":
        info["errno"] = errno.ENOSPC
    trace = exc.__traceback__
    while trace:
        module = trace.tb_frame.f_globals.get("__name__", "")
        if re.fullmatch(r"gcrp\.[a-z_]+", module):
            info["module"] = module
            info["line"] = trace.tb_lineno
        trace = trace.tb_next
    return info


def report_for(store, job, run):
    """Fixed fields only. Older jobs can have error data just in the request log."""
    summary = {"format": 1, "viewer_version": __version__, "system": platform.system(),
               "job": job["display_id"], "state": job["state"], "operation": job["operation"],
               "time": job["updated_at"], "retries": job.get("retries", 0), "retry_at": job.get("retry_at"),
               "error": job.get("error_type") or run.get("error_type")}
    with store.connection() as db:
        row = db.execute("SELECT info FROM job_failures WHERE job_id=?", (job["id"],)).fetchone()
        if row:
            summary.update(json.loads(row[0]))
        # Scope the failure to this attempt. Older, now successful tasks can
        # retain their last_archive_error for historical purposes.
        task = db.execute("""
            SELECT t.display_id, t.kind, t.state, json_extract(t.detail_json,'$.last_archive_error') AS failure
            FROM tasks t JOIN task_queue_links l ON l.task_id=t.id
            WHERE l.queue_job_id=? AND t.state!='complete'
              AND json_extract(t.detail_json,'$.last_archive_error.at')>=?
              AND json_extract(t.detail_json,'$.last_archive_error.at')<=?
            ORDER BY json_extract(t.detail_json,'$.last_archive_error.at') DESC LIMIT 1
        """, (job["id"], job["created_at"], job["updated_at"])).fetchone()
    if task:
        failure = json.loads(task["failure"])
        summary["request"] = {"job": task["display_id"], "service": task["kind"], "state": task["state"]}
        if failure.get("stage") in ("submit", "start", "recovery", "wait", "download", "cached_result"):
            summary["request"]["stage"] = failure["stage"]
        if type(failure.get("status_code")) is int:
            summary["request"]["status_code"] = failure["status_code"]
    from .research_progress import read_checkpoint
    stage = read_checkpoint(Path(run["folder"]) / "ingestion_progress.json").get("stage")
    if stage in ("starting", "positional", "supplemental", "images", "delivery", "normalizing"):
        summary["ingestion_checkpoint"] = stage
    return summary


def explain(info):
    kind = info["error"]
    request = info.get("request", {})
    http = info.get("status_code")
    if http is None and kind in ("ArchiveHTTPError", "IncompleteProducts"):
        http = request.get("status_code")
    if info["state"] == "cancelled":
        return "Получена команда паузы. Автоматический повтор выключен."
    if info.get("winerror") in (32, 33):
        return "Windows удерживает файл. Закройте программы, в которых открыты файлы исследования."
    if info.get("errno") == errno.ENOSPC or info.get("winerror") == 112 or info.get("sqlite_errorcode") == 13:
        return "Недостаточно места для записи. Освободите место на диске с данными GCRP."
    if info.get("winerror") == 206:
        return "Windows отклонила слишком длинный путь к файлу."
    if kind == "PermissionError":
        return "Нет доступа к локальному файлу. Проверьте права на папку данных и блокировку файла."
    if kind in ("MemoryError", "ArrowMemoryError", "_ArrayMemoryError"):
        return "Компьютеру не хватило оперативной памяти. Закройте другие программы перед продолжением."
    if http in (401, 403):
        return f"Gaia отклонила доступ (HTTP {http}). Проверьте профиль и доступ к заданию на исходном аккаунте."
    if http == 429:
        return "Gaia временно ограничила частоту запросов (HTTP 429). Дождитесь снятия ограничения."
    if http in (404, 410):
        return f"Задание или файл больше не доступен по сохранённому адресу (HTTP {http})."
    if http:
        return f"Ошибка ответа Gaia (HTTP {http})."
    if kind in ("ChunkedEncodingError", "ContentDecodingError", "BrokenStream", "SplitPage"):
        return "Соединение оборвалось при получении файла Gaia. Ранее проверенные пакеты сохранены."
    if kind in ("TransferInterrupted", "IncompleteProducts"):
        return "Не удалось полностью получить запрошенные данные. Проверьте список недостающих таблиц."
    if kind in ("Timeout", "ReadTimeout", "ConnectTimeout", "ConnectionError", "SSLError", "ProxyError"):
        return "Не удалось завершить обмен с архивом Gaia. Проверьте подключение к интернету."
    if kind in ("IncompleteResult", "ArrowInvalid"):
        return "Данные не прошли проверку целостности или числа строк. Непроверенный результат не принят."
    if kind == "ArchiveJobError":
        return "Архив не завершил задание. Подробности доступны в журнале «Запросы Gaia»."
    return "Не удалось закончить этап. Скачайте диагностику, чтобы выяснить причину."
