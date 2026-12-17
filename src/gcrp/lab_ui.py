"""Linked diagrams, full-table region queries and named selections."""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from .chart_guide import SCATTER_PLOTS
from .explore import filtered, chart_data, point_figure, sample_points, picked_id
from .explore_ui import load_sources, number
from .star_groups import select_area, group_summary, save_group, list_groups, load_group, remove_group, group_zip

FIELDS=("radius_deg","x_deg","y_deg","phot_g_mean_mag","phot_bp_mean_mag","phot_rp_mean_mag",
        "pmra","pmdec","parallax","radial_velocity")
MODES={"Рамка":"select","Лассо":"lasso","Масштаб":"zoom"}
GOLD="#ffc44f"


def active(identity):
    return st.session_state.get("region-"+identity)


def current_ids(identity):
    group=active(identity)
    return group["ids"] if group is not None else []


def clear_selection(identity):
    """Clear the temporary region across views, keeping saved groups and other runs."""
    key="region-"+identity
    st.session_state.pop(key,None)
    st.session_state.pop("empty-area-"+identity,None)
    # Plotly selection state is read-only. Recreate its canvas without the old box/lasso.
    st.session_state[key+"-revision"]=st.session_state.get(key+"-revision",0)+1
    for field in list(st.session_state):
        if field.startswith("editor-"+identity+"-fields-") and field.endswith("-group"):
            del st.session_state[field]


def region_widget(identity,widget):
    return widget+"-selection-"+str(st.session_state.get("region-"+identity+"-revision",0))


def selection_toolbar(identity,group):
    from html import escape
    count=number(len(group["ids"]))
    name=escape(str(group.get("name") or "Группа звёзд"))
    with st.container(key="group-toolbar",horizontal=True,vertical_alignment="center",gap="xsmall",wrap=False):
        st.html(f'<div class="selection-summary" role="status"><i aria-hidden="true"></i>'
                f'<span><strong>Выделено · {count}</strong><small>{name}</small></span></div>')
        st.button("Снять выделение",key="region-"+identity+"-clear",icon=":material/close:",
                  shortcut="Escape",on_click=clear_selection,args=(identity,),
                  help="Убирает подсветку со всех диаграмм этого исследования. Сохранённая группа останется доступной.")


def on_region(widget,identity,frame,x,y,meta,displayed):
    selection=st.session_state[widget].selection
    boxes,paths=selection.box,selection.lasso
    if boxes or paths:
        ids=select_area(frame,x,y,boxes,paths)
        if len(ids):
            st.session_state["region-"+identity]=dict(ids=ids,meta=dict(meta,x=x,y=y,
                box=[dict(b) for b in boxes],lasso=[dict(p) for p in paths],eligible=len(frame)))
            st.session_state.pop("star_"+identity,None)
        else:
            clear_selection(identity)
            st.session_state["empty-area-"+identity]=True
    else:
        star=picked_id(selection.points,displayed)
        if star:
            st.session_state["star_"+identity]=star


def highlight(fig,frame,x,y,ids,limit=3000,sky=False):
    if not len(ids):return 0,0
    view=frame.loc[frame.source_id.isin(ids),["source_id",x,y]]
    view=view[np.isfinite(view[x]) & np.isfinite(view[y])]
    count=len(view)
    if count:
        if count>limit:view=view.sample(limit,random_state=42)
        fig.add_trace(go.Scattergl(x=view[x],y=view[y],mode="markers",name="Группа",showlegend=False,
            customdata=view[["source_id"]].to_numpy(),marker=dict(symbol="circle-open",
            size=10 if sky else 7,color=GOLD,line=dict(width=1.5),opacity=.92),
            hovertemplate="Группа · Gaia %{customdata[0]}<br>%{x:.5g} · %{y:.5g}<extra></extra>"))
    return count,len(view)


def count_caption(total,shown):
    st.caption(f"Из группы здесь · {number(total)}. Золотых колец · {number(shown)}.")


def group_data(folder,version,member_file,identity):
    frame=load_sources(str(folder),version,member_file,FIELDS,("p_member",))
    return frame[frame.source_id.isin(current_ids(identity))]


