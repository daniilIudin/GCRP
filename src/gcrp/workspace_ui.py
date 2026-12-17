"""Navigation, compact summaries and shared visual hierarchy for the local panels."""
from html import escape
from urllib.parse import quote

import streamlit as st

from . import __version__


# Keep the native radio inputs for keyboard navigation and screen readers.
NAV_ICONS = {
    "Каталог":"M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z",
    "Исследования":"M9 3h6 M10 3v7L4 20q0 1 1 1h14q1 0 1-1L14 10V3 M8 14h8",
    "Сравнение":"M3 19h18 M5 15V8 M10 15V4 M15 15v-5 M20 15V6",
    "Проекты":"M3 5h7l2 3h9v12H3z",
    "Поиск звезды":"M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0 M16 16l5 5 M10.5 7v6 M7.5 10h6",
    "Доступ к Gaia":"M10 15H7a4 4 0 0 1 0-8h4 M14 7h3a4 4 0 0 1 0 8h-4 M8 11h8",
    "Хранилище":"M3 6a9 3.5 0 1 1 18 0 9 3.5 0 1 1-18 0 M3 6v12a9 3.5 0 0 0 18 0V6 M3 12a9 3.5 0 0 0 18 0",
    "Инструкция":"M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14",
}


def navigation(sections, change):
    rules=[]
    for index,name in enumerate(sections):
        svg=f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="{NAV_ICONS[name]}"/></svg>'
        rules.append(f'.st-key-gcrp_section label:has(input[value="{index}"])::before' +
                     '{mask:url("data:image/svg+xml,'+quote(svg,safe="")+'") center/contain no-repeat}')
    logo="""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40" aria-hidden="true">
        <ellipse cx="20" cy="20" rx="20" ry="9" stroke="#6dd9cd" fill="none" stroke-width="1.6" transform="rotate(-38 20 20)"/>
        <path d="M20 8 Q21 19 31 20 Q21 21 20 32 Q19 21 9 20 Q19 19 20 8" fill="#6dd9cd"/>
        <circle cx="10" cy="9" r="2" fill="#ffc44f"/><circle cx="32" cy="29" r="1.6" fill="#afbefd"/></svg>"""
    rules.append('.gcrp-logo{background:url("data:image/svg+xml,'+quote(logo,safe="")+'") center/contain no-repeat}')
    st.html("<style>"+CSS+"".join(rules)+"</style>")
    st.html(f"""<div class="gcrp-brand"><span class="gcrp-logo" aria-hidden="true"></span>
        <span><b>GCRP</b><small>Gaia DR4</small></span><span class="gcrp-version">{__version__}</span></div>""")
    return st.radio("Раздел",sections,key="gcrp_section",on_change=change,label_visibility="collapsed",width="stretch")


def metric_strip(items, compact=False):
    style="gcrp-stats compact" if compact else "gcrp-stats"
    cells="".join(f'<div><span>{escape(label)}</span><strong>{escape(value)}</strong>'
                  f'<small>{escape(detail)}</small></div>' for label,value,detail in items)
    st.html(f'<div class="{style}">{cells}</div>')


def go_to(identity,section,view=None):
    st.session_state["profile-view-"+identity]=section
    if view:
        st.session_state["plots-mode-"+identity]=view


def overview_actions(identity):
    with st.container(horizontal=True,gap="xsmall",key="result-actions"):
        for title,icon,section,view in [
            ("Список звёзд","list_alt","Звёзды",None),("Карта неба","travel_explore","Диаграммы","Карта неба"),
            ("Своя диаграмма","tune","Диаграммы","Своя диаграмма"),("Скачать","download","Экспорт",None)]:
            st.button(title,icon=f":material/{icon}:",on_click=go_to,args=(identity,section,view),
                      key=f"jump-{identity}-{icon}")


def format_count(n):
    return f"{n:,}".replace(","," ")


def overview_numbers(total, members, probability, unscored, high, failed):
    show=members is not None and not failed and unscored!=total
    detail="Все обнаруженные источники"
    if unscored is not None and not failed:
        detail=f"Без оценки · {format_count(unscored)}"
    cells=[("В области Gaia",format_count(total),detail)]
    if show:
        threshold=f"{high*100:g}".replace(".",",")
        cells.extend([("Высокая вероятность",format_count(members),f"Порог членства · от {threshold}%"),
                      ("Сумма вероятностей",f"{probability:,.1f}".replace(","," ").replace(".",","),
                       "Ожидаемое число членов среди оценённых")])
    metric_strip(cells)


