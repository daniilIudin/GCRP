"""Descriptive diagnostics of saved DR4 detections. No uncalibrated quality grades."""
from pathlib import Path
import numpy as np
import plotly.graph_objects as go
import pyarrow.parquet as pq
from .fast_models import COLUMNS
from .research_progress import read_checkpoint

NOTES={
    "Порог и число кандидатов":"Чем выше порог, тем строже отбор. Показано число звёзд с оценкой не ниже порога.",
    "Измерения по радиусу":"Линии показывают долю обнаруженных источников с измерением в каждом кольце. "
                            "Низкая доля у центра может быть связана со скученностью звёзд.",
    "Расхождения моделей":"Для каждой звезды взята разница между наибольшей и наименьшей оценками. "
                         "Включены только звёзды с ответами хотя бы двух моделей.",
    "Распределение оценок":"Столбцы показывают число звёзд в каждом интервале. Звёзды без оценки не включены.",
}


def diagnostics(folder, failed=False):
    folder=Path(folder)
    normal=pq.ParquetFile(folder/"normalized.parquet")
    fields=["source_id","pmra","pmdec","parallax","radial_velocity","phot_g_mean_mag",
            "phot_bp_mean_mag","phot_rp_mean_mag","radius_deg","ruwe"]
    frame=normal.read(columns=[k for k in fields if k in normal.schema_arrow.names]).to_pandas()
    table=pq.ParquetFile(folder/"membership.parquet")
    cols=[k for k in COLUMNS.values() if k in table.schema_arrow.names]
    members=table.read(columns=["source_id","p_member",*cols]).to_pandas()
    n=len(frame)
    frame=frame.merge(members,on="source_id",how="left",validate="one_to_one")
    def known(k):
        return np.isfinite(frame[k].to_numpy(float)) if k in frame else np.zeros(n,bool)
    p=frame.p_member.to_numpy(float)
    valid=(p>=0)&(p<=1)&(not failed)
    available={"Движение по обеим осям":known("pmra")&known("pmdec"),"Параллакс":known("parallax"),
               "Цвет и яркость":known("phot_bp_mean_mag")&known("phot_rp_mean_mag")&known("phot_g_mean_mag"),
               "Лучевая скорость":known("radial_velocity")}
    if not failed:available["Оценка членства"]=valid
    scores=np.sort(p[valid])
    cuts=np.arange(101)
    counts=len(scores)-np.searchsorted(scores,cuts/100)
    spread=np.array([])
    if len(cols)>1 and not failed:
        values=frame[cols].where(frame[cols].ge(0)&frame[cols].le(1))
        enough=(values.count(axis=1)>=2)&valid
        subset=values.loc[enough]
        spread=(subset.max(axis=1)-subset.min(axis=1)).to_numpy(float)*100
    rings=[]
    r=frame.radius_deg.to_numpy(float)*60 if "radius_deg" in frame else np.array([])
    r=np.where(np.isfinite(r),r,np.nan)
    if np.isfinite(r).any() and np.nanmax(r)>0:
        edges=np.array([0,.025,.05,.1,.2,.4,.6,.8,1])*np.nanmax(r)
        for i,(lo,hi) in enumerate(zip(edges,edges[1:])):
            mask=(r>=lo)&((r<=hi) if i==len(edges)-2 else (r<hi))
            if mask.any():
                rings.append({"inner":lo,"outer":hi,"count":int(mask.sum()),
                              **{k:float(v[mask].mean()) for k,v in available.items()}})
    def histogram(values):
        return np.histogram(values,bins=20,range=(0,100))[0].tolist()
    return {"total":n,"scored":len(scores),"cuts":cuts.tolist(),"counts":counts.tolist(),
            "coverage":{k:int(v.sum()) for k,v in available.items()},"rings":rings,
            "multiple":len(spread),"gap30":int((spread>=30-1e-10).sum()),
            "gaps":histogram(spread),"scores":histogram(scores*100),"failed":failed}


