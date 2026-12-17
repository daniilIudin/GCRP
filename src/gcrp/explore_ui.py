"""Streamlit controls for the linked research views."""
from pathlib import Path

import pandas as pd
import streamlit as st

from .chart_guide import (
    COLOR_GUIDES, DISTRIBUTIONS, GUIDES, RADIAL, SCATTER_PLOTS,
    radial_figure, reading_guide, scatter_color,
)
from .explore import (
    axis_limits, chart_columns, chart_data, density_figure, filtered, histogram_figure,
    paired_samples, picked_id, point_figure, sample_points, sources,
)

SINGLE, PAIR, LINKED = "Один график", "До и после", "Три графика"


def number(n):
    return f"{n:,}".replace(",", " ")


@st.cache_data(max_entries=4, ttl=120)
def load_sources(folder, version, membership_file, columns, member_columns):
    return sources(folder, membership_file, columns, member_columns)


def read_chart(folder, version, membership_file, titles):
    cols = chart_columns(titles)
    return chart_data(load_sources(str(folder), version, membership_file, cols, ("p_member",)), cols)


def select_star(key, state, displayed):
    identity = picked_id(st.session_state[key].selection.points, displayed)
    if identity:
        st.session_state[state] = identity


def render_point_chart(points, count, title, key, state, color, limits=None, *, group_frame=None, ids=()):
    if points.empty:
        st.info("В этой выборке нет звёзд с обоими измерениями.")
        return
    selected = st.session_state.get(state)
    fig, marked = point_figure(points, title, color, selected, limits)
    displayed=set(points.source_id)
    if len(ids) and group_frame is not None:
        from .lab_ui import highlight, count_caption
        x,y,_=SCATTER_PLOTS[title]
        hit,shown=highlight(fig,group_frame,x,y,ids)
        count_caption(hit,shown)
        if shown:displayed.update(row[0] for row in fig.data[-1].customdata)
    st.plotly_chart(fig, key=key, width="stretch", selection_mode="points",
                    on_select=lambda: select_star(key, state, frozenset(displayed)),
                    config={"displaylogo":False, "scrollZoom":False},
                    alt=f"{title}. {reading_guide(title, color)}")
    if count > len(points):
        st.caption(f"Показано {number(len(points))} из {number(count)} точек. Отбор по полной выборке.")
    else:
        st.caption(f"На графике {number(count)} точек.")
    if selected and not marked:
        st.caption("Выбранная звезда вне отбора или для неё не хватает измерений.")