CSS="""
.block-container{padding-inline:clamp(1rem,3.8vw,3.5rem);max-width:1310px}
[data-testid="stMain"] h1{font-size:clamp(1.95rem,3.2vw,2.5rem);font-weight:680;line-height:1.16;padding-bottom:.12rem}
[data-testid="stMain"] h3{font-size:1.28rem;letter-spacing:-.02em;padding-bottom:.25rem}
[data-testid="stCaptionContainer"] p{line-height:1.45}
[data-testid="stSidebar"] [data-testid="stSidebarContent"]{background:color-mix(in srgb,var(--secondary-background-color,#132139) 76%,var(--background-color,#0b1424))}
[data-testid="stSidebarUserContent"]{padding-top:.6rem}
[data-testid="stExpandSidebarButton"]{width:auto;min-width:5.7rem;padding-inline:.45rem;gap:.22rem}
[data-testid="stExpandSidebarButton"]::after{content:"Меню";font-size:.92rem;font-weight:550;color:#a6e2da}
.gcrp-brand{display:flex;align-items:center;gap:.72rem;margin:0 .28rem 1rem}
.gcrp-logo{height:39px;width:39px;flex:none}
.gcrp-brand b{font-size:1.28rem;letter-spacing:.025em;line-height:1.18}
.gcrp-brand small{display:block;color:#a6bad1;font-size:.81rem}
.gcrp-version{font-size:.77rem;margin-left:auto;border:1px solid #53667c87;border-radius:6px;padding:.13rem .38rem;color:#c1d1e4}
.st-key-gcrp_section,.st-key-gcrp_section [role="radiogroup"]{width:100%!important}
.st-key-gcrp_section [role="radiogroup"]{gap:.15rem}
.st-key-gcrp_section label[data-testid="stRadioOption"]{display:flex;align-items:center;width:100%!important;max-width:none!important;align-self:stretch;border-radius:9px;min-height:42px;padding:0 .75rem;gap:.72rem;color:color-mix(in srgb,currentColor 86%,transparent)}
.st-key-gcrp_section label[data-testid="stRadioOption"]>div>div:first-child:not([data-testid]){display:none}
.st-key-gcrp_section label[data-testid="stRadioOption"] p{font-size:.95rem;font-weight:470}
.st-key-gcrp_section label[data-testid="stRadioOption"]::before{content:'';height:19px;width:19px;background:currentColor;opacity:.87;flex:none}
.st-key-gcrp_section label[data-testid="stRadioOption"]:hover{background:#839fca18}
.st-key-gcrp_section label[data-selected="true"]{color:#81e7d8;background:#52d5bf20}
.st-key-gcrp_section label[data-selected="true"] p{font-weight:650}
.st-key-gcrp_section label:has(input:focus-visible){outline:2px solid #6dd9cd;outline-offset:1px}
.st-key-gcrp_section [role="radiogroup"] > div{width:100%!important}
.st-key-gcrp_section label:nth-of-type(6){margin-top:.75rem}
.st-key-gcrp_section{padding-bottom:.9rem;border-bottom:1px solid #8199b82b}
[data-testid="stLayoutWrapper"]:has(> .st-key-group-toolbar){position:sticky;top:4.05rem;z-index:20}
.st-key-group-toolbar{position:sticky;top:4.05rem;z-index:20;background:#232739;color:#fff4d8;border:1px solid #eeb75188;
 border-radius:12px;padding:.45rem .7rem;box-shadow:0 6px 16px #0002;justify-content:space-between}
.st-key-group-toolbar [data-testid="stElementContainer"]:first-child{min-width:0;flex:1}
.selection-summary{display:flex;gap:.65rem;align-items:center;line-height:1.26;min-width:0}
.selection-summary i{height:13px;width:13px;border:2px solid #ffc44f;box-shadow:0 0 0 4px #ffc44f17;border-radius:50%;flex:none}
.selection-summary span{min-width:0;display:block}
.selection-summary small,.selection-summary strong{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.selection-summary strong{font-size:.95rem;font-variant-numeric:tabular-nums}
.selection-summary small{color:#d7cdb4;font-size:.8rem;margin-top:.14rem}
.st-key-group-toolbar [data-testid="stButton"] button{background:#ffcf6a;color:#271c08;border:1px solid #ffd981;font-weight:600;white-space:nowrap;min-height:42px}
.st-key-group-toolbar [data-testid="stButton"] button:hover{background:#ffe0a2;color:#271c08}
.st-key-group-toolbar kbd{color:#452f06;background:#eeae43}
.gcrp-stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,185px),1fr));gap:.75rem}
.gcrp-stats>div{background:color-mix(in srgb,var(--secondary-background-color,#132139) 70%,transparent);
 padding:1rem 1.12rem;border-radius:12px;border:1px solid #849dba36;display:flex;flex-direction:column;gap:.38rem}
.gcrp-stats span{font-size:.9rem;font-weight:530}
.gcrp-stats strong{font-size:clamp(1.56rem,2.6vw,2.05rem);font-variant-numeric:tabular-nums;letter-spacing:-.025em;line-height:1.2}
.gcrp-stats>div:nth-child(2) strong{color:#6dd9cd}
.gcrp-stats small{font-size:.8rem;opacity:.74;line-height:1.3}
.gcrp-stats.compact{gap:.5rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,115px),1fr))}
.gcrp-stats.compact>div{padding:.5rem .75rem;gap:.17rem;border:0;border-radius:8px}
.gcrp-stats.compact span{font-size:.82rem;opacity:.8}
.gcrp-stats.compact strong{font-size:1.32rem}
.gcrp-stats small:empty{display:none}
.st-key-result-actions button p,.st-key-research-actions button p{white-space:nowrap}
.st-key-result-actions button{min-height:42px}
.st-key-examples [data-testid="stElementContainer"]:first-child,.st-key-recent-clusters [data-testid="stElementContainer"]:first-child{flex:0 0 5.5rem!important}
[class*="st-key-cat-card-"] [data-testid="stButton"] button>div,[class*="st-key-open-research-"] button>div,
[class*="st-key-cat-card-"] [data-testid="stButton"] button>div>span,[class*="st-key-open-research-"] button>div>span{width:100%;justify-content:space-between!important}
[class*="st-key-cat-card-"] [data-testid="stButton"] button,[class*="st-key-open-research-"] button{
 justify-content:space-between;text-align:left;min-height:34px;padding:.1rem 0;color:#83dfd5}
[class*="st-key-cat-card-"] [data-testid="stButton"] button p,[class*="st-key-open-research-"] button p{
 font-size:1.14rem!important;font-weight:650;line-height:1.3;overflow-wrap:anywhere}
[class*="st-key-cat-card-"]:hover,[class*="st-key-run-card-"]:hover{border-color:#60ccbf99}
[class*="st-key-cat-card-"] [data-testid="stText"]{font-family:inherit;font-size:.92rem;line-height:1.22}
[class*="st-key-profile-view-"] [role="tablist"]{gap:.38rem .95rem}
[class*="st-key-profile-view-"] [role="tab"] p{font-size:.96rem;font-weight:520}
[class*="st-key-profile-view-"] [role="tab"][aria-selected="true"] p{font-weight:660}
@media(max-width:750px){
 [class*="st-key-profile-view-"] [role="tablist"]{flex-wrap:wrap;height:auto;gap:.12rem .75rem;overflow:visible}
 [class*="st-key-profile-view-"] [role="tab"] p{font-size:.88rem}
 .block-container{padding-inline:1rem}
 .st-key-group-toolbar{padding:.38rem .5rem;gap:.4rem}
 .selection-summary{gap:.42rem}
 .selection-summary i{width:10px;height:10px}
 .selection-summary strong,.st-key-group-toolbar [data-testid="stButton"] button p{font-size:.83rem!important}
 .st-key-group-toolbar [data-testid="stButton"] button{padding-inline:.45rem;gap:.25rem}
 .st-key-group-toolbar kbd{display:none}
 .gcrp-stats:not(.compact)>div{display:grid;grid-template-columns:1fr auto;padding:.68rem .82rem;gap:.08rem .4rem;align-items:center}
 .gcrp-stats:not(.compact) strong{grid-area:1/2/3/3;font-size:1.48rem}
 .gcrp-stats:not(.compact){gap:.38rem;grid-template-columns:1fr}
 .gcrp-stats:not(.compact) small{font-size:.75rem}
 .st-key-result-actions button p{font-size:.87rem}
}
@media(max-width:390px){
 .selection-summary i{display:none}
 .selection-summary strong{white-space:normal}
 .selection-summary small{display:none}
}
"""


