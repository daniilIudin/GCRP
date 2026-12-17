"""Model selection and attribution shared by launch and repeat analysis."""
import json
import streamlit as st
from .cluster_identity import REASONS,select_references
from .fast_models import NAMES,COLUMNS,fold_for,references_available,BUNDLE


@st.cache_data(max_entries=1)
def _metadata(filename,mtime):
    import numpy as np
    with np.load(filename,allow_pickle=False) as data:
        return json.loads(str(data["manifest"]))


def choose_models(key,cluster,region,defaults):
    st.markdown("**Модели для оценки членства**")
    available=references_available(select_references(cluster.get("literature",[])))
    if not available:
        st.caption("Для CatBoost и случайного леса нужны справочные движение, расстояние и радиус половинного света. Здесь доступна XD.")
    else:
        available=fold_for(region,_metadata(str(BUNDLE),BUNDLE.stat().st_mtime_ns)) is not None
        if not available:
            st.caption("Эта область пересекается с полями обучения всех версий деревьев. Здесь доступна XD.")
    columns=st.columns(3)
    tips={"xd":"Подбирает распределения движения скопления и фона по этой выборке. Учитывает погрешности и при наличии лучевые скорости.",
          "catboost":"Быстрая оценка. Каждое следующее дерево уточняет предыдущие по ошибкам на обучающих примерах.",
          "random_forest":"Быстрая оценка. Усредняет ответы 24 деревьев, обученных на разных подвыборках."}
    chosen=[]
    for col,(name,label) in zip(columns,NAMES.items()):
        enabled=available or name=="xd"
        checked=col.checkbox(label,value=name in defaults and enabled,disabled=not enabled,
                             key=f"membership-{key}-{name}",help=tips[name])
        if enabled and checked:
            chosen.append(name)
    if not chosen:
        st.warning("Выберите хотя бы одну модель.")
    elif len(chosen)>1:
        st.caption("Для каждой звезды берём среднее доступных оценок с равными весами. Пропуск не считается нулём.")
    if available:
        st.caption("XD подбирает модель по этой области. CatBoost и случайный лес дают быструю оценку по опыту других скоплений. Все три работают локально.")
    return chosen


def show_ensemble(ensemble):
    if not ensemble:
        return
    names=ensemble["selected"]
    st.markdown("**Модели исследования**")
    rows=[]
    for name in names:
        detail=ensemble["models"].get(name,{})
        elapsed=detail.get("seconds")
        rows.append({"Модель":NAMES.get(name,name),"Звёзд с оценкой":detail.get("scored",0),
                     "Время расчёта":f"{elapsed:.3f} с".replace(".",",") if elapsed is not None else "—"})
        for err in detail.get("errors",[]):
            st.warning(f'{NAMES.get(name,name)} исключена из расчёта. {REASONS.get(err,err)}')
    st.dataframe(rows,hide_index=True,width="stretch")
    if len(names)>1:
        partial=sum(int(v) for k,v in ensemble["counts"].items() if 0<int(k)<len(names))
        st.caption(f"Итог — среднее доступных оценок. Звёзд с неполным набором оценок — {partial:,}.")
    st.caption("Время указано без загрузки и общей подготовки данных.")
    if set(names)-{"xd"}:
        st.caption("CatBoost и случайный лес обучены на оценках из других областей [каталога Gaia EDR3](https://doi.org/10.5281/zenodo.4891252). Их ошибки могут совпадать.")


def show_contributions(member):
    if "models_scored" not in member:
        return
    from .analysis import serializable
    rows=[]
    for name,column in COLUMNS.items():
        if column in member:
            p=serializable(member[column])
            rows.append({"Модель":NAMES[name],"Оценка":f"{p:.2%}".replace(".",",") if p is not None else "Нет оценки"})
    st.dataframe(rows,hide_index=True,width="stretch")
    if len(rows)>1:
        st.caption(f'В среднее вошло оценок — {int(member["models_scored"])} из {len(rows)}. Пропуски исключены.')
