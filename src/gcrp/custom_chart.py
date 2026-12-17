"""Reusable, declarative plots over local numeric columns. No evaluated expressions."""
from html import escape
import json
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pyarrow.parquet as pq
import streamlit as st

from .chart_guide import AXES
from .explore import PLOT_LIMIT
from .chart_math import DERIVED, ERRORS, prepare_chart, trend, bin_edges
from .explore_ui import load_sources
from .lab_ui import highlight
from .fast_models import COLUMNS,NAMES
from .normalize import NUMERIC

LABELS = {**AXES, "ra":"RA, °","dec":"Dec, °","radius_deg":"Радиус, °","parallax":"Параллакс, mas",
    "phot_bp_mean_mag":"Яркость BP, зв. вел.","phot_rp_mean_mag":"Яркость RP, зв. вел.",
    "radial_velocity":"Лучевая скорость, км/с","ruwe":"RUWE","ref_epoch":"Эпоха, год",
    "teff":"Температура, K","mh":"Металличность [M/H], dex","logg":"log g, cgs",
    "ag":"Поглощение G, зв. вел.","ebpminrp":"Избыток цвета BP−RP, зв. вел.",
    "pm_total":"Полное собственное движение, mas/год","p_member":"Вероятность членства, %",
    "ra_error":"Ошибка RA, mas","dec_error":"Ошибка Dec, mas",
    "tentative_parallax_bias":"Предварительная поправка параллакса, mas",
    **{v:NAMES[k]+", %" for k,v in COLUMNS.items()}}
for field in NUMERIC:
    if field.endswith("_error"):
        LABELS.setdefault(field,"Ошибка · "+LABELS.get(field[:-6],field[:-6]))
    elif field.endswith("_corr"):
        LABELS[field]="Корреляция · "+field[:-5].replace("_"," / ")
SCORES=("p_member",*COLUMNS.values())
KINDS=("Точки","Гистограмма","Плотность")
DEFAULT={"kind":KINDS[0],"x":"BP−RP","y":"phot_g_mean_mag","color":"p_member","cutoff":0,"flip":True,"bins":50}


