from __future__ import annotations

import json
from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

from .catalogue_ui import cluster_input
from .chart_guide import PROGRESS_GUIDE
from .display_preferences import format_display_time
from .research_progress import PHASES, research_progress, read_checkpoint
from .workspace_ui import format_count, metric_strip
from .tap_attempts import pending_tap_confirmations
from .run_groups import ALL, GROUPS, IN_PROGRESS, archive_run, grouped


PAGE_SIZE = 8
PHASE_COLORS = ("#6DD9CD", "#85B2FC", "#BBA8F5")
PHASE_TRACKS = ("#24434C", "#2C3B58", "#443D63")
PHASE_LABELS = {"complete": "Готово", "running": "В работе", "partial": "Частично", "pending": "Ожидает",
                "stopped": "На паузе", "retry": "Автоповтор", "interrupted": "Сбой", "queued": "В очереди"}


def _format_rows(value):
    return f"{value:,}".replace(",", "\u202f")


def show_failure(store, job, run, *, network_panel, uncertain=False):
    """Keep pause, scheduled retry, and final interruption visibly distinct."""
    from .run_failures import explain, report_for
    info = report_for(store, job, run)
    if job["state"] == "cancelled":
        st.info(explain(info))
        return
    if not uncertain and job["state"] != "queued":
        st.warning(explain(info))
    if network_panel:
        return
    parts = [job["display_id"]]
    if info["error"]:
        parts.append(info["error"])
    if info.get("winerror") is not None:
        parts.append(f'Windows {info["winerror"]}')
    if info.get("request"):
        parts.append("Запрос " + info["request"]["job"])
    st.caption(" · ".join(parts))
    st.download_button("Скачать диагностику", json.dumps(info, ensure_ascii=False, indent=2).encode("utf-8"),
                       file_name=f'{job["display_id"]}-diagnostics.json', mime="application/json",
                       key="diagnosis-"+job["id"], on_click="ignore",icon=":material/bug_report:",
                       help="Версии, этап, коды ошибок и местные номера. Без токена, путей и данных звёзд.")


def show_unconfirmed_tap(store, job, *, network_panel, external_worker):
    """Return a specific retry only after local, explicit confirmation."""
    pending = pending_tap_confirmations(store, job)
    if not pending:
        return False, None
    task = pending[0]
    if len(pending) > 1 and not network_panel:
        by_number = {row["display_id"]: row for row in pending}
        number = st.selectbox("Запрос без подтверждения", list(by_number),
                              key=f"unconfirmed-{job['id']}")
        task = by_number[number]
    detail = json.loads(task["detail_json"])
    error = detail.get("last_archive_error") or {}
    status = error.get("status_code")
    query = detail.get("adql", "")
    count = query.startswith("SELECT COUNT(*) AS verified_n FROM ")
    what = "Контроль числа строк" if count else "Запрос к Gaia"
    suffix = f" · HTTP {status}" if isinstance(status, int) else ""
    st.warning(f"{what} · {task['display_id']}{suffix}. Gaia не подтвердила приём запроса.")
    if count:
        st.write("Осталось сверить количество строк с архивом. Сохранённые части таблицы будут проверены по контрольным суммам.")
    if network_panel:
        st.info("Повторная отправка доступна в карточке исследования на основном компьютере.")
        return True, None
    st.caption("Можно снова поискать исходное задание в Gaia. Если ответа по-прежнему нет, "
               "отправьте запрос заново. Архив мог принять первую отправку, поэтому возможен дубликат.")
    if query:
        with st.expander("Какой запрос будет отправлен"):
            st.code(query, language="sql")
        label = "Повторить сверку и продолжить" if count else "Переотправить запрос и продолжить"
        if st.button(label, key=f"resume-tap-{task['id']}", disabled=external_worker):
            return True, (job["id"], task["id"])
    return True, None


