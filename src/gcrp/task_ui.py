from __future__ import annotations

import csv
import io
import json
import re
from urllib.parse import urlsplit

import streamlit as st

from .display_preferences import REQUEST_COLUMNS, format_display_time, load_request_columns, save_request_columns
from .tap_attempts import prepare_tap_resubmission, tap_resubmission


TYPES = {"tap": "Gaia TAP", "data_delivery": "Data Delivery"}
STATES = {
    "planned": "Подготовлено",
    "queued": "В очереди",
    "running": "Выполняется",
    "submitting": "Отправляется",
    "submitted": "Принято архивом",
    "pending": "Ожидает запуска",
    "executing": "Выполняется",
    "completed": "Готово на сервере",
    "complete": "Завершено",
    "submission_uncertain": "Отправка не подтверждена",
    "interrupted": "Прервано",
    "cancelled": "Остановлено",
    "recovered": "Связь с заданием восстановлена",
    "aborted": "Остановлено архивом",
    "failed": "Ошибка",
    "error": "Ошибка архива",
    "unknown": "Состояние неизвестно",
    "held": "Удерживается архивом",
    "suspended": "Приостановлено архивом",
}
TASK_TYPES = {"Все": None, "Gaia TAP": "tap", "Data Delivery": "data_delivery"}
EXPORT_COLUMNS = (*REQUEST_COLUMNS,"Таблица Gaia","Шаг последнего сбоя","HTTP","Причина сбоя","RUNID")
FAILURE_STAGES = {"submit":"Отправка запроса","start":"Запуск принятого задания","recovery":"Поиск задания по RUNID",
                  "wait":"Ожидание задания","download":"Сохранение результата","cached_result":"Проверка локального файла"}
FAILURE_REASONS = {"upload_missing":"Gaia потеряла загруженную таблицу ID",
                   "server_timeout":"Истекло время выполнения на Gaia"}
STATUS_GROUPS = {
    "Все": (),
    "В работе": ("planned", "queued", "running", "submitting", "submitted", "pending", "executing", "completed", "recovered"),
    "Требуют внимания": ("submission_uncertain", "interrupted", "failed", "error", "unknown", "held", "suspended"),
    "Отправка не подтверждена": ("submission_uncertain",),
    "Завершённые": ("complete",),
    "Остановленные": ("cancelled", "aborted"),
}


def _focus(lookup_key, display_id):
    st.session_state[lookup_key] = display_id


def _provider_label(task):
    return "ID в Gaia TAP" if task["kind"]=="tap" else "ID в Data Delivery"


def _show_retry(store, task, detail, lookup_key, allow_retry):
    previous = store.get_task(detail["retry_of"]) if detail.get("retry_of") else None
    if previous:
        display_id=previous["display_id"]
        st.button(f"Открыть исходную попытку {display_id}", on_click=_focus, args=(lookup_key, display_id))

    replacement=tap_resubmission(store,task)
    if task["state"]=="submission_uncertain" and replacement is None:
        st.warning("Архив мог принять исходный запрос. Повтор создаст отдельное задание.")
        if detail.get("adql") and st.button("Переотправить как новую",key=f'retry-{task["display_id"]}',disabled=not allow_retry):
            try:
                replacement=prepare_tap_resubmission(store,task["display_id"])
            except ValueError as exc:
                st.warning(str(exc))
    if replacement:
        display_id=replacement["display_id"]
        state=STATES.get(replacement["state"], replacement["state"])
        st.caption(f"Новая попытка {display_id} · {state}")
        st.button(f"Открыть новую попытку {display_id}", on_click=_focus, args=(lookup_key, display_id))


def _show_remote(store, task, lookup_key, allow_retry):
    left,right=st.columns(2)
    left.caption("ID в GCRP")
    left.code(task["display_id"],language=None)
    right.caption(_provider_label(task))
    if task["remote_job_id"]:
        right.code(task["remote_job_id"],language=None)
    else:
        right.write("Ещё не получен")

    detail=json.loads(task["detail_json"])
    if task["kind"]=="tap":
        st.subheader("Запрос")
        if detail.get("adql"):
            st.code(detail["adql"],language="sql")
        else:
            st.caption("Текст запроса отсутствует в журнале.")
        _show_retry(store,task,detail,lookup_key,allow_retry)
    if detail.get("product"):
        st.caption(f'Продукт Gaia · {detail["product"]}')
    if detail.get("manual_worker_error"):
        st.warning("Обработка отдельной попытки прервалась.")
    if failure:=detail.get("last_archive_error"):
        stage=FAILURE_STAGES.get(failure["stage"],failure["stage"])
        reason=FAILURE_REASONS.get(failure.get("reason"),failure.get("type"))
        status=f'HTTP {failure["status_code"]}' if failure.get("status_code") else None
        st.caption(" · ".join(part for part in ("Последний сбой",stage,status,reason) if part))

    url=task.get("remote_url")
    if url:
        parsed=urlsplit(url)
        if parsed.scheme=="https" and parsed.netloc=="gaia.aip.de":
            st.link_button("Открыть задание в Gaia@AIP",url)
    with st.expander("Технические сведения"):
        st.caption("UUID записи")
        st.code(task["id"],language=None)
        if task["kind"]=="tap":
            st.caption("Метка RUNID для восстановления")
            st.code("GCRP-"+task["id"],language=None)