def parameter_table(params):
    names={"pmra":"Собственное движение по RA*", "pmdec":"Собственное движение по Dec",
           "parallax":"Параллакс", "radial_velocity":"Лучевая скорость",
           "observed_member_expectation":"Ожидаемое число членов"}
    units={"mas/yr":"мсд/год","mas":"мсд","km/s":"км/с","detected sources":"звёзд"}
    rows=[]
    def fmt(n):
        return "—" if n is None else f"{n:.6g}".replace(".",",")
    for item in params:
        name=item["Параметр"]
        unit=item.get("unit")
        rows.append({"Параметр":names.get(name,name),"Оценка":fmt(item.get("value")),
            "Нижняя граница":fmt(item.get("lower")),"Верхняя граница":fmt(item.get("upper")),
            "Единица":units.get(unit,unit)})
    st.dataframe(rows,hide_index=True,width="stretch")
    with st.expander("Методы и ограничения",icon=":material/info:"):
        st.caption("Границы учитывают погрешности в рамках модели. Систематические ошибки Gaia могут быть больше.")
        st.dataframe(params,hide_index=True,width="stretch",column_config={"method":"Метод","origin":"Происхождение",
            "limitations":"Ограничения","value":"Оценка","unit":"Единица","lower":"Нижняя граница","upper":"Верхняя граница"})
