"""Plan several studies without submitting queries during preview."""
import uuid
import streamlit as st

from .display_preferences import format_display_time
from .fast_models import NAMES
from .series import create_series, model_plan, pause, resolve, resume, series_status


def _append(name):
    names = st.session_state.get("series-text","").strip()
    st.session_state["series-text"] = (names+"\n"+name).strip()


def planner(research,queue,external):
    st.caption("Добавьте скопления или вставьте список. Каждое получит отдельный результат. "
               "Основная выборка Gaia загружается по очереди с использованием кэша.")
    search=st.text_input("Найти для серии",placeholder="Например, 47 Тукана",live="300ms",max_chars=140)
    with st.container(horizontal=True):
        if search.strip():
            hits=research.catalogue.search(search.strip(),limit=6)
            if not hits:st.caption("Совпадений нет")
            for item in hits:
                name=" ".join(item["primary_name"].split())
                st.button(name,key="series-add-"+item["id"],icon=":material/add:",on_click=_append,args=(name,))
        else:
            for name in ("M 13","M 15","NGC 104","NGC 5139","M 3"):
                st.button(name,key="series-sample-"+name,icon=":material/add:",on_click=_append,args=(name,))
    raw=st.text_area("Скопления",key="series-text",placeholder="M 13, M 15, NGC 104",
                     help="Разделяйте названия запятой или переносом строки. Разные имена одного объекта объединяются.")
    if not raw.strip():return
    items,unknown=resolve(research.catalogue,raw)
    if unknown:
        st.warning("Уточните название или координаты для запуска серии. "+", ".join(unknown))
    if not items:return
    title=st.text_input("Название серии",placeholder="Например, Зимние наблюдения",max_chars=96)
    names=st.multiselect("Модели для серии",list(NAMES),default=["catboost","random_forest"],format_func=NAMES.get)
    if not names:
        st.info("Выберите хотя бы одну модель.")
        return
    plan=model_plan(items,names)
    prior={r["cluster_id"] for r in research.list() if r["state"]=="analysed_unvalidated"}
    active={j["cluster_id"] for j in queue.list(states=("queued","running"))}
    skip=st.checkbox("Пропустить скопления с готовым исследованием",value=True)
    rows=[]; ready=[]
    for cluster,region,chosen in plan:
        cid=cluster["id"]
        status="Будет запущено"
        if cid in active:status="Уже в очереди"
        elif skip and cid in prior:status="Есть результат"
        elif not chosen:status="Добавьте XD"
        else:ready.append((cluster,region,chosen))
        rows.append({"Объект":" ".join(cluster["primary_name"].split()),"Радиус, °":round(region.radius_deg,4),
                     "Модели":", ".join(NAMES[k] for k in chosen) or "—","План":status})
    st.dataframe(rows,hide_index=True,width="stretch")
    if any(row["План"]=="Добавьте XD" for row in rows):
        st.warning("Для части объектов недоступны модели деревьев. Добавьте XD или уберите эти объекты.")
        return
    if not ready:
        st.info("Новых объектов для запуска нет.")
        return
    st.caption("Для работы ночью оставьте компьютер включённым без перехода в сон. Браузер можно закрыть. "
               "При обрыве связи до трёх повторов с паузами. Неподтверждённые отправки требуют вашего решения.")
    if external:
        st.info("Сейчас очередь ведёт прежний сеанс. Завершите его через «Управление сеансами» после окончания работы.")
    token=st.session_state.setdefault("series-token",str(uuid.uuid4()))
    if st.button(f"Поставить в очередь · {len(ready)}",disabled=external or bool(unknown),type="primary"):
        label=title.strip() or " · ".join(" ".join(c["primary_name"].split()) for c,_,_ in ready[:3])
        try:
            key=create_series(queue,ready,label,token)
        except ValueError as exc:
            st.error(str(exc))
            return
        st.session_state["series-focus"]=key
        st.session_state.pop("series-token",None)
        st.session_state["series-collapse"]=True
        st.rerun()


@st.fragment(run_every="5s")
def monitor(queue,identity,open_research,external):
    rows,counts,ratio,seconds=series_status(queue,identity)
    if not rows:
        st.info("Сохранённых запусков в этой серии нет.")
        return
    complete=counts["complete"]
    percent = 100 if complete==len(rows) else min(99,int(ratio*100))
    st.progress(percent,text=f"{percent}% · завершено {complete} из {len(rows)} · в очереди {counts['queued']}")
    if external and (counts["cancelled"] or counts["queued"] or counts["running"]):
        st.info("Очередь ведёт другой сеанс GCRP. Управление серией станет доступно после передачи очереди.")
    if counts["interrupted"]:
        st.warning(f"Требуют внимания · {counts['interrupted']}. Откройте карточку объекта для проверки. Другие задания продолжаются.")
    if counts["cancelled"]:st.caption(f"Приостановлено · {counts['cancelled']}")
    if counts["archived"]:
        st.caption(f"В архиве · {counts['archived']}. Чтобы продолжить эти запуски, сначала верните их из архива.")
    if seconds is not None:
        st.caption(f"Ориентировочно осталось {max(1,round(seconds/60))} мин для активной очереди этой серии. "
                   "Оценка по медиане времени завершённых объектов. Плотность полей и задержки Gaia могут сильно отличаться.")
    elif counts["running"] or counts["queued"]:
        st.caption("Каждое скопление даёт одинаковую долю прогресса. Оценка времени появится после первого завершения без повторов.")
    if counts["queued"] or counts["running"]:
        if st.button("Приостановить серию",key="pause-"+identity,disabled=external):
            pause(queue,identity)
            st.rerun()
        st.caption("Уже начатая операция может завершиться. Новые запросы остановятся на ближайшей контрольной точке.")
    if counts["cancelled"] and st.button("Продолжить серию",key="resume-"+identity,disabled=external):
        resume(queue,identity)
        st.rerun()
    labels={row["run_id"]:row for row in rows}
    st.dataframe([{"Скопление":" ".join(r["primary_name"].split()),"Задача":r["display_id"],
        "Статус":r["label"],"Готово":int(r["ratio"]*100),"Повторов":r["retries"]} for r in rows],
        hide_index=True,width="stretch",column_config={"Готово":st.column_config.ProgressColumn(min_value=0,max_value=100,format="%d%%")})
    key=st.selectbox("Открыть результат или проверить остановку",list(labels),
        format_func=lambda k:f'{labels[k]["primary_name"]} · {labels[k]["display_id"]}',key="series-run-"+identity)
    st.button("Открыть исследование",key="series-view-"+identity,on_click=open_research,args=(labels[key]["cluster_id"],key))


def show_series(research,queue,open_research,time_style,external,*,planning=False):
    if planning:
        with st.container(border=True):
            st.subheader("Серия исследований",anchor=False)
            planner(research,queue,external)
    with queue.store.connection() as db:
        choices={row["id"]:dict(row) for row in db.execute("SELECT * FROM research_series ORDER BY created_at DESC")}
    if choices:
        with st.container(border=True):
            if focus:=st.session_state.pop("series-focus",None):
                st.session_state["series-choice"]=focus
            choice=st.selectbox("Ход серии",list(choices),key="series-choice",
                format_func=lambda k:choices[k]["title"]+" · "+format_display_time(choices[k]["created_at"],time_style))
            monitor(queue,choice,open_research,external)
