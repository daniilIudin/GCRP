"""Comparison of distinct clusters, separate from same-field source matching."""
from collections import defaultdict
import json
from pathlib import Path

import pandas as pd

from .cluster_identity import saved_review, finite
from .fast_models import NAMES
from .star_insight import FIELDS


def completed_runs(runs):
    choices = defaultdict(list)
    for run in runs:
        if run["state"] != "analysed_unvalidated":
            continue
        folder = Path(run["folder"])
        if not all((folder/name).is_file() for name in ("report.json","normalized.parquet","membership.parquet")):
            continue
        report = json.loads((folder/"report.json").read_text(encoding="utf-8"))
        if (report.get("status") == "failed_scientific_check" or
                saved_review(folder).get("status") == "failed_scientific_check"):
            continue
        choices[run["cluster_id"]].append((run,report))
    return dict(choices)


def summary_row(run, report, name, data, cutoff):
    config = json.loads(run["config_json"])
    scores = data.p_member
    scored = int(scores.between(0,1).sum())
    n = int(scores.between(cutoff/100, 1).sum())
    models = report.get("ensemble") or {}
    used = [NAMES.get(k,k) for k in models.get("selected",[]) if models.get("models",{}).get(k,{}).get("scored",0)]
    row = {"Скопление":name, "В области":len(data), "С оценкой":scored, "Без оценки":len(data)-scored,
           "Прошли отбор":n, "Доля среди оценённых, %":round(n*100/scored,2) if scored else None,
           "Порог, %":cutoff, "Радиус области, °":config.get("region",{}).get("radius_deg"),
           "Модели":", ".join(used) or "Нет разбивки"}
    for key,(label,unit) in FIELDS.items():
        param = report.get("parameters",{}).get(key,{})
        for attr, text in (("value",label),("lower",label+" · нижняя граница"),("upper",label+" · верхняя граница")):
            row[text+", "+unit] = param.get(attr) if finite(param.get(attr)) else None
    row.update({"Алгоритм":run["algorithm"],"Дата запуска":run["created_at"],"ID исследования":run["id"]})
    return row


def comparison_table(rows):
    table = {}
    for row in rows:
        column = {}
        for key in ("В области","С оценкой","Без оценки","Прошли отбор","Доля среди оценённых, %","Радиус области, °","Модели"):
            value = row[key]
            if isinstance(value,int):
                value=f"{value:,}".replace(",", " ")
            elif isinstance(value,float):
                value=f"{value:.4f}".rstrip("0").rstrip(".").replace(".", ",")
            column[key] = value if value is not None else "—"
        for label,unit in FIELDS.values():
            key = label+", "+unit
            value = row[key]
            lo,hi = (row[label+" · "+name+" граница, "+unit] for name in ("нижняя","верхняя"))
            text = f"{value:.4f}" if value is not None else "—"
            if value is not None and lo is not None and hi is not None:
                text += f" [{lo:.4f} … {hi:.4f}]"
            column[key] = text.replace(".", ",")
        table[row["Скопление"]] = column
    return pd.DataFrame(table).rename_axis("Параметр").reset_index()