def presets(store, name=None, spec=None, *, create_only=False):
    with store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS chart_presets (
            name TEXT PRIMARY KEY, spec TEXT NOT NULL)""")
        if name is not None:
            if spec is not None and create_only:
                if not db.execute("INSERT OR IGNORE INTO chart_presets VALUES (?,?)",
                                  (name,json.dumps(spec,ensure_ascii=False))).rowcount:
                    return None
            elif spec is not None:
                db.execute("INSERT INTO chart_presets VALUES (?,?) ON CONFLICT(name) DO UPDATE SET spec=excluded.spec",
                           (name,json.dumps(spec,ensure_ascii=False)))
            else:
                db.execute("DELETE FROM chart_presets WHERE name=?",(name,))
        return {r[0]:json.loads(r[1]) for r in db.execute("SELECT name,spec FROM chart_presets ORDER BY name")}


@st.cache_data(max_entries=6)
def available(folder,version,member_file):
    folder=Path(folder)
    keys=[k for k in pq.ParquetFile(folder/"normalized.parquet").schema_arrow.names if k in LABELS]
    counts={}
    for batch in pq.ParquetFile(folder/"normalized.parquet").iter_batches(columns=keys):
        for field,column in zip(keys,batch.columns):
            if not counts.get(field):
                counts[field]=bool(np.isfinite(column.to_numpy(zero_copy_only=False)).any())
    if member_file:
        table=pq.ParquetFile(folder/member_file)
        for key in SCORES:
            if key in table.schema_arrow.names:
                counts[key]=bool(np.isfinite(table.read(columns=[key])[key].to_numpy()).any())
    for key,inputs in DERIVED.items():
        counts[key]=all(counts.get(k) for k in inputs)
    return [k for k in LABELS if counts.get(k)]


def input_columns(spec):
    fields=[spec["x"]]
    if spec["kind"]!=KINDS[1]:fields.append(spec["y"])
    if spec["kind"]==KINDS[0] and spec["color"]:fields.append(spec["color"])
    if spec["cutoff"]:fields.append("p_member")
    fields.extend(f["key"] for f in spec.get("filters",[]))
    return list(dict.fromkeys(fields))


def prepare(frame,spec):
    values,stats=prepare_chart(frame,spec,input_columns(spec),SCORES)
    return values,stats["eligible"]


PALETTE=("#2bb6ae","#f18b44","#9385e9","#e55181")


def load_view(folder,version,member_file,spec,ids=None):
    cols=input_columns(spec)
    fields={f for k in cols for f in DERIVED.get(k,[k])}
    if spec.get("errors"):
        for axis in ("x","y"):fields.update(ERRORS.get(spec.get(axis),()))
    frame=load_sources(str(folder),version,member_file,tuple(sorted(fields-set(SCORES))),tuple(sorted(fields&set(SCORES))))
    if ids is not None:frame=frame[frame.source_id.isin(ids)]
    return prepare_chart(frame,spec,cols,SCORES)


def make_figure(values,spec,selected=None,*,hue=None,label="",limit=PLOT_LIMIT,edges=None):
    x,y,color,bins=spec["x"],spec["y"],spec["color"],spec["bins"]
    scatter=spec["kind"]==KINDS[0]
    display=values
    fig=go.Figure()
    if scatter:
        if len(values)>limit:
            display=values.sample(limit,random_state=42)
            if selected and not display.source_id.eq(selected).any():
                extra=values[values.source_id.eq(selected)]
                if len(extra):display=pd.concat([display.iloc[:-1],extra.iloc[:1]])
        marker=dict(size=4,opacity=.74,color=hue or "#37b8af")
        tip="Gaia %{customdata[0]}<br>"+LABELS[x]+" · %{x:.5g}<br>"+LABELS[y]+" · %{y:.5g}"
        if color:
            marker.update(color=display[color],colorscale="Tealrose" if color in SCORES else "Viridis",
                          showscale=True,colorbar=dict(orientation="h",thickness=12,y=0,yanchor="bottom",yref="container",title=dict(text=LABELS[color],side="top")))
            if color in SCORES:marker.update(cmin=0,cmax=100)
            tip+="<br>"+LABELS[color]+" · %{marker.color:.4g}"
        errors={}
        for axis in ("x","y"):
            key="_err_"+axis
            if key in display and display[key].notna().any():
                errors["error_"+axis]=dict(type="data",array=display[key].to_numpy(),visible=True,
                                            color=hue or "rgba(119,157,188,.52)",thickness=1,width=1)
        fig.add_scattergl(x=display[x],y=display[y],mode="markers",customdata=display[["source_id"]].to_numpy(),
                       marker=marker,name=label,**errors,hovertemplate=tip+"<extra>"+escape(label)+"</extra>")
        if selected:
            sel=display[display.source_id.eq(selected)]
            if len(sel):
                fig.add_scattergl(x=sel[x],y=sel[y],customdata=sel[["source_id"]].to_numpy(),mode="markers",
                    marker=dict(symbol="circle-open",size=16,color="#ffcf54",line=dict(width=3)),
                    hovertemplate="Gaia %{customdata[0]}<extra></extra>")
        fig.update_layout(clickmode="event+select",dragmode="zoom")
    elif spec["kind"]==KINDS[1]:
        counts,edges=np.histogram(values[x],bins=edges if edges is not None else bin_edges([values[x]],bins,spec.get("log_x")))
        fig.add_bar(x=(edges[1:]+edges[:-1])/2,width=np.diff(edges),y=counts,marker_color=hue or "#36b6ad",name=label,opacity=.63 if hue else 1.,
                    customdata=np.c_[edges[:-1],edges[1:]],
                    hovertemplate="%{customdata[0]:.4g}…%{customdata[1]:.4g}<br>Звёзд · %{y}<extra></extra>")
    else:
        bounds=edges if edges is not None else [bin_edges([values[spec[k]]],bins,spec.get("log_"+k)) for k in ("x","y")]
        counts,a,b=np.histogram2d(values[x],values[y],bins=bounds)
        fig.add_heatmap(x=a,y=b,z=np.where(counts.T>0,counts.T,np.nan),colorscale="Viridis",
                        colorbar=dict(title="Звёзд",orientation="h",thickness=12,y=0,yanchor="bottom",yref="container"),hoverongaps=False,
                        hovertemplate="X · %{x:.4g}<br>Y · %{y:.4g}<br>Звёзд · %{z}<extra></extra>")
    fig.update_layout(showlegend=False,height=530,margin=dict(t=28,l=8,r=8,b=138 if (scatter and color) or spec["kind"]==KINDS[2] else 20),
                      xaxis_title=LABELS[x],yaxis_title="Число звёзд" if spec["kind"]==KINDS[1] else LABELS[y])
    if spec["flip"] and spec["kind"]!=KINDS[1]:fig.update_yaxes(autorange="reversed")
    if spec.get("log_x"):fig.update_xaxes(type="log")
    if spec.get("log_y"):fig.update_yaxes(type="log")
    if {x,y} == {"x_deg","y_deg"} and not (spec.get("log_x") or spec.get("log_y")):
        # Identical angular scales keep a circular field circular in the editor and exports.
        fig.update_xaxes(constrain="domain")
        fig.update_yaxes(scaleanchor="x",scaleratio=1,constrain="domain")
    return fig,display


def chart_html(fig,identity,spec,description):
    info = escape(json.dumps(spec,ensure_ascii=False))
    labels = ["X — "+LABELS[spec["x"]]]
    if spec["kind"]!=KINDS[1]:
        labels.append("Y — "+LABELS[spec["y"]])
    if spec["kind"]==KINDS[0] and spec.get("color"):
        labels.append("Цвет — "+LABELS[spec["color"]])
    extra=""
    for name,result in spec.get("trend_results",[]):
        if not result:continue
        extra+=("<p><strong>"+escape(name)+"</strong> · "+str(result["n"])+" пар · "+
                f'Пирсон r = {result["pearson"]:.5g} · Спирмен ρ = {result["spearman"]:.5g} · '+
                f'наклон {result["slope"]:.5g}, сдвиг {result["intercept"]:.5g}</p>')
    if extra:extra+="<p>Линейный тренд на выбранных шкалах рассчитан по всем парам без весов по ошибкам.</p>"
    return ('<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>GCRP · Диаграмма</title><style>body{font:16px system-ui;margin:3%;overflow-wrap:anywhere}</style>'
            '<h2>Gaia DR4 · '+escape(spec["kind"])+'</h2><p>'+escape(" · ".join(labels))+'</p><p>'+escape(description)+'</p>'+
            fig.to_html(include_plotlyjs=True,full_html=False)+extra+
            '<p>Исследование '+escape(identity)+'</p><details><summary>Настройки</summary>'+info+'</details></html>')


def _comparison(research,identity):
    from .cluster_compare import completed_runs
    if research is None:return {}
    return {run["id"]:run for rows in completed_runs(research.list()).values() for run,_ in rows
            if run["id"]!=identity and not run.get("archived_at")}


def _label(run):
    return " ".join(run["primary_name"].split())+" · "+run["created_at"][:10]+" · "+run["id"][:8]


def _combined(views,spec,selected,ids):
    overlay=len(views)>1
    results=[]
    hist=spec["kind"]==KINDS[1]
    scatter=spec["kind"]==KINDS[0]
    limit=(2400 if spec.get("errors") else PLOT_LIMIT)//len(views)
    edges=bin_edges([v[1][spec["x"]] for v in views],spec["bins"],spec.get("log_x")) if hist else None
    fig=None
    displays=[]
    counts=None
    for i,(label,values) in enumerate(views):
        hue=PALETTE[i] if overlay else None
        item,display=make_figure(values,spec,selected if i==0 else None,hue=hue,
                            label=label if overlay else "",limit=limit,edges=edges)
        displays.append(display)
        if overlay:
            item.data[0].showlegend=True
            item.data[0].legendgroup=str(i)
            if scatter:item.data[0].marker.opacity=.60
            for trace in item.data[1:]:trace.showlegend=False
        if fig is None:fig=item
        else:fig.add_traces(list(item.data))
        if spec.get("trend") and not hist:
            fit=trend(values,spec)
            results.append((label,fit))
            if fit:
                fig.add_scatter(x=fit["line_x"],y=fit["line_y"],mode="lines",showlegend=False,
                    name="Тренд · "+label,legendgroup=str(i),line=dict(color=hue or "#ff9854",width=2.5,dash="dash"),
                    hovertemplate="Тренд · %{y:.5g}<extra></extra>")
    if overlay:
        fig.update_layout(showlegend=True,barmode="overlay",legend=dict(orientation="h",y=1.03,yanchor="bottom",x=0))
    if scatter and len(ids):
        counts=highlight(fig,views[0][1],spec["x"],spec["y"],ids)
    return fig,displays,results,counts


def _stats(results,spec):
    if not results:return
    st.markdown("**Тренд и корреляция**")
    rows=[]
    for label,fit in results:
        if fit is None:
            st.caption(label+" · нужно хотя бы три пары и разброс по обеим осям.")
            continue
        rows.append({"Запуск":label,"Пар":fit["n"],"Пирсон r":fit["pearson"],"Спирмен ρ":fit["spearman"],
                     "Наклон a":fit["slope"],"Сдвиг b":fit["intercept"]})
    if rows:
        st.dataframe(rows,hide_index=True,width="stretch",column_config={k:st.column_config.NumberColumn(format="%.5g") for k in list(rows[0])[2:]})
        x="log₁₀(X)" if spec["log_x"] else "X"
        y="log₁₀(Y)" if spec["log_y"] else "Y"
        st.caption(f"{y} = a × {x} + b. Пунктир показывает линейную подгонку по всем парам после отбора без весов по ошибкам. "
                   "Пирсон измеряет линейную связь на выбранных шкалах, Спирмен — согласованность рангов. Корреляция не доказывает причинную связь.")


def vector_figure(fig):
    # Plotly exports WebGL layers as embedded rasters. Switch point traces to SVG for vector output.
    obj=fig.to_dict()
    for trace in obj["data"]:
        if trace["type"]=="scattergl":trace["type"]="scatter"
    return go.Figure(obj)