def show_partial_download(datasets):
    positional = datasets.get("positional", {})
    products = datasets.get("products", {})
    saved_main = sum(item.get("status") == "complete" for item in positional.values())
    saved_products = sum(item.get("status") == "complete" for item in products.values())
    pending = {name: item for entries in (positional, products) for name, item in entries.items()
               if item.get("status") != "complete"}
    images = datasets.get("images", {})
    if images.get("status") == "interrupted":
        pending["Изображения плотных областей"] = images
    st.info("Загрузка остановилась. Полученные данные сохранены.")
    st.markdown(f"**Основные таблицы** · {saved_main} из {len(positional)}  \n"
                f"**Дополнительные таблицы** · {saved_products} из {len(products)}")
    if pending:
        reasons = {"Cancelled": "Загрузка остановлена", "ArchiveError": "Запрос не удалось завершить",
                   "Timeout": "Истекло время ожидания", "ConnectionError": "Разрыв соединения"}
        with st.expander(f"Что осталось загрузить · {len(pending)}"):
            st.dataframe([{"Продукт": name, "Причина": reasons.get(item.get("error_type"), "Подробности в журнале запросов")}
                          for name, item in pending.items()], hide_index=True, width="stretch")


def _percent(ratio):
    value = 100 if ratio == 1 else min(99.9, 100 * ratio)
    return f"{value:.1f}".removesuffix(".0").replace(".", ",") + "%"


def show_progress(progress, key, *, counts=None, compact=False):
    values, labels, colors, hover, summaries = [], [], [], [], []
    center = _percent(progress.overall)
    for index, (phase, state, ratio) in enumerate(zip(PHASES, progress.phases, progress.fractions)):
        summary = PHASE_LABELS[state]
        if state == "running":
            summary = _percent(ratio) if ratio < 1 else "Завершаем"
        elif state in {"partial", "stopped", "retry", "interrupted", "queued"} and ratio:
            summary += f" · {_percent(ratio)}"
        elif state == "pending" and ratio:
            summary = "Сохранено" if ratio == 1 else _percent(ratio)
        values.extend((ratio, 1 - ratio))
        labels.extend((f"{phase} · готово", f"{phase} · осталось"))
        colors.extend((PHASE_COLORS[index], PHASE_TRACKS[index]))
        hover.extend((f"{phase} · {summary}", f"{phase} · {summary}"))
        summaries.append((phase, summary))
    chart = go.Figure(go.Pie(
        labels=labels, values=values, customdata=hover,
        marker={"colors": colors, "line": {"color": "#132139", "width": 2}},
        hole=0.68, sort=False, direction="clockwise", rotation=0,
        textinfo="none", hovertemplate="%{customdata}<extra></extra>",
    ))
    chart.add_annotation(x=.5, y=.53, text=center, showarrow=False,
                         font={"size": 21 if compact else 24, "color": "#EDF4FF"})
    chart.add_annotation(x=.5, y=.39, text="всего", showarrow=False,
                         font={"size": 10, "color": "#B4C3D8"})
    chart.update_layout(height=138 if compact else 172, margin={"l": 2, "r": 2, "t": 2, "b": 2},
                        paper_bgcolor="rgba(0,0,0,0)", showlegend=False, dragmode=False)
    with st.container(key=f"phase-layout-{key}"):
        chart_column, details = st.columns([1, 2], vertical_alignment="center")
    with chart_column:
        st.plotly_chart(chart, width="stretch", key=key, config={"displayModeBar": False},
                        alt=f"Всего · {center}. " + ". ".join(f"{phase} · {summary}" for phase, summary in summaries))
    counts = counts or {}
    with details:
        # Legend text is built entirely from local labels and numeric values.
        rows = "".join(
            f'<div style="display:flex;gap:.5rem;align-items:baseline;flex-wrap:wrap">'
            f'<span><span style="color:{color}" aria-hidden="true">●</span> {phase}</span>'
            f'<strong style="margin-left:auto;font-variant-numeric:tabular-nums">{summary}</strong></div>'
            for color, (phase, summary) in zip(PHASE_COLORS, summaries)
        )
        st.html(f'<div style="display:grid;gap:.6rem;font-size:.9rem">{rows}</div>')
        sent = sum(item["confirmed"] for item in counts.values())
        if sent:
            st.caption(f"Запросов принято Gaia · {_format_rows(sent)}")
    if not compact:
        st.caption(PROGRESS_GUIDE)
    if progress.action:
        st.markdown(f"**{progress.action}**")
    if not compact and progress.table and progress.table.total is not None:
        st.caption(f"Получено строк · {_format_rows(progress.table.received)} из {_format_rows(progress.table.total)}")
    if not compact and (counts or progress.table or progress.detail or progress.tap_plan or progress.parallel_packages
                        or progress.tap_tables or progress.preparation_steps is not None or progress.analysis_steps is not None):
        with st.expander("Подробности прогресса"):
            _show_progress_details(progress, counts)


