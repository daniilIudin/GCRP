from pathlib import Path
import pandas as pd
import streamlit as st

from .chart_guide import DISTRIBUTIONS, GUIDES, RADIAL, SCATTER_PLOTS
from .cluster_compare import comparison_table, completed_runs, summary_row
from .display_preferences import format_display_time
from .explore import axis_limits, density_figure, filtered, histogram_figure, sample_points
from .explore_ui import number, read_chart, render_point_chart


def show_cluster_comparison(research, time_style, display_star):
    st.title("Сравнение скоплений")
    st.caption("Выберите от двух до четырёх объектов. Используются готовые исследования на этом компьютере.")
    options = completed_runs(research.list())
    if len(options)<2:
        st.info("Нужны готовые исследования хотя бы двух разных скоплений. Запуски с проваленной проверкой исключены.")
        st.caption("Два запуска одного скопления можно сравнить в «Проектах».")
        return
    names = {cid:" ".join(group[0][0]["primary_name"].split()) for cid,group in options.items()}
    duplicates = {name for name in names.values() if list(names.values()).count(name)>1}
    for cid in names:
        if names[cid] in duplicates:
            names[cid] += " · "+cid[:8]
    chosen = st.multiselect("Скопления", list(options), default=list(options)[:2],
                            format_func=names.get, max_selections=4, key="comparison-clusters")
    if len(chosen)<2:
        st.info("Добавьте ещё одно скопление для сравнения.")
        return
    selected = {}
    with st.expander("Какие исследования используются"):
        st.caption("По умолчанию выбран последний готовый запуск каждого скопления. Можно выбрать другой.")
        for cid in chosen:
            runs = {r["id"]:(r,report) for r,report in options[cid]}
            labels = {uid:format_display_time(run["created_at"], time_style)+" · "+uid[:8]
                      for uid,(run,_) in runs.items()}
            uid = st.selectbox(names[cid],list(runs),format_func=labels.get,key="compare-cluster-run-"+cid)
            selected[names[cid]]=runs[uid]
    cutoff = st.slider("Общий порог членства", 0, 100, 90, format="%d%%",
                       help="Отбираем только звёзды с оценкой. При 0% включены все оценённые звёзды.")
    radial = all((Path(run["folder"])/"radial_profile.csv").is_file() for run,_ in selected.values())
    titles = ["Цвет — звёздная величина","Собственные движения","Карта источников",*DISTRIBUTIONS]
    if radial:
        titles.append(RADIAL)
    title = st.selectbox("График для сравнения", titles)
    frames, rows = {}, []
    for name,(run,report) in selected.items():
        frame = read_chart(run["folder"],run["updated_at"],"membership.parquet",[title])
        rows.append(summary_row(run,report,name,frame,cutoff))
        frames[name] = filtered(frame,cutoff)
    cards = st.columns(len(rows))
    for col,row in zip(cards, rows):
        name = row["Скопление"]
        with col.container(border=True):
            st.markdown(f"**{name}**")
            st.metric(f"Звёзд с оценкой от {cutoff}%",number(row["Прошли отбор"]) if row["С оценкой"] else "—")
            share = row["Доля среди оценённых, %"]
            st.caption(f"{share:.1f}% оценённых".replace(".",",") if share is not None else "Нет оценок")
    st.caption("Сравниваются обнаруженные источники. Размер поля, расстояние, пропуски в центре и выбор моделей влияют на число кандидатов.")
    st.markdown(f"**{title}**")
    st.caption(GUIDES[title] if title not in DISTRIBUTIONS else GUIDES[title].split(". ")[0]+".")
    for name,frame in frames.items():
        if frame.empty:
            st.caption(f"{name} · при этом пороге нет отобранных звёзд.")
    if title in SCATTER_PLOTS:
        if title=="Цвет — звёздная величина":
            st.caption("Яркость и цвет видимые. Расстояние и поглощение света не скорректированы.")
        st.caption("Шкалы осей общие. Цвет точки показывает оценку членства. Нажмите на звезду для разбора.")
        samples = {name:sample_points(frame,title,st.session_state.get("star_"+selected[name][0]["id"]))
                   for name,frame in frames.items()}
        limits = axis_limits([pts for pts,_ in samples.values()],title)
        for i,(name,(pts,count)) in enumerate(samples.items()):
            if i%2 == 0:
                cols = st.columns(2)
            run_id = selected[name][0]["id"]
            state = "star_"+run_id
            with cols[i%2]:
                st.markdown(f"**{name}**")
                render_point_chart(pts,count,title,"comparison-points-"+run_id,state,"p_member",limits)
        for name,(run,_) in selected.items():
            state = "star_"+run["id"]
            if st.session_state.get(state):
                with st.container(border=True):
                    st.markdown(f"**{name}**")
                    st.button("Снять выбор",key="unpick-"+run["id"],on_click=st.session_state.pop,args=(state,None))
                    display_star(run["id"], st.session_state[state])
    elif title in DISTRIBUTIONS:
        field,axis,bins = DISTRIBUTIONS[title]
        fig = histogram_figure(list(frames.items()),field,axis,bins,fraction=True)
        if fig:
            st.plotly_chart(fig,width="stretch",alt=GUIDES[title])
        st.caption("Высота столбца — доля среди отобранных звёзд с измерением в своём скоплении. Интервалы одинаковые.")
        st.caption(" · ".join(f"{name} — {number(frame[field].count())} измерений" for name,frame in frames.items()))
    else:
        profiles = [(name,frame,pd.read_csv(Path(selected[name][0]["folder"])/"radial_profile.csv"))
                    for name,frame in frames.items() if not frame.empty]
        if profiles:
            st.plotly_chart(density_figure(profiles),width="stretch",alt=GUIDES[title])
        st.caption("Сравнивайте угловые радиусы с учётом разных расстояний до скоплений.")
    st.subheader("Параметры исследований")
    st.dataframe(comparison_table(rows),hide_index=True,width="stretch")
    st.caption("Порог меняет отбор и графики. Средние и границы в скобках взяты из исходных расчётов по всей выборке. Прочерк означает, что оценки нет.")
    st.download_button("Скачать сравнение в CSV",pd.DataFrame(rows).to_csv(index=False).encode("utf-8-sig"),
                       "gcrp-clusters.csv","text/csv",on_click="ignore")