def _select_columns(root, scope):
    key = f"gaia-request-columns-{scope}"

    def save_columns():
        try:
            save_request_columns(root, st.session_state[key])
        except OSError:
            st.session_state["request_columns_save_error"] = True

    with st.popover("Столбцы", icon=":material/view_column:"):
        selected = st.multiselect("Показывать столбцы", REQUEST_COLUMNS, default=load_request_columns(root),
                                  key=key, on_change=save_columns)
        if st.session_state.pop("request_columns_save_error", False):
            st.warning("Не удалось сохранить столбцы. Выбор действует в текущем сеансе.")
        return [name for name in REQUEST_COLUMNS if name in selected]


def _request_row(row, time_style=None):
    return {"ID в GCRP": row["display_id"], "Служба": TYPES.get(row["kind"], row["kind"]),
            "Статус": STATES.get(row["state"], row["state"]),
            "ID в Gaia TAP": row["remote_job_id"] if row["kind"] == "tap" else None,
            "ID в Data Delivery": row["remote_job_id"] if row["kind"] == "data_delivery" else None,
            "Обновлено": format_display_time(row["updated_at"], time_style) if time_style else row["updated_at"]}


def requests_csv(store, filters):
    target = io.StringIO(newline="")
    writer = csv.DictWriter(target, fieldnames=EXPORT_COLUMNS)
    writer.writeheader()
    for row in store.list_tasks(**filters):
        detail=json.loads(row["detail_json"])
        failure=detail.get("last_archive_error",{})
        match=re.search(r"\bFROM\s+(gaiadr4\.\w+)",detail.get("adql",""),re.I)
        writer.writerow({**_request_row(row),"Таблица Gaia":match[1] if match else detail.get("product"),
                         "Шаг последнего сбоя":FAILURE_STAGES.get(failure.get("stage")),
                         "HTTP":failure.get("status_code"),
                         "Причина сбоя":FAILURE_REASONS.get(failure.get("reason"),failure.get("type")),
                         "RUNID":"GCRP-"+row["id"] if row["kind"]=="tap" else detail.get("run_id")})
    return target.getvalue().encode("utf-8-sig")


def _turn_page(key, direction):
    st.session_state[key] += direction


def show_requests(store, run_id=None, *, time_style="numeric", allow_retry=True):
    scope = run_id or "archive"
    lookup_key = f"gaia-request-lookup-{scope}"
    search, kind_control, state_control = st.columns([2, 1, 1])
    lookup = search.text_input("Поиск запроса", placeholder="Номер GCRP или ID в Gaia",
                               key=lookup_key).strip()
    task_type = kind_control.selectbox("Служба", list(TASK_TYPES), key=f"gaia-request-kind-{scope}",
                                      disabled=bool(lookup))
    status = state_control.selectbox("Статус", list(STATUS_GROUPS), key=f"gaia-request-status-{scope}",
                                     disabled=bool(lookup))
    columns = _select_columns(store.root, scope)
    filters = dict(run_id=run_id, lookup=lookup, kind=None if lookup else TASK_TYPES[task_type],
                   states=() if lookup else STATUS_GROUPS[status], sort_by_number=True)
    page_key = f"gaia-request-page-{scope}"
    filter_key = f"gaia-request-filters-{scope}"
    if st.session_state.get(filter_key) != filters:
        st.session_state[page_key] = 0
        st.session_state[filter_key] = filters
    page = st.session_state[page_key]
    entries = store.list_tasks(**filters, limit=101, offset=page * 100)
    if not entries and page:
        st.session_state[page_key] = page = 0
        entries = store.list_tasks(**filters, limit=101)
    if not entries:
        st.info("Запросы по этим условиям не найдены.")
        return
    has_more = len(entries) > 100
    entries = entries[:100]
    if columns:
        rows = [_request_row(row, time_style) for row in entries]
        with st.container(key="gaia-request-table"):
            st.dataframe([{column: row[column] for column in columns} for row in rows],
                         hide_index=True, width="stretch")
    else:
        st.caption("Выберите видимые столбцы в меню «Столбцы».")
    if page or has_more:
        back, position, forward = st.columns([1, 2, 1], vertical_alignment="center")
        back.button("Предыдущая страница", disabled=page == 0, key=f"prev-{scope}",
                    on_click=_turn_page, args=(page_key, -1))
        position.caption(f"Запросы {page * 100 + 1}–{page * 100 + len(entries)} · по номеру GCRP")
        forward.button("Следующая страница", disabled=not has_more, key=f"next-{scope}",
                       on_click=_turn_page, args=(page_key, 1))
    st.download_button("Скачать выборку CSV", data=lambda: requests_csv(store, filters),
                       file_name="gcrp-requests.csv", mime="text/csv", key=f"gaia-request-export-{scope}",
                       icon=":material/download:", on_click="ignore")
    by_id = {row["display_id"]: row for row in entries}
    if lookup and len(by_id) == 1:
        selected = next(iter(by_id))
    else:
        selected = st.selectbox("Открыть запрос", list(by_id), index=None, placeholder="Выберите внутренний номер",
                                key=f"gaia-request-select-{scope}-{page}")
    if selected is not None:
        task = by_id[selected]
        st.caption(STATES.get(task["state"], task["state"]))
        _show_remote(store,task,lookup_key,allow_retry)
