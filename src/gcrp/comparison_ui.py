import json
from pathlib import Path

import pyarrow as pa
import streamlit as st

from .comparison import MEMBER_LABELS, compare_memberships


FILTERS = ("Все источники", "Сменили категорию", "Оценены в обоих", "Только в первом", "Только во втором")
COLUMNS = {
    "source_id": "Gaia source_id",
    "p_first": st.column_config.NumberColumn("Первое, %", format="%.3f"),
    "p_second": st.column_config.NumberColumn("Второе, %", format="%.3f"),
    "delta_pp": st.column_config.NumberColumn("Изменение, п. п.", format="%+.3f"),
    "category_first": "Категория в первом",
    "category_second": "Категория во втором",
}


@st.cache_resource(max_entries=2, ttl=300)
def _compare(first, second, first_version, second_version):
    return compare_memberships(Path(first), Path(second))


def show_comparison(project, runs, label):
    groups = {}
    for run in runs:
        folder = Path(run["folder"])
        if (run["state"] == "analysed_unvalidated" and (folder/"report.json").is_file()
                and (folder/"membership.parquet").is_file()):
            groups.setdefault(run["cluster_id"], []).append(run)
    groups = {cluster: items for cluster, items in groups.items() if len(items) >= 2}
    section = st.expander("Сравнить исследования", key=f"compare-{project}", on_change="rerun")
    if not section.open:
        return
    with section:
        if not groups:
            st.info("Добавьте в проект два завершённых исследования одного скопления.")
            return
        cluster = st.selectbox("Скопление для сравнения", list(groups), key=f"compare-cluster-{project}",
                               format_func=lambda key: " ".join(groups[key][0]["primary_name"].split()))
        choices = {run["id"]: run for run in groups[cluster]}
        scope = f"{project}-{cluster}"

        def describe(identity):
            return f"{label(identity)} · {identity[:8]}"

        left, right = st.columns(2)
        first = left.selectbox("Первое исследование", list(choices), index=1,
                               format_func=describe, key=f"compare-first-{scope}")
        second = right.selectbox("Второе исследование", [identity for identity in choices if identity != first],
                                 format_func=describe, key=f"compare-second-{scope}-{first}")
        a, b = choices[first], choices[second]
        from .cluster_identity import saved_review
        for item in (a,b):
            if saved_review(item["folder"]).get("status")=="failed_scientific_check":
                st.warning(f'{label(item["id"])} · группа не прошла проверку. Учитывайте это при сравнении.')
        config_a, config_b = (json.loads(run["config_json"]) for run in (a, b))
        if config_a.get("release") != config_b.get("release"):
            st.error("Выберите два запуска с одним релизом Gaia.")
            return
        pair = f"{scope}-{first}-{second}"
        result_key = f"compare-pair-{project}"
        if st.button("Сравнить", key=f"compare-go-{project}", type="primary"):
            st.session_state[result_key] = pair
        if st.session_state.get(result_key) != pair:
            return
        try:
            with st.spinner("Сопоставляем источники по Gaia source_id…"):
                result = _compare(str(Path(a["folder"])/"membership.parquet"), str(Path(b["folder"])/"membership.parquet"),
                                  a["updated_at"], b["updated_at"])
        except (OSError, ValueError, TypeError, pa.ArrowException) as error:
            st.error(f"Не удалось сравнить таблицы членства. {error}")
            return
        metrics = st.columns(4)
        for cell, title, count in zip(metrics, ("В обоих", "Только в первом", "Только во втором", "Сменили категорию"),
                                      (result.common, result.first_only, result.second_only, int(result.transitions.sum()))):
            cell.metric(title, f"{count:,}", border=True)
        st.caption(f"Оценка есть в обоих запусках у {result.scored_in_both:,} общих источников. "
                   "Изменение в таблице равно вероятности во втором запуске минус вероятность в первом.")
        with st.expander("Переходы между категориями"):
            if result.transitions.empty:
                st.write("У общих источников нет переходов между сохранёнными категориями.")
            else:
                table = result.transitions.rename("Источников").reset_index()
                for name in ("category_first", "category_second"):
                    table[name] = table[name].map(lambda code: MEMBER_LABELS.get(code, code))
                st.dataframe(table, column_config=COLUMNS, hide_index=True, width="stretch")
        with st.expander("Условия запуска"):
            for title, config, run in (("Первое исследование", config_a, a), ("Второе исследование", config_b, b)):
                st.write(title)
                st.json({"Релиз": config.get("release"), "Алгоритм": run["algorithm"],
                         "Область": config.get("region"), "Настройки модели": config.get("model", {})}, expanded=False)
        _show_stars(result.stars, pair)


def _show_stars(stars, pair):
    controls, search = st.columns(2)
    choice = controls.selectbox("Какие источники показать", FILTERS, key=f"comparison-filter-{pair}")
    source = search.text_input("Найти по Gaia source_id", key=f"comparison-source-{pair}").strip()
    view = stars
    if source:
        if not source.isascii() or not source.isdecimal() or len(source) > 19 or not 0 < int(source) < 2**63:
            st.warning("Введите положительный Gaia source_id целиком.")
            return
        value = int(source)
        view = stars.loc[[value]] if value in stars.index else stars.iloc[:0]
    masks = {"Сменили категорию": lambda: view["changed"], "Оценены в обоих": lambda: view["delta_pp"].notna(),
             "Только в первом": lambda: view["presence"].eq("left_only"),
             "Только во втором": lambda: view["presence"].eq("right_only")}
    if choice in masks:
        view = view[masks[choice]()]
    if view.empty:
        st.info("В этой выборке нет источников.")
        return
    size = 100
    page_key = f"comparison-page-{pair}-{choice}"
    page = 0 if source else min(st.session_state.get(page_key, 0), (len(view) - 1)//size)
    start = page*size
    table = view.iloc[start:start+size].reset_index()[list(COLUMNS)]
    table["source_id"] = table["source_id"].astype(str)
    for name in ("p_first", "p_second"):
        table[name] *= 100
    for name in ("category_first", "category_second"):
        table[name] = table[name].map(lambda code: MEMBER_LABELS.get(code, code))
    st.dataframe(table, column_config=COLUMNS, hide_index=True, width="stretch")
    if len(view) > size:
        previous, counter, following = st.columns([1, 2, 1], vertical_alignment="center")
        if previous.button("Предыдущие", disabled=page == 0, key=f"compare-prev-{pair}"):
            st.session_state[page_key] = page-1
            st.rerun()
        counter.caption(f"{start+1}–{min(start+size,len(view))} из {len(view):,}")
        if following.button("Следующие", disabled=start+size >= len(view), key=f"compare-next-{pair}"):
            st.session_state[page_key] = page+1
            st.rerun()
