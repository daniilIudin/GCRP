"""Explain the stored result without fitting a new model or changing a star's category."""
import json
import math

import numpy as np
import pandas as pd

from .cluster_identity import REASONS, finite
from .comparison import MEMBER_LABELS
from .fast_models import COLUMNS, NAMES, design, references_available

FIELDS = {
    "pmra": ("Движение к востоку", "mas/год"),
    "pmdec": ("Движение к северу", "mas/год"),
    "parallax": ("Параллакс", "mas"),
    "radial_velocity": ("Лучевая скорость", "км/с"),
}
NOTES = {
    "invalid_covariance": "Ошибки измерений и их корреляции несовместимы.",
    "ambiguous_source_association": "Связь записей Gaia с этой звездой неоднозначна.",
    "Gaia_unreliable_astrometry": "Gaia отмечает низкую надёжность астрометрии.",
    "missing_correlations_diagonal_approximation": "Часть корреляций ошибок неизвестна и принята равной нулю.",
    "trees_require_measured_parallax": "Деревьям нужен параллакс с известной погрешностью.",
    "partial_model_coverage": "Часть моделей не дала оценку этой звезде.",
    "failed_scientific_check": "Группа не прошла проверку.",
    "EM_not_converged": "Расчёт XD не сошёлся.",
}


def fmt(value, digits=3):
    return f"{value:.{digits}f}".replace(".", ",") if finite(value) else "—"


