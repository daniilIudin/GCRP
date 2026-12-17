"""User-facing distinction between a fitted group and a validated catalogue."""
from pathlib import Path

import requests
import streamlit as st

from .cluster_identity import summary
from .reference import vb_archive, compare_vb_catalogue


def show_review(review):
    if not review:
        return
    if review.get("status")=="failed_scientific_check":
        st.error(summary(review))
        if review.get("legacy"):
            st.caption("Это проверка прежнего расчёта. Сохранённые оценки ненадёжны. Исходные файлы оставлены без изменений.")
        else:
            st.caption("Оценки членства не присвоены. Это не означает, что в области нет членов скопления.")
    elif review.get("warnings"):
        st.warning(summary(review))
    else:
        st.caption(summary(review))


def explain_review(review):
    if not review:
        return
    st.subheader("Проверка группы звёзд")
    centers=review.get("fitted_center",{})
    rows=[]
    for key,label in (("pmra","Движение по RA*, мсд/год"),("pmdec","Движение по Dec, мсд/год"),
                      ("parallax","Параллакс, мсд"),("radial_velocity","Лучевая скорость, км/с")):
        if key in centers:
            ref=review.get("references",{}).get(key,{})
            rows.append({"Параметр":label,"Центр группы":round(centers[key],4) if centers[key] is not None else None,
                         "Справочник":ref.get("value"),"Публикация":ref.get("bibcode")})
    if rows:
        st.dataframe(rows,hide_index=True,width="stretch")
        st.caption("Здесь показан центр группы в модели. В результатах средние измерения звёзд рассчитаны отдельно с весами по вероятности.")
    if review.get("start_overlap") is not None:
        st.write(f'Совпадение списков кандидатов при двух стартах · {review["start_overlap"]:.1%}'.replace(".",","))
        st.caption("Доля общих кандидатов среди всех, кого выбрал хотя бы один расчёт. Оба расчёта используют одни наблюдения.")
    if review.get("legacy"):
        st.caption("Для старого запуска доступны проверки сохранённых параметров. Чтобы сравнить два старта, пересчитайте исследование.")
    with st.expander("Подробности внутренней проверки"):
        st.json(review,expanded=False)


def show_catalogue_check(research, identity):
    cached=vb_archive(research.store.root).is_file()
    st.subheader("Сравнение с опубликованным каталогом")
    st.write("[Васильев и Баумгардт, 2021](https://doi.org/10.5281/zenodo.4891252) оценили членство по данным Gaia EDR3. "
             "В двух релизах есть общие наблюдения. CatBoost и случайный лес обучены на оценках из других областей этого каталога. Совпадение не доказывает принадлежность каждой звезды.")
    if not cached:
        st.caption("При первом сравнении GCRP скачает 119 МБ с Zenodo и сохранит каталог для следующих запусков. Ключ Gaia не нужен.")
    if st.button("Сравнить с каталогом" if cached else "Скачать каталог и сравнить",key="vb-"+identity):
        try:
            with st.spinner("Проверяем каталог и сопоставляем положения звёзд…"):
                compare_vb_catalogue(research,identity)
            st.success("Сравнение сохранено. Исходные вероятности не менялись.")
        except requests.RequestException:
            st.warning("Не удалось получить каталог с Zenodo. Проверьте соединение и повторите попытку.")
        except (OSError,ValueError,KeyError) as exc:
            st.warning(f"Сравнение не завершено. {exc}")


def show_metrics(check):
    def percent(key):
        value=check.get(key)
        return "Нет оценки" if value is None else f"{value:.1%}".replace(".",",")
    if "threshold" in check:
        st.write(f'Порог отбора {check["threshold"]:.0%} · в тесте {check["confident_test_rows"]:,} звёзд с оценкой и уверенной меткой')
        a,b=st.columns(2)
        a.metric("Точность отбора",percent("precision_among_labelled_sources"),
                 help="Доля отмеченных в каталоге членов среди отобранных в размеченной выборке.")
        b.metric("Найдено членов каталога",percent("selection_recall_including_unscored_positives"),
                 help="Доля отобранных среди сопоставленных членов каталога, включая звёзды без оценки GCRP.")
        st.caption("Результаты относятся к сопоставленным звёздам тестовой части. Неизвестное членство не считается признаком фона.")
        if check.get("known_negative",0)<30:
            st.caption("Мало размеченных звёзд поля. По этой выборке трудно судить о доле ложных совпадений.")
    with st.expander("Метрики и ограничения"):
        st.json({k:v for k,v in check.items() if k!="reliability_bins"})