def quality_figures(d):
    figures={}
    if d["scored"]:
        fig=go.Figure(go.Scatter(x=d["cuts"],y=d["counts"],mode="lines",line=dict(color="#22a998",width=3),
            hovertemplate="От %{x}% · %{y:,} звёзд<extra></extra>"))
        fig.update_layout(xaxis_title="Минимальная вероятность, %",yaxis_title="Отобрано звёзд")
        figures["Порог и число кандидатов"]=fig
    if d["rings"]:
        fig=go.Figure()
        for key in d["coverage"]:
            fig.add_scatter(x=[(v["outer"]+v["inner"])/2 for v in d["rings"]],y=[v[key] for v in d["rings"]],
                mode="lines+markers",name=key,customdata=[[v["inner"],v["outer"],v["count"]] for v in d["rings"]],
                hovertemplate="%{customdata[0]:.2f}–%{customdata[1]:.2f}′ · %{y:.1%}<br>В кольце %{customdata[2]}<extra>%{fullData.name}</extra>")
        fig.update_layout(xaxis_title="Радиус, ′",yaxis_title="Доля с измерением",legend=dict(orientation="h",y=-.26))
        fig.update_yaxes(range=[0,1.03],tickformat=".0%")
        figures["Измерения по радиусу"]=fig
    for key,title,axis in (("gaps","Расхождения моделей","Разница, п. п."),("scores","Распределение оценок","Оценка членства, %")):
        if not sum(d[key]):continue
        fig=go.Figure(go.Bar(x=np.arange(2.5,100,5),y=d[key],width=4.8,
                 customdata=[[i,i+5] for i in range(0,100,5)],marker_color="#458dde",
                 hovertemplate="%{customdata[0]}–%{customdata[1]} · %{y:,} звёзд<extra></extra>"))
        fig.update_layout(xaxis_title=axis,yaxis_title="Число звёзд")
        figures[title]=fig
    for fig in figures.values():fig.update_layout(margin=dict(t=16,l=12,r=12),height=420)
    return figures


def summary(d,folder):
    datasets=read_checkpoint(Path(folder)/"datasets.json")
    main=datasets.get("positional",{}).get("gaia_source",{})
    lines=[]
    def num(n):return f"{n:,}".replace(","," ")
    actual,expected=main.get("rows"),main.get("expected_rows")
    if isinstance(actual,int) and isinstance(expected,int):
        lines.append(f"Основная таблица Gaia · получено {num(actual)} из {num(expected)} строк по запросу.")
        if actual!=expected:lines.append("Число строк расходится с контрольным подсчётом. Проверьте загрузку.")
    if d["failed"]:
        lines.append("Группа не прошла проверку. Оценки членства скрыты. Сверьте центр, радиус и движение.")
    elif d["total"]:
        lines.append(f"Оценка есть у {num(d['scored'])} из {num(d['total'])} источников. Без оценки · {num(d['total']-d['scored'])}.")
        if d["multiple"]:
            lines.append(f"Расхождение от 30 п. п. есть у {num(d['gap30'])} из {num(d['multiple'])} звёзд с ответами нескольких моделей. "
                         "Это повод проверить кандидатов. Согласие моделей само по себе не подтверждает точность.")
        else:lines.append("Нет звёзд с двумя оценками для сравнения моделей.")
    if d["rings"] and len(d["rings"])>=2:
        inner,outer=d["rings"][0],d["rings"][-1]
        key="Движение по обеим осям"
        lines.append(f"Обе составляющие движения измерены у {inner[key]:.1%} в центральном кольце и у {outer[key]:.1%} во внешнем.".replace(".",",",2))
        if inner[key]<outer[key]:
            lines.append("Для проверки центра сравните выборку с более глубокими наблюдениями, например Hubble.")
    metrics=sorted(Path(folder).glob("validation/*/metrics.json"))
    if not metrics:
        lines.append("Внешнего сравнения пока нет. Откройте «Проверка», чтобы сопоставить звёзды с опубликованным каталогом.")
    for path in metrics:
        check=read_checkpoint(path)
        p=check.get("precision_among_labelled_sources")
        r=check.get("selection_recall_including_unscored_positives")
        if p is not None and r is not None:
            label="Gaia EDR3 · Васильев и Баумгардт" if "vb2021-v2" in str(check.get("reference_path","")) else path.parent.name
            lines.append(f"{label} · точность отбора {p:.1%}, найдено членов каталога {r:.1%}. Только сопоставленная тестовая выборка.")
        else:lines.append("Сопоставление сохранено. Подробности и ограничения во вкладке «Проверка».")
    return lines