def _show_progress_details(progress, counts):
    for kind, label in (("tap", "TAP"), ("data_delivery", "Data Delivery")):
        if item := counts.get(kind):
            text = (f"**{label}** · {_format_rows(item['total'])} в журнале · "
                    f"{_format_rows(item['confirmed'])} принято Gaia · {_format_rows(item['saved'])} сохранено")
            if item["uncertain"]:
                text += f" · {_format_rows(item['uncertain'])} без подтверждения"
            st.markdown(text)
    if progress.tap_tables and progress.tap_tables[1] > 1:
        done, total = progress.tap_tables
        st.caption(f"Готово · {_format_rows(done)} из {_format_rows(total)} таблиц TAP")
    if progress.delivery and progress.delivery[1]:
        done, total = progress.delivery
        st.caption(f"Data Delivery · {_format_rows(done)} из {_format_rows(total)} пакетов")
    if progress.preparation_steps is not None:
        st.caption(f"Подготовка таблиц · {progress.preparation_steps} из 3 шагов")
    if progress.analysis_steps is not None:
        st.caption(f"Расчёт членства · {progress.analysis_steps} из 3 шагов")
    table = progress.table
    if table and table.total:
        st.caption(f"`{table.name}` · {_format_rows(table.received)} из {_format_rows(table.total)} строк")
    elif table and table.total == 0:
        st.caption(f"`{table.name}` · в области нет строк")
    elif table:
        st.caption(f"`{table.name}` · подсчёт строк")
    if table and table.packages:
        done, total = table.packages
        st.caption(f"Пакеты таблицы · {_format_rows(done)} из {_format_rows(total)} · план TAP с проверками {_format_rows(total + 2)}")
        if table.reduced_page_size:
            st.caption("После обрывов размер пакета уменьшен. Неудачные передачи в план не входят.")
    if progress.packages and progress.packages[1]:
        done, total = progress.packages
        st.caption(f"Пакеты ID текущей таблицы · {_format_rows(done)} из {_format_rows(total)}")
    for name, done, total in progress.parallel_packages:
        if total:
            st.caption(f"`{name}` · {_format_rows(done)} из {_format_rows(total)} пакетов ID")
    if progress.tap_plan:
        actual = counts.get("tap", {}).get("total", 0)
        lower, upper = (max(actual, amount) for amount in progress.tap_plan)
        amount = _format_rows(lower) if lower == upper else f"{_format_rows(lower)}–{_format_rows(upper)}"
        scope = "весь запуск" if progress.tap_full_scope else "текущий проход загрузки"
        st.caption(f"Оценка TAP на {scope} · {amount} запросов · без будущих повторов и дробления")
    if progress.detail:
        st.caption(progress.detail)
    st.caption("Этапы могут занимать разное время. "
               "При повторе шага сохраняется уже достигнутая отметка.")


def _research_page(direction):
    st.session_state["research_list_page"] += direction


