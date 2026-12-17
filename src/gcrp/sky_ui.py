import numpy as np
import requests
import streamlit as st

from .explore import filtered
from .explore_ui import number, load_sources, select_star
from .sky import COLORS, SIZE, parameters, location, fetch, read_cache, project, sky_figure


def show_sky(store,run,member,display_star):
    prefix="sky-layer-"+run["id"]
    state="star_"+run["id"]
    region=run["config"]["region"]
    width=st.select_slider("Ширина снимка, °",[.05,.1,.2,.3,.6,1.,2.,4.,8.],value=.6,key=prefix+"width")
    params=parameters(region["ra"],region["dec"],width)
    path=location(store.root,params)
    st.caption("DSS2 Red · STScI / CDS HiPS2FITS. Север сверху, восток слева. Снимок и координаты Gaia относятся к разным эпохам. "
               "В плотном центре изображения звёзд могут сливаться.")
    tried=path.exists() and path.with_suffix(".json").exists()
    if not tried:
        st.caption("Для вырезки отправим в CDS только центр, размер и параметры изображения. FITS сохранится на компьютере.")
        if not st.button("Загрузить снимок DSS2",key=prefix+"load"):
            return
    try:
        if not tried:
            with st.spinner("Получаем FITS из CDS…"):
                fetch(store.root,params)
        pixels,wcs=read_cache(store.root,params)
    except (ValueError,OSError,KeyError,requests.RequestException):
        st.warning("Не удалось получить или проверить FITS. Основные диаграммы доступны без сети.")
        if tried and st.button("Загрузить снимок заново"):
            try:
                fetch(store.root,params)
            except (ValueError,OSError,requests.RequestException):
                st.error("CDS не вернул подходящий FITS.")
            else:st.rerun()
        return
    cols=("ra","dec","phot_g_mean_mag","pmra","pmdec","teff","radial_velocity")
    data=load_sources(run["folder"],run["updated_at"],member,cols,("p_member",))
    frame=project(data.reindex(columns=["source_id",*cols,*(["p_member"] if "p_member" in data else [])]),wcs)
    choices=[k for k in COLORS if k in frame and np.isfinite(frame[k]).any()]
    overlay=st.checkbox("Источники Gaia поверх снимка",value=bool(choices),disabled=not choices,key=prefix+"overlay")
    field=None;points=frame.iloc[:0]
    arrows=False
    selected=st.session_state.get(state)
    if overlay and choices:
        left,right=st.columns(2)
        field=left.selectbox("Цвет колец",choices,format_func=COLORS.get,key=prefix+"field")
        limit=right.select_slider("Максимум меток",[50,100,250,500,1000,2000],value=250,key=prefix+"max")
        cut=st.slider("Минимальная вероятность членства",0,100,0,format="%d%%",key=prefix+"cut") if "p_member" in choices else 0
        arrows=st.checkbox("Направления движения",key=prefix+"vectors")
        eligible=filtered(frame[np.isfinite(frame[field])],cut or None)
        points=eligible.sort_values("phot_g_mean_mag").head(limit)
        if selected and not points.source_id.eq(selected).any():
            import pandas as pd
            sel=eligible[eligible.source_id==selected]
            if len(sel):points=pd.concat([points.iloc[:limit-1],sel])
        st.caption(f"В кадре {number(len(frame))} источников исследования. После отбора с нужным измерением · {number(len(eligible))}. "
                   f"Показано {len(points)}. Приоритет у ярких звёзд и выбранной точки. "
                   "Для смены масштаба используйте кнопки графика или колесо мыши.")
    fig,info=sky_figure(pixels,wcs,points,field,selected,arrows)
    from .lab_ui import current_ids, highlight, count_caption
    ids=current_ids(run["id"])
    displayed=set(points.source_id)
    if overlay and len(ids) and choices:
        hit,shown=highlight(fig,eligible,"x","y",ids,limit=limit,sky=True)
        count_caption(hit,shown)
        if shown:displayed.update(v[0] for v in fig.data[-1].customdata)
    key=prefix+"plot"
    st.plotly_chart(fig,width="stretch",key=key,theme=None,config=dict(scrollZoom=True,displaylogo=False),
        selection_mode="points",on_select=lambda:select_star(key,state,frozenset(displayed)))
    if info:st.caption(info)
    if overlay and field!="p_member" and len(points):
        st.caption("Шкала цвета от 2-го до 98-го процентиля показанных значений. Крайние значения отмечены крайними цветами.")
    st.caption(f"[CDS HiPS2FITS](https://alasky.cds.unistra.fr/hips-image-services/hips2fits) · {SIZE} × {SIZE} · "
               f"поле {width}° · привязка по заголовку FITS. Фон не участвует в расчёте членства.")
    st.download_button("Скачать FITS",path.read_bytes(),file_name=f"dss2-{path.name}",mime="application/fits",on_click="ignore")
    if selected and overlay:
        if selected not in displayed:st.caption("Выбранная звезда вне кадра или не прошла отбор.")
        st.button("Снять выбор звезды",on_click=st.session_state.pop,args=(state,None),key=prefix+"clear")
        display_star(run["id"],selected)