def show_charts(identity, folder, version, membership_file, failed, display_star):
    state = "star_" + identity
    from .lab_ui import current_ids
    ids=current_ids(identity)
    prefix = f"sky-{identity}-"
    profile = folder/"radial_profile.csv"
    available = [*SCATTER_PLOTS, *DISTRIBUTIONS]
    if profile.is_file():
        available.append(RADIAL)
    scored = bool(membership_file and not failed)
    modes = [SINGLE, PAIR, LINKED] if scored else [SINGLE, LINKED]
    threshold_key = prefix+"threshold"
    def switch_mode():
        if st.session_state[prefix+"mode"] == PAIR and not st.session_state.get(threshold_key):
            st.session_state[threshold_key] = 90
    mode = st.radio("Вид", modes, horizontal=True, key=prefix+"mode", on_change=switch_mode,
                    label_visibility="collapsed")
    title = None if mode == LINKED else st.selectbox("Диаграмма", available, key=prefix+"plot")
    titles = list(SCATTER_PLOTS) if mode == LINKED else [title]
    data = read_chart(folder, version, membership_file if scored else None, titles)
    cutoff = 0
    if scored and "p_member" in data and data.p_member.notna().any():
        cutoff = st.slider("Минимальная вероятность членства", 0, 100, 0, format="%d%%", key=threshold_key,
                           help="0% показывает всю область, включая звёзды без оценки. Отбор меняет только графики.")
    elif scored:
        st.info("Нет рассчитанных вероятностей. Показана вся область.")
    after = filtered(data, cutoff or None)
    if cutoff:
        unscored = int(data.p_member.isna().sum())
        st.markdown(f"**{number(len(after))}** из {number(len(data))} источников · порог {cutoff}%")
        st.caption(f"Без оценки · {number(unscored)}. Они не входят в отбор. Чтобы увидеть всю область, поставьте 0%.")
    elif scored:
        st.caption("0% · вся область, включая звёзды без оценки.")
    if mode == PAIR and not cutoff:
        st.info("Поднимите порог выше 0%, чтобы увидеть разницу.")
    if after.empty and mode != PAIR:
        st.info("Нет звёзд с такой оценкой или выше. Снизьте его, чтобы расширить выборку.")
        return
    if mode == SINGLE and (title in SCATTER_PLOTS or title in DISTRIBUTIONS):
        from .chart_editor import edit_ready
        st.button("Настроить в конструкторе", icon=":material/tune:", key=prefix+"custom",
                  help="Откроет те же оси и порог в разделе «Своя диаграмма».",
                  on_click=edit_ready, args=(identity,title,cutoff))
    groups = [("Вся область", data)] if mode == PAIR else []
    groups.append((f"От {cutoff}%" if cutoff else "Все источники", after))
    selected = st.session_state.get(state)
    if title in SCATTER_PLOTS or mode == LINKED:
        color = scatter_color(data)
        if mode == LINKED:
            st.caption(COLOR_GUIDES.get(color, "Точка соответствует одной звезде."))
        else:
            st.caption(reading_guide(title, color))
        if color and data[color].isna().any() and (not cutoff or mode == PAIR):
            st.caption("Серые точки — звёзды без оценки.")
        if selected:
            left, right = st.columns([3,1], vertical_alignment="center")
            left.markdown(f"**Gaia {selected}** · жёлтое кольцо")
            right.button("Снять выбор", key=prefix+"clear", width="stretch",
                         on_click=st.session_state.pop, args=(state, None))
        else:
            st.caption("Нажмите на точку, чтобы открыть карточку звезды под графиком. Если видна только подсказка, коснитесь точки ещё раз.")
        if mode == PAIR:
            samples = paired_samples(data, after, title, selected)
            limits = axis_limits([points for points, _ in samples], title)
            for i, (col, (name, _), (points, count)) in enumerate(zip(st.columns(2), groups, samples)):
                with col:
                    st.markdown(f"**{name}**")
                    render_point_chart(points, count, title, prefix+f"pair-{i}", state, color, limits,group_frame=groups[i][1],ids=ids)
        else:
            with st.container(key="linked-views"):
                panels = st.columns(len(titles))
            for i, (panel, name) in enumerate(zip(panels, titles)):
                with panel:
                    if mode == LINKED:
                        st.markdown(f"**{name}**")
                        st.caption(GUIDES[name])
                    pts, count = sample_points(after, name, selected)
                    render_point_chart(pts, count, name, prefix+f"point-{i}", state, color,group_frame=after,ids=ids)
        if selected:
            with st.container(border=True):
                display_star(identity, selected)
    elif title in DISTRIBUTIONS:
        field, axis, bins = DISTRIBUTIONS[title]
        st.caption(GUIDES[title])
        fig = histogram_figure(groups, field, axis, bins)
        if fig is None:
            st.info("Для этой выборки нет измерений.")
        else:
            st.plotly_chart(fig, width="stretch", alt=GUIDES[title])
            st.caption(" · ".join(f"{name} — {number(frame[field].count())} измерений" for name,frame in groups))
    else:
        radial = pd.read_csv(profile)
        st.caption(GUIDES[RADIAL])
        if cutoff or mode == PAIR:
            fig = density_figure([(label, frame, radial) for label, frame in groups])
            st.caption("Каждая прошедшая отбор звезда учитывается один раз.")
        else:
            if failed:
                radial = radial.drop(columns=["density_members","weighted_members","member_count_conditional_error"],
                                     errors="ignore")
            fig = radial_figure(radial)
        st.plotly_chart(fig, width="stretch", alt=GUIDES[RADIAL])
        st.caption("В плотном центре Gaia может пропускать звёзды. На графике нет поправки на эти пропуски.")
        with st.expander("Исходный профиль до отбора"):
            st.dataframe(radial, hide_index=True, width="stretch")