def _list(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


def comparison_rows(star, kinematics, used):
    rows = []
    for field, (name, unit) in FIELDS.items():
        stat = kinematics.get(field, {})
        mean, sigma = stat.get("mean"), stat.get("intrinsic_dispersion")
        value, error = star.get(field), star.get(field + "_error")
        delta = value - mean if finite(value) and finite(mean) else None
        spread = None
        if (delta is not None and finite(error) and error > 0 and finite(sigma)
                and sigma >= 0 and stat.get("status") == "conditional_fit"):
            spread = abs(delta) / math.hypot(error, sigma)
        rows.append({"field":field, "name":name, "unit":unit, "value":value, "error":error,
                     "mean":mean, "delta":delta, "spread":spread,
                     "used":field in used if used is not None else None})
    return rows


def tree_offsets(star, refs):
    """Only the per-source features of design are valid here. Never use its field contrast."""
    if not references_available(refs):
        return None
    keys = ("pmra","pmdec","parallax","pmra_error","pmdec_error","parallax_error","radius_deg")
    if not all(finite(star.get(k)) for k in keys):
        return None
    inputs = {k:star.get(k) for k in (*keys, "pmra_pmdec_corr")}
    _, features = design(pd.DataFrame([inputs]), refs, np.array([True]))
    if not len(features):
        return None
    r, pm, _, plx = features[0, :4]
    return float(r), float(pm), float(plx)


def explain(star, member, model, report):
    ensemble = model.get("ensemble") or report.get("ensemble") or {}
    active = {k:member[col] for k, col in COLUMNS.items() if finite(member.get(col))}
    if "models_scored" not in member:
        active = {}
    features = set(_list(member.get("features_json")))
    notes = _list(member.get("limitations_json"))
    used = set() if "models_scored" in member else None
    trees = bool(active.keys() & {"random_forest", "catboost"})
    if used is not None:
        if trees:
            used.update(("pmra", "pmdec", "parallax"))
        if "xd" in active:
            used.update(features)
    rows = comparison_rows(star, report.get("kinematics", {}), used)
    lines = []
    p = member.get("p_member")
    if not finite(p):
        if "invalid_covariance" not in notes and not all(
                finite(star.get(k)) and finite(star.get(k+"_error")) and star[k+"_error"]>0
                for k in ("pmra","pmdec")):
            lines.append("Для оценки нужны обе составляющие движения по небу с известными погрешностями.")
        lines.append("Без оценки звезда остаётся в выборке. Считать её звездой поля пока нельзя.")
    else:
        if len(active)>1:
            scores = list(active.values())
            if max(scores) == min(scores):
                lines.append("Все модели, давшие оценку, согласны.")
            else:
                lines.append(f"Разница между самой высокой и самой низкой оценками — {fmt((max(scores)-min(scores))*100, 2)} п. п.")
        elif active:
            lines.append(f"Оценку дала одна модель — {NAMES[next(iter(active))]}.")
        if finite(star.get("radius_deg")):
            lines.append(f"От центра области до звезды {fmt(star['radius_deg']*60, 2)}′.")
        if trees:
            refs = model.get("identity_check",{}).get("references") or model.get("references") or {}
            offsets = tree_offsets(star, refs)
            if offsets:
                radius, pm, plx = offsets
                lines.append(f"Отклонение от справочного движения скопления — {fmt(pm, 2)} σ, "
                             f"от параллакса по расстоянию до скопления — {fmt(plx, 2)} σ. "
                             "Чем ближе к нулю, тем точнее совпадение с учётом погрешностей.")
                lines.append(f"До центра — {fmt(radius, 2)} радиуса половинного света. "
                             "Модели учитывают, насколько похожие звёзды сосредоточены у центра.")
        if "xd" in active:
            lines.append("XD сравнивает положение и движение звезды с распределениями скопления и фона с учётом ошибок.")
        residuals = [r for r in rows if r["spread"] is not None and r["used"]]
        if residuals:
            far = max(residuals, key=lambda r:r["spread"])
            if far["spread"]<=1:
                lines.insert(0,"Все учтённые измерения с доступным сравнением отличаются от среднего группы не больше чем на один характерный разброс (σ).")
            else:
                lines.insert(0,f"Сильнее всего от среднего группы отличается {far['name'].lower()} "
                               f"({fmt(far['spread'],2)} σ).")
        if used is not None and "radial_velocity" not in used:
            lines.append("Лучевая скорость в эту оценку не вошла." if finite(star.get("radial_velocity"))
                         else "Лучевая скорость не измерена. Оценка получена без неё.")
    warnings = [NOTES.get(n, REASONS.get(n)) for n in notes if n in NOTES or n in REASONS and n!="tree_checks_only"]
    for key, detail in ensemble.get("models",{}).items():
        for code in detail.get("errors",[]):
            warnings.append(f"{NAMES.get(key,key)} исключена. {REASONS.get(code,code)}")
    return lines, rows, list(dict.fromkeys(warnings))


def show_explanation(star, member, model, report):
    import streamlit as st
    lines, rows, warnings = explain(star, member, model, report)
    with st.container(border=True):
        st.markdown("**Как получилась оценка**" if finite(member.get("p_member")) else "**Почему нет оценки**")
        category = MEMBER_LABELS.get(member.get("category"))
        if category:
            st.caption(category)
        if lines:
            st.write(lines[0])
            if len(lines)>1:
                st.markdown("\n".join("- "+line for line in lines[1:]))
        for warning in warnings:
            st.caption(warning)
        if finite(member.get("p_member")):
            st.caption("Это оценка модели. Сходство по отдельному признаку само по себе не доказывает членство.")
        if not any(finite(row["mean"]) for row in rows):
            st.caption("Для этого запуска средние группы пока недоступны.")
            return
        table = []
        for row in rows:
            val = fmt(row["value"])
            if finite(row["value"]) and finite(row["error"]) and row["error"]>0:
                val += " ± " + fmt(row["error"])
            table.append({"Параметр":row["name"]+", "+row["unit"],"Звезда":val,
                          "Среднее группы":fmt(row["mean"]), "Разница":fmt(row["delta"]),
                          "Отклонение, σ":fmt(row["spread"],2),
                          "В расчёте":{True:"Да",False:"Нет",None:"Нет сведений"}[row["used"]]})
        st.dataframe(table, hide_index=True, width="stretch")
        st.caption("Средние группы получены по этой выборке с весами по вероятности. "
                   "σ учитывает разброс группы и ошибку звезды по одной оси. Процент вклада отдельных признаков не вычисляется. Прочерк означает, что сравнение недоступно.")