def group_panel(store,run,member_file,lab):
    identity=run["id"]
    key="region-"+identity
    if st.session_state.pop("empty-area-"+identity,False):
        st.info("В этой области нет звёзд. Попробуйте выделить другой участок.")
    group=active(identity)
    saved=list_groups(store,identity)
    if not (lab or group or saved):return
    if group:
        selection_toolbar(identity,group)
    with st.expander("Группы звёзд · статистика и экспорт",icon=":material/bookmarks:",
                     key=key+"-info-"+str(lab),on_change="rerun") as panel:
        if not panel.open:return
        if saved:
            pick=st.selectbox("Сохранённые группы",list(saved),format_func=lambda n:n+" · "+number(saved[n]),key=key+"-saved")
            with st.container(horizontal=True):
                if st.button("Открыть группу",key=key+"-load"):
                    try:
                        loaded=load_group(store,identity,pick)
                        clear_selection(identity)
                        st.session_state[key]=loaded
                    except ValueError as exc:st.warning(str(exc))
                    else:st.rerun()
                if st.checkbox("Удалить группу",key=key+"-ask-"+pick):
                    if st.button("Подтвердить удаление",key=key+"-remove-"+pick):
                        remove_group(store,identity,pick)
                        if group and group.get("name")==pick:clear_selection(identity)
                        st.rerun()
        if not group:
            st.caption("Обведите звёзды на графике, чтобы сравнить измерения, сохранить группу или скачать таблицу.")
            return
        if group.get("name"):st.write("Открыта группа",group["name"])
        st.caption("Отбор закреплён за этим запуском. При смене осей и фильтров состав сохраняется до нового выделения.")
        data=group_data(run["folder"],run["updated_at"],member_file,identity)
        if len(data)!=len(group["ids"]):
            st.warning(f"В текущих таблицах найдено {number(len(data))} из {number(len(group['ids']))} выбранных источников.")
        summary=group_summary(data)
        if len(summary):
            st.dataframe(summary,hide_index=True,width="stretch")
            st.caption("16% и 84% — границы средней части распределения звёзд. Они описывают разброс значений в группе.")
        with st.container(horizontal=True,vertical_alignment="bottom"):
            name=st.text_input("Имя группы",max_chars=80,key=key+"-name",placeholder="Например, яркие гиганты").strip()
            if st.button("Сохранить группу",key=key+"-save",disabled=not name or name in saved):
                try:save_group(store,identity,name,group["ids"],group["meta"])
                except ValueError as exc:st.warning(str(exc))
                else:
                    group["name"]=name
                    st.toast("Группа сохранена")
                    st.rerun()
        if name in saved and group.get("name")!=name:st.caption("Такое имя уже есть. Выберите другое.")
        with st.container(horizontal=True):
            st.download_button("Список ID · CSV",lambda:pd.DataFrame({"source_id":group["ids"]}).to_csv(index=False).encode(),
                               f"group-{identity}.csv","text/csv",on_click="ignore")
            st.download_button("Данные группы · ZIP",lambda:group_zip(run["folder"],identity,group,member_file),
                               f"group-{identity}.zip","application/zip",on_click="ignore")
        with st.expander("Звёзды и условия отбора"):
            st.caption("Первые 100 строк. В файлах — вся группа. В таблице p_member указан в долях единицы.")
            st.dataframe(data.head(100),hide_index=True,width="stretch")
            st.json(group["meta"],expanded=False)


def laboratory(run,member_file,display_star):
    identity=run["id"]
    prefix="lab-"+identity
    titles=list(SCATTER_PLOTS)
    main=st.selectbox("Основной график",titles,index=1,key=prefix+"main")
    mode=st.radio("Действие на графике",list(MODES),horizontal=True,key=prefix+"mode")
    data=load_sources(run["folder"],run["updated_at"],member_file,FIELDS,("p_member",))
    data=chart_data(data,["phot_bp_mean_mag","phot_rp_mean_mag","phot_g_mean_mag","pmra","pmdec","x_deg","y_deg"])
    scored="p_member" in data and data.p_member.notna().any()
    cutoff=st.slider("Минимальная вероятность членства",0,100,0,format="%d%%",key=prefix+"cut") if scored else 0
    view=filtered(data,cutoff or None)
    if view.empty:
        st.info("Снизьте порог, чтобы вернуть звёзды.")
        return
    selected=st.session_state.get("star_"+identity)
    ids=current_ids(identity)
    st.caption("Обведите звёзды рамкой или лассо. В группу попадут все звёзды внутри области. Нажмите на точку, чтобы открыть звезду.")
    def panel(title,big):
        x,y,_=SCATTER_PLOTS[title]
        points,n=sample_points(view,title,selected,limit=16000 if big else 6500)
        st.markdown("**"+title+"**")
        if not n:
            st.caption("Нет пар измерений для этого графика.")
            return
        fig,_=point_figure(points,title,"p_member" if scored else None,selected)
        if len(ids):
            fig.update_traces(marker_opacity=.32)
            hit,shown=highlight(fig,view,x,y,ids,limit=2500 if big else 1200)
            count_caption(hit,shown)
        fig.update_layout(dragmode=MODES[mode],height=478 if big else 374,showlegend=False,
                          margin=dict(t=14,l=10,r=10,b=8))
        if scored and not big:fig.update_coloraxes(showscale=False)
        if scored and big:
            fig.update_coloraxes(colorbar=dict(y=0,yanchor="bottom",yref="container"))
            fig.update_layout(margin_b=130,height=515)
        widget=region_widget(identity,prefix+"-"+x+"-"+mode)
        meta={"diagram":title,"cutoff_percent":cutoff,"member_file":member_file}
        displayed=set(points.source_id)
        if len(ids) and shown:displayed.update(row[0] for row in fig.data[-1].customdata)
        st.plotly_chart(fig,width="stretch",key=widget,selection_mode=("points","box","lasso"),
            on_select=lambda:on_region(widget,identity,view,x,y,meta,displayed),config={"displaylogo":False})
        st.caption(f"Пар измерений · {number(n)}. Фон · {number(len(points))} точек.")
    panel(main,True)
    for col,title in zip(st.columns(2),[v for v in titles if v!=main]):
        with col:panel(title,False)
    if selected:
        st.button("Снять выбор звезды",on_click=st.session_state.pop,args=("star_"+identity,None),key=prefix+"clear")
        display_star(identity,selected)