def show_research_list(research, queue, open_research, time_style):
    runs = research.list()
    if not runs:
        st.info("Здесь появятся исследования после первого запуска.")
        return
    all_jobs = queue.list()
    jobs = {}
    for job in all_jobs:
        jobs.setdefault(job["run_id"], job)
    term=cluster_input("research_filter","Поиск в исследованиях","Скопление или номер GCRP")
    if term!=st.session_state.get("runs_previous_filter",""):
        st.session_state["research_list_page"]=0
    st.session_state["runs_previous_filter"]=term
    if term:
        identifier=term.upper().replace(" ","").replace("-","")
        if identifier.startswith("GCRP"):
            suffix=identifier[4:]
            if suffix.isdigit() and not suffix.startswith("0"):
                identifier="GCRP"+suffix.zfill(6)
            matched={job["run_id"] for job in all_jobs
                     if (job.get("display_id") or "").replace("-","").startswith(identifier)}
            runs=[run for run in runs if run["id"] in matched]
        else:
            found=research.catalogue.search(term,with_research=True,limit=-1)
            matches={item["id"] for item in found}
            runs=[run for run in runs if run["cluster_id"] in matches]
        if not runs:
            st.info("Среди сохранённых исследований совпадений нет. Проверьте название или номер запуска.")
            return
        st.caption(f"Найдено исследований · {len(runs)}")
    groups=grouped(runs,jobs)
    counts={ALL:len(runs), **{key:len(rows) for key,rows in groups.items()}}
    last=st.session_state.get("research_group",ALL)
    choice=st.pills("Статус исследования",list(counts),default=last,required=True,wrap=True,
                    key="research_group_filter",format_func=lambda key:f"{key} · {counts[key]}",
                    label_visibility="collapsed")
    if choice!=last:
        st.session_state["research_list_page"]=0
    st.session_state["research_group"]=choice
    selected=[(key,row) for key,rows in groups.items() if choice in (ALL,key) for row in rows]
    if not selected:
        st.info("В этой группе совпадений нет. Выберите «Все» или измените поиск." if term
                else "В этой группе пока нет исследований.")
        return
    if choice==GROUPS[3]:
        st.caption("Архив сохраняет данные, результаты и связи с проектами. Возврат не запускает расчёт.")
    page = max(0,min(st.session_state.get("research_list_page", 0), (len(selected) - 1) // PAGE_SIZE))
    st.session_state["research_list_page"] = page
    visible = selected[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    progress_explained=False
    for group in GROUPS:
        rows=[row for key,row in visible if group==key]
        if rows:
            if choice==ALL:
                st.subheader(group,anchor=False)
            if not progress_explained and any(row["state"]!="analysed_unvalidated" for row in rows):
                st.caption(PROGRESS_GUIDE)
                progress_explained=True
            _show_cards(rows,group,research,queue,jobs,open_research,time_style)
    if len(selected) > PAGE_SIZE:
        back, number, forward = st.columns([1, 2, 1], vertical_alignment="center")
        back.button("Назад", disabled=page == 0, width="stretch", on_click=_research_page, args=(-1,))
        number.caption(f"Страница {page + 1} · исследований {len(selected)}")
        forward.button("Далее", disabled=(page + 1) * PAGE_SIZE >= len(selected), width="stretch",
                       on_click=_research_page, args=(1,))



def _show_cards(visible,group,research,queue,jobs,open_research,time_style):
    for start in range(0, len(visible), 2):
        with st.container(key=f"research-row-{GROUPS.index(group)}-{start}"):
            columns = st.columns(min(2, len(visible) - start))
        for column, run in zip(columns, visible[start:start + 2]):
            identity = run["id"]
            job = jobs.get(identity)
            progress = research_progress(research.store.root, run, job)
            with column.container(border=True,key=f"run-card-{identity}",gap="xsmall"):
                if st.button(" ".join(run["primary_name"].split()), key=f"open-research-{identity}",
                             width="stretch", type="tertiary", icon=":material/arrow_forward:", icon_position="right"):
                    open_research(run["cluster_id"], identity)
                    st.rerun()
                created = format_display_time(run["created_at"], time_style)
                label = "" if group==GROUPS[1] and progress.label=="Результаты готовы" else progress.label
                st.caption(" · ".join(part for part in (label, created, job and job["display_id"]) if part))
                if job and job["state"] == "queued" and job.get("retry_at"):
                    st.caption(f"Следующая попытка · {format_display_time(job['retry_at'], time_style)}")
                report=read_checkpoint(Path(run["folder"])/"report.json") if run["state"]=="analysed_unvalidated" else {}
                if report.get("sources") is not None and group!=GROUPS[0]:
                    from .cluster_identity import saved_review
                    failed=saved_review(Path(run["folder"])).get("status")=="failed_scientific_check"
                    counts=report.get("membership_counts",{})
                    items=[("Источников Gaia",format_count(report["sources"]),"")]
                    if not failed and counts and counts.get("insufficient_data",0)<report["sources"]:
                        items.append(("Высокая вероятность",format_count(counts.get("high_probability_member",0)),""))
                    metric_strip(items,compact=True)
                    if failed:st.caption("Проверьте членство перед использованием результатов.")
                    if progress.action:st.caption(progress.action)
                else:
                    show_progress(progress, f"list-progress-{identity}",
                                  counts=research.store.request_counts(identity), compact=True)
                if group!=GROUPS[0] and run["state"] not in IN_PROGRESS:
                    archived=group==GROUPS[3]
                    if st.button("Вернуть из архива" if archived else "В архив",
                                 icon=":material/unarchive:" if archived else ":material/archive:",
                                 type="tertiary",key=f"archive-run-{identity}-{int(archived)}",
                                 help="Вернуть в список без запуска" if archived else "Сохранить все данные и перенести в архив"):
                        try:
                            archive_run(queue,identity,not archived)
                        except ValueError as error:
                            st.warning(str(error))
                        else:
                            st.toast("Исследование возвращено из архива" if archived else "Исследование перенесено в архив")
                            st.rerun()
