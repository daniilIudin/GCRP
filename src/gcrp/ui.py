from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import streamlit as st

from gcrp.workspace_ui import navigation, overview_numbers, overview_actions, format_count
from gcrp.chart_guide import RECOVERY_GUIDE, RELIABILITY_GUIDE, recovery_figure, reliability_figure
from gcrp.explore_ui import load_sources, show_charts
from gcrp.star_insight import show_explanation
from gcrp.cluster_compare_ui import show_cluster_comparison
from gcrp.config import Settings
from gcrp.storage import Store
from gcrp.research import Research,TAP_PRODUCT_GROUPS
from gcrp.jobs import Queue,Worker
from gcrp.geometry import default_region,Region
from gcrp.membership import MembershipConfig
from gcrp.model_ui import choose_models,show_contributions,show_ensemble
from gcrp.fast_models import NAMES,COLUMNS
from gcrp.cluster_identity import ALGORITHM,saved_review
from gcrp.identity_ui import show_review,explain_review,show_catalogue_check,show_metrics
from gcrp.comparison import MEMBER_LABELS
from gcrp.analysis import serializable
from gcrp.normalize import star_records
from gcrp.display_preferences import format_display_time
from gcrp.desktop_ui import show_desktop_controls, is_network_panel
from gcrp.display_preferences import load_time_style
from gcrp.operations_ui import show_access_check_button, show_display_settings, show_download_mode, show_profile, show_latest_access, show_storage
from gcrp.task_ui import show_requests
from gcrp.guide_ui import show_guide
from gcrp.projects import Projects
from gcrp.projects_ui import show_projects
from gcrp.catalogue_ui import CATALOGUE_LABELS, choose_cluster, show_catalogue
from gcrp.cluster_search import useful_names
from gcrp.research_progress import RUN_STATES, research_progress
from gcrp.research_ui import show_failure, show_partial_download, show_progress, show_research_list, show_unconfirmed_tap


st.set_page_config(page_title="GCRP · Gaia DR4",page_icon="✦",layout="wide",initial_sidebar_state="auto")
st.markdown("""<style>
.block-container{padding-top:3.25rem;max-width:1300px}
h1{letter-spacing:-.035em}
[data-testid="stBaseButton-primary"]:not(:disabled){color:#09232b}
.st-key-gaia-request-table [aria-label="Show/hide columns"],
.st-key-gaia-request-table [title="Show/hide columns"]{display:none}
[class*="st-key-research-row-"] [data-testid="stHorizontalBlock"],
[class*="st-key-phase-layout-"] [data-testid="stHorizontalBlock"]{flex-wrap:wrap!important}
[class*="st-key-research-row-"] [data-testid="stHorizontalBlock"]:has([data-testid="stHorizontalBlock"]) > [data-testid="stColumn"]{
  flex:1 1 425px!important;min-width:min(100%,425px)!important
}
[class*="st-key-phase-layout-"] [data-testid="stColumn"]:first-child{
  flex:1 1 136px!important;min-width:min(100%,136px)!important
}
[class*="st-key-phase-layout-"] [data-testid="stColumn"]:last-child{
  flex:2 1 230px!important;min-width:min(100%,230px)!important
}
.st-key-linked-views [data-testid="stHorizontalBlock"]{flex-wrap:wrap!important}
.st-key-linked-views [data-testid="stColumn"]{flex:1 1 280px!important;min-width:min(100%,280px)!important}
@media(max-width:640px){
  .block-container{padding-top:3.3rem}
  [data-testid="stHeading"] h1{font-size:1.85rem;line-height:1.15}
  [data-testid="stTabs"] [role="tablist"]{
    flex-wrap:wrap;height:auto;overflow:visible;gap:.1rem .65rem
  }
  [data-testid="stTabs"] [data-testid="stTab"]{padding:.35rem 0;border-bottom:2px solid transparent}
  [data-testid="stTabs"] [role="tab"][aria-selected="true"]{border-bottom-color:currentColor}
  [data-testid="stTabs"] .react-aria-SelectionIndicator,
  [data-testid="stTabsScrollLeft"],[data-testid="stTabsScrollRight"]{display:none}
}
.block-container:has(.st-key-chart-nav){max-width:1540px;padding-inline:clamp(1rem,3vw,3.5rem)}
.st-key-chart-layout{container-type:inline-size}
.st-key-chart-tools [data-testid="stButtonGroup"] button{padding-inline:6px;min-width:0}
.st-key-chart-tools [data-testid="stButtonGroup"] button p{font-size:.84rem!important}
.st-key-chart-preview .chart-heading{font-size:1.28rem;line-height:1.28;font-weight:650;letter-spacing:-.018em;overflow-wrap:anywhere}
.st-key-chart-preview .chart-count{font-size:.875rem;color:color-mix(in srgb,currentColor 78%,transparent);margin-top:.25rem;line-height:1.4}
.st-key-chart-preview .chart-count b{color:#6dd9cd;font-variant-numeric:tabular-nums;font-weight:600}
.st-key-chart-tools{background:color-mix(in srgb,var(--secondary-background-color,#132139) 48%,transparent)}
.st-key-chart-layout [data-testid="stWidgetLabel"] p{font-weight:500}
.st-key-chart-layout [data-testid="stButtonGroup"] button p{font-size:.89rem}
.st-key-chart-layout [data-testid="stPopover"] button p{white-space:nowrap}
.st-key-chart-tools [data-testid="stSelectbox"]{min-width:0}
.st-key-chart-tools :is([class*="-swap"],[class*="-reset "],[class$="-reset"]) button p{
 position:absolute;width:1px;height:1px;clip-path:inset(50%);overflow:hidden;white-space:nowrap}
.st-key-chart-tools :is([class*="-swap"],[class*="-reset "],[class$="-reset"]) button{width:40px;min-width:40px;gap:0;padding:0}
.st-key-chart-tools :is([class*="-swap"],[class*="-reset "],[class$="-reset"]){max-width:40px}
.st-key-chart-preview [data-testid="stPlotlyChart"]{overflow:hidden}
.st-key-chart-preview [data-testid="stCaptionContainer"] p{line-height:1.42}
.st-key-chart-nav [data-testid="stButtonGroup"] button{min-height:40px}
@container (min-width:780px){
 .st-key-chart-layout [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .st-key-chart-tools) > [data-testid="stColumn"]:first-child{
     flex:0 0 clamp(305px,32%,350px)!important;min-width:0!important}
 .st-key-chart-layout [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .st-key-chart-tools) > [data-testid="stColumn"]:last-child{
     flex:1 1 0!important;min-width:0!important}
}
@container (max-width:779px){
 .st-key-chart-layout [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .st-key-chart-tools) > [data-testid="stColumn"]{
     flex:1 1 100%!important;min-width:0!important}
}
@media(max-width:640px){
 .st-key-chart-tools,.st-key-chart-preview{padding:.62rem!important}
 .st-key-chart-tools [data-testid="stButtonGroup"] button p{font-size:.80rem!important}
 .st-key-chart-preview .chart-heading{font-size:1.04rem}
 .st-key-chart-nav [data-testid="stButtonGroup"] button p{font-size:.87rem}
}
</style>""",unsafe_allow_html=True)


@st.cache_resource
def session_settings():
    return Settings.load()


@st.cache_resource
def resources(data_dir, _settings):
    research=Research(Store(data_dir));queue=Queue(research)
    worker=Worker(queue,_settings).start()
    return research,queue,worker


network_panel=is_network_panel()
settings=session_settings()
research,queue,worker=resources(settings.data_dir,settings)
worker.update_settings(settings)
store=research.store
external_worker=worker.waiting_for_worker.is_set()


def refresh_credentials():
    session_settings.clear()
    worker.update_settings(session_settings())


def enqueue_ui_task(run_id,operation="full",*,retry_tap=None):
    task=queue.get(queue.enqueue(run_id,operation,retry_tap=retry_tap))
    number=task["display_id"]
    st.session_state["task_notice"]=number


def _open_section(section):
    st.session_state["gcrp_section"]=section


def show_researches():
    st.query_params.pop("cluster",None)
    st.session_state["research_create_open"]=False
    _open_section("Исследования")


def open_new_research(cluster_id=None,extends=None):
    show_researches()
    st.session_state["research_create_open"]=True
    st.session_state["research_create_cluster"]=cluster_id
    st.session_state["research_extends"]=extends


def open_research(cluster_id,run_id):
    st.session_state["research_create_open"]=False
    st.query_params["cluster"]=cluster_id
    st.session_state["preferred_run"]=run_id


def clear_research_navigation():
    st.query_params.pop("cluster",None)
    st.session_state["research_create_open"]=False


def load_json(path):return json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).exists() else None


def valid_source_id(value):
    return value.isascii() and value.isdecimal() and len(value)<=19 and 0<int(value)<2**63


def display_star(run_id,source):
    record=star_records(research,run_id,source)
    st.subheader(f"Gaia DR4 {record['source_id']}")
    if not record.get("normalized"):
        st.info("В итоговой таблице исследования этой звезды нет. Сохранённые измерения доступны ниже.")
    if record.get("membership"):
        folder=Path(research.get(run_id)["folder"])
        preview=record.get("membership_stage")=="primary_checkpoint"
        check=saved_review(folder,preview=preview)
        if check.get("status")=="failed_scientific_check":
            show_review(check)
        member=record["membership"][0];probability=serializable(member["p_member"])
        missing="Нет надёжной оценки" if check.get("status")=="failed_scientific_check" else "Недостаточно данных"
        if check.get("status")=="failed_scientific_check":probability=None
        st.metric("Вероятность принадлежности к скоплению",f"{probability:.1%}".replace(".",",") if probability is not None else missing)
        if check.get("status")!="failed_scientific_check":
            show_contributions(member)
            if record.get("normalized"):
                model=load_json(folder/("primary_model.json" if preview else "model.json")) or {}
                report={} if preview else (load_json(folder/"report.json") or {})
                show_explanation(record["normalized"][0],member,model,report)
        if check and check.get("status")!="failed_scientific_check" and member.get("p_with_cmd") is not None and not check.get("legacy"):
            score=serializable(member["p_with_cmd"])
            if score is not None:st.caption(f"С учётом цвета и яркости · {score:.1%}. Отдельная экспериментальная оценка.")
    if record.get("normalized"):
        measurement=record["normalized"][0]
        fields={"phot_g_mean_mag":"Звёздная величина G","parallax":"Параллакс, mas",
                "pmra":"Собственное движение по RA, mas/год","pmdec":"Собственное движение по Dec, mas/год",
                "radial_velocity":"Лучевая скорость, км/с"}
        rows=[{"Измерение":label,"Значение":measurement[key]} for key,label in fields.items()
              if measurement.get(key) is not None]
        if rows:
            st.dataframe(rows,hide_index=True,width="stretch")
    with st.expander("Исходные таблицы и расчётные данные"):
        for table,rows in sorted(record["tables"].items()):
            if rows:
                with st.expander(f"{table} · {len(rows)} строк"):
                    st.json(serializable(rows),expanded=False)
                    provenance=record["table_provenance"].get(table)
                    if provenance:st.json(serializable(provenance),expanded=False)
        with st.expander("Расчётные параметры"):
            st.json(serializable({k:v for k,v in record.items() if k not in ("tables","table_provenance")}),expanded=False)
        st.download_button("Скачать данные звезды (JSON)",json.dumps(serializable(record),ensure_ascii=False,indent=2),
            file_name=f"gaia-{record['source_id']}.json",mime="application/json")


def source_page():
    st.title("Поиск звезды")
    st.caption("Введите номер Gaia из таблицы «Звёзды». Поиск идёт по сохранённым исследованиям.")
    with st.form("source_lookup"):
        source=st.text_input("Gaia source_id",value=st.query_params.get("source","")).strip()
        if st.form_submit_button("Найти звезду",type="primary"):
            if not valid_source_id(source):st.error("Нужен числовой ID Gaia. Скопируйте его из таблицы звёзд.")
            else:st.query_params["source"]=str(int(source))
    selected=st.query_params.get("source","")
    if not valid_source_id(selected):return
    with store.connection() as db:
        matches=[dict(row) for row in db.execute("""SELECT r.id,r.created_at,r.state,c.primary_name
            FROM research_runs r JOIN clusters c ON c.id=r.cluster_id
            JOIN (SELECT run_id FROM source_index WHERE source_id=? UNION
                  SELECT run_id FROM source_aliases WHERE raw_source_id=?) hits ON hits.run_id=r.id
            ORDER BY r.created_at DESC""",(selected,selected))]
    if not matches:
        st.info("В локальных исследованиях этот ID пока не найден.")
        return
    chosen=0
    if len(matches)>1:
        chosen=st.selectbox("Сохранённое исследование",range(len(matches)),
            format_func=lambda i:f"{matches[i]['primary_name']} · {format_display_time(matches[i]['created_at'],time_style)}")
    else:
        st.caption(f"Найдена в исследовании {matches[0]['primary_name']}")
    display_star(matches[chosen]["id"],selected)


@st.cache_data(max_entries=8,ttl=20)
def member_categories(folder, version, membership_file):
    if not membership_file:
        return []
    import pyarrow.compute as pc

    table=pq.read_table(Path(folder)/membership_file,columns=["category"])
    return sorted(name for name in pc.unique(table["category"]).to_pylist() if name is not None)


@st.cache_data(max_entries=8,ttl=20)
def profile_totals(folder, version, membership_file):
    folder=Path(folder)
    total=pq.ParquetFile(folder/"normalized.parquet").metadata.num_rows
    if not membership_file:
        return total, None, None, None
    table=pq.read_table(folder/membership_file,columns=["p_member","category"])
    probabilities=table["p_member"].to_pandas()
    member_count=int((table["category"].to_pandas()=="high_probability_member").sum())
    return total, member_count, float(probabilities.sum()), int(total-probabilities.notna().sum())


def profile_membership(folder,progress):
    if (folder/"report.json").is_file() and (folder/"membership.parquet").is_file():
        return "membership.parquet"
    if (progress and progress.get("primary_checkpoint_ready")
            and (folder/"primary_checkpoint.json").is_file() and (folder/"primary_membership.parquet").is_file()):
        return "primary_membership.parquet"
    return None


@st.fragment(run_every="4s")
def refresh_active_profile(run_id,state,membership_file,active):
    current=research.get(run_id)
    folder=Path(current["folder"])
    if (current["state"]!=state or queue.has_active(run_id)!=active
            or profile_membership(folder,load_json(folder/"analysis_progress.json"))!=membership_file):
        st.rerun()
    jobs=queue.list(run_id=run_id,limit=1)
    if jobs and jobs[0].get("retry_at") and jobs[0]["state"]=="queued":
        pending=jobs[0]
        when=format_display_time(pending["retry_at"],time_style)
        st.info(f"Загрузка продолжится автоматически. Следующая попытка {when} ({pending['retries']} из 3). "
                "Уже сохранённые данные останутся на месте.")
        if st.button("Продолжить сейчас",key=f"retry-now-{run_id}",disabled=external_worker):
            queue.retry_now(pending["id"])
            st.rerun()
        show_failure(store,pending,current,network_panel=network_panel)
    show_progress(research_progress(store.root,current,jobs[0] if jobs else None),f"profile-progress-{run_id}",
                  counts=store.request_counts(run_id))


@st.fragment(run_every="5s")
def request_journal(run_id=None):
    show_requests(store,run_id,time_style=time_style,allow_retry=not worker.waiting_for_worker.is_set())


@st.fragment(run_every="4s")
def show_worker_status():
    if worker.waiting_for_worker.is_set()!=external_worker:
        st.rerun()
    if external_worker:
        hint = ("Когда загрузки закончатся, закройте прежнюю версию через «Управление сеансами» в боковом меню."
                if desktop else "Когда загрузки закончатся, закройте прежний сеанс.")
        st.info("Общую очередь ведёт другой сеанс GCRP. Здесь виден текущий прогресс. " + hint)


def show_star_list(identity,folder,version,membership_file):
    columns=("ra","dec","phot_g_mean_mag","pmra","pmdec","radial_velocity")
    extra=()
    categories=member_categories(str(folder),version,membership_file)
    with st.container(horizontal=True,vertical_alignment="bottom",key="stars-filters"):
        cat=st.selectbox("Категория членства",[None,*categories],key="star-category-"+identity,
                         format_func=lambda value: MEMBER_LABELS.get(value,value) if value else "Все источники")
        order_by=st.selectbox("Сортировка",["Как в каталоге","Сначала вероятные члены","Сначала яркие"] if membership_file
                            else ["Как в каталоге","Сначала яркие"],key="star-order-"+identity)
    if membership_file and "models_scored" in pq.ParquetFile(folder/membership_file).schema_arrow.names:
        if st.checkbox("Показать оценки каждой модели",key="show-scores-"+identity):
            extra=(*COLUMNS.values(),"models_scored")
    data=load_sources(str(folder),version,membership_file,columns,("category","p_member",*extra))
    view=data if cat is None else data[data.category==cat]
    sort_key={"Сначала вероятные члены":"p_member","Сначала яркие":"phot_g_mean_mag"}.get(order_by)
    if sort_key and sort_key in view:
        view=view.sort_values(sort_key,ascending=sort_key!="p_member",kind="stable",na_position="last")
    if len(view):
        page_key=f"star-page-{identity}-{cat}-{sort_key}"
        page_size=100
        page=min(st.session_state.get(page_key,0), (len(view)-1)//page_size)
        start=page*page_size
        shown=view.iloc[start:start+page_size].copy()
        shown["source_id"]=shown.source_id.astype(str)
        if "category" in shown:
            shown["category"]=shown.category.map(lambda value: MEMBER_LABELS.get(value,value))
        order=("source_id","p_member","category",*extra,"phot_g_mean_mag","pmra","pmdec","ra","dec","radial_velocity")
        shown=shown[[name for name in order if name in shown]]
        grid_key=f"source-grid-{identity}-{cat}-{sort_key}-{page}"

        def open_selected_source():
            rows=st.session_state[grid_key].selection.rows
            if rows and rows[0]<len(shown):
                st.session_state["star_"+identity]=shown.source_id.iloc[rows[0]]

        st.caption(f"Показаны строки {start+1}–{start+len(shown)} из {format_count(len(view))}. Нажмите на строку, чтобы открыть звезду.")
        st.dataframe(shown,hide_index=True,width="stretch",key=grid_key,on_select=open_selected_source,
                     selection_mode="single-row",column_config={
            "source_id":"Gaia source_id", "category":"Категория",
            "models_scored":"Оценок",
            **{v:st.column_config.NumberColumn(NAMES[k],format="%.4f") for k,v in COLUMNS.items()},
            "p_member":st.column_config.NumberColumn("P членства",format="%.4f"),
            "ra":"RA, °","dec":"Dec, °","phot_g_mean_mag":"G, зв. вел.",
            "pmra":"μ RA, mas/год","pmdec":"μ Dec, mas/год","radial_velocity":"RV, км/с",
        })
        prev,count,following=st.columns([1,2,1],vertical_alignment="center")
        if prev.button("Предыдущие",disabled=page==0,width="stretch"):
            st.session_state[page_key]=page-1
            st.rerun()
        count.caption(f"{start+1}–{min(start+page_size,len(view))} из {len(view):,}")
        if following.button("Следующие",disabled=(page+1)*page_size>=len(view),width="stretch"):
            st.session_state[page_key]=page+1
            st.rerun()
        default_source=str(shown.source_id.iloc[0])
    else:
        st.info("В этой выборке нет источников.")
        default_source=""
    with st.form("star_lookup_"+identity):
        source=st.text_input("Gaia source_id",value=default_source).strip()
        if st.form_submit_button("Открыть все данные звезды"):
            if not valid_source_id(source):st.error("Введите положительный 64-битный source_id.")
            else:st.session_state["star_"+identity]=str(int(source))
    if st.session_state.get("star_"+identity):
        display_star(identity,st.session_state["star_"+identity])


def run_setup(cluster,previous=None):
    from gcrp.discovery import DELIVERY_PRODUCTS

    st.subheader(" ".join(cluster["primary_name"].split()))
    aliases=useful_names(cluster["primary_name"],cluster["aliases"])
    if aliases:
        st.caption(" · ".join(aliases))
    initial=previous["config"] if previous else {}
    try:
        region=Region(**initial["region"]) if previous else default_region(cluster)
    except ValueError:
        st.warning("Для запуска нужны координаты центра скопления.")
        return
    with st.container(border=True,gap="small"):
        st.markdown("**Область и данные Gaia**")
        mode=st.radio("Что исследовать",["basic","extended"],index=int(bool(previous)),horizontal=True,label_visibility="collapsed",
                      format_func={"basic":"Звёзды скопления","extended":"Дополнительные данные"}.__getitem__,
                      key=f'scope-{previous["id"] if previous else cluster["id"]}')
        if mode=="basic":
            st.caption("Основной каталог Gaia даёт положение и движение звёзд, яркость и лучевую скорость там, где она измерена.")
        elif previous:
            st.caption("Выбранные данные сохранятся как отдельное исследование. Сохранённая выборка Gaia будет использована при том же радиусе.")
        radius=st.number_input("Радиус области, °",min_value=.001,max_value=90.,
                               value=float(region.radius_deg),format="%.3f",
                               help="Размер области вокруг скопления, из которой приложение возьмёт звёзды Gaia.")
        groups=[]
        delivery=[]
        delivery_text=None
        images=expanded_sources=all_tables=False
        if mode=="extended":
            groups=st.multiselect("Какие данные добавить",list(TAP_PRODUCT_GROUPS),format_func=TAP_PRODUCT_GROUPS.__getitem__)
            delivery=st.multiselect("Эпохальные и спектральные данные",sorted(DELIVERY_PRODUCTS),
                                    help="Gaia Data Delivery выдаёт эти данные отдельными файлами по списку звёзд.")
            if delivery:
                scope=st.radio("Источники для дополнительных продуктов",["По списку source_id","Вся область"])
                if scope=="По списку source_id":
                    delivery_text=st.text_area("Gaia DR4 source_id",help="Разделяйте ID пробелами, запятыми или переносами строк.")
            with st.expander("Широкая выборка и изображения"):
                expanded_sources=st.checkbox("Добавить источники из расширенных каталогов Gaia",
                                             help="Включает специализированные списки источников плотных областей и ярких звёзд.")
                images=st.checkbox("Скачать FITS-изображения плотных областей",help="Объём загрузки может быть большим.")
                all_tables=st.checkbox("Добавить все доступные дополнительные таблицы TAP",
                                      help="Этот режим может потребовать много запросов. Выбранные выше группы он тоже включает.")
    with st.container(border=True,gap="small"):
        defaults=MembershipConfig(**initial.get("model",{}))
        selected_models=choose_models("start-"+(previous["id"] if previous else cluster["id"]),cluster,
                                      {**asdict(region),"radius_deg":radius},defaults.models)
        use_xd="xd" in selected_models
        with st.expander("Настройки расчёта"):
            components=st.number_input("Компоненты звёздного поля",min_value=1,max_value=8,value=defaults.field_components,disabled=not use_xd)
            rv=st.checkbox("Использовать лучевые скорости",value=defaults.use_rv,disabled=not use_xd)
            cmd=st.checkbox("Отдельно оценить влияние цвета и яркости",value=defaults.use_cmd,disabled=not use_xd,
                            help="Выгружается как p_with_cmd. До внешней проверки этот эксперимент не меняет основную вероятность.")
            fresh=st.checkbox("Заново получить данные из архива",value=False,
                              help="При выключении используется проверенный локальный кэш.")
    if st.button("Запустить исследование",icon=":material/play_arrow:",type="primary",disabled=external_worker or not selected_models):
        if mode=="extended" and not (groups or delivery or images or expanded_sources or all_tables):
            st.info("Выберите, какие дополнительные данные нужны исследованию.")
            return
        model={**asdict(defaults),"models":selected_models,"field_components":int(components),"use_rv":rv,"use_cmd":cmd and use_xd}
        try:
            footprint=region if radius==region.radius_deg and previous else Region(
                region.ra,region.dec,radius,"User-selected footprint; includes field")
            run=research.create(cluster["id"],footprint,
                products="all" if groups or all_tables else [],delivery=delivery,delivery_source_ids=delivery_text,model=model,
                images=images,fresh_data=fresh,positional=None if expanded_sources else ["gaia_source"],
                associations=expanded_sources,mode=mode,product_groups=[] if all_tables else groups,
                extends=previous["id"] if previous else None)
        except ValueError as error:
            st.error(str(error))
        else:
            enqueue_ui_task(run["id"])
            open_research(cluster["id"],run["id"])
            st.rerun()


@st.fragment(run_every="5s")
def research_list():
    show_research_list(research,queue,open_research,time_style)


def research_page():
    if not st.session_state.get("research_create_open"):
        with st.container(horizontal=True,vertical_alignment="center",key="run-heading"):
            st.title("Исследования",anchor=False)
            st.button("Новое исследование",type="primary",icon=":material/add:",on_click=open_new_research)
        from gcrp.series_ui import show_series
        if st.session_state.pop("series-collapse",False):
            st.session_state.pop("research-tool",None)
        def select_tool(tool):
            st.session_state["research-tool"]=None if st.session_state.get("research-tool")==tool else tool
        tool=st.session_state.get("research-tool")
        with st.container(horizontal=True,gap="xsmall",key="research-actions"):
            st.button("Серия исследований",icon=":material/playlist_add:",on_click=select_tool,args=("series",),
                      type="secondary" if tool=="series" else "tertiary",
                      help="Поставить несколько скоплений в очередь одним списком.")
            if not network_panel:
                st.button("Импортировать исследование",icon=":material/file_upload:",on_click=select_tool,args=("import",),
                          type="secondary" if tool=="import" else "tertiary",help="Открыть файл GCRP, полученный от коллеги.")
        if tool=="import" and not network_panel:
            from gcrp.sharing_ui import show_research_import
            show_research_import(research,open_research)
        show_series(research,queue,open_research,time_style,external_worker,planning=tool=="series")
        research_list()
        return

    st.button("К исследованиям",icon=":material/arrow_back:",type="tertiary",on_click=show_researches)
    st.title("Новое исследование")
    cluster_id=st.session_state.get("research_create_cluster")
    if cluster_id:
        st.button("Выбрать другое скопление",icon=":material/swap_horiz:",type="tertiary",on_click=open_new_research)
        extends=st.session_state.get("research_extends")
        run_setup(research.catalogue.get(cluster_id),research.get(extends) if extends else None)
        return
    choose_cluster(research.catalogue,open_new_research)


def cluster_page(cluster_id, *, from_researches=False, from_project=False):
    try:cluster=research.catalogue.get(cluster_id)
    except KeyError:st.error("Запись не найдена");return
    back_label="К проектам" if from_project else "К исследованиям" if from_researches else "К каталогу"
    st.button(back_label,icon=":material/arrow_back:",
              type="tertiary",on_click=show_researches if from_researches else clear_research_navigation)
    st.title(" ".join(cluster["primary_name"].split()),anchor=False)
    host=cluster["host_galaxy"] or "Галактика не установлена"
    heading=[*useful_names(cluster["primary_name"],cluster["aliases"]),
             "Млечный Путь" if host=="Milky Way" else host,CATALOGUE_LABELS.get(cluster["status"],cluster["status"])]
    if cluster["ra_deg"] is not None and cluster["dec_deg"] is not None:
        heading.extend((f"RA {cluster['ra_deg']:.4f}°", f"Dec {cluster['dec_deg']:.4f}°"))
    st.caption(" · ".join(heading))
    cluster_research(cluster)
    show_cluster_reference(cluster)


def show_cluster_reference(cluster):
    reference=st.expander("Справка о скоплении",key=f'reference-{cluster["id"]}',on_change="rerun")
    if not reference.open:
        return
    with reference:
        names=list(dict.fromkeys(" ".join(alias.split()) for alias in cluster["aliases"]))
        if names:
            st.markdown("**Другие названия**")
            st.write(", ".join(names))
        st.markdown("**Данные из публикаций**")
        if cluster["literature"]:
            st.caption("Опубликованные оценки помогают сравнить результаты исследования с работами астрономов.")
            columns={"parameter":"Параметр","value":"Значение","uncertainty":"Погрешность","unit":"Единицы",
                     "bibcode":"Публикация (ADS)","source_id":"Каталог"}
            rows=pd.DataFrame(cluster["literature"])
            labels={"distance":"Расстояние от Солнца","radial_velocity":"Лучевая скорость",
                    "metallicity_feh":"Металличность [Fe/H]","parallax":"Параллакс",
                    "pmra":"Собственное движение по RA","pmdec":"Собственное движение по Dec",
                    "core_radius":"Радиус ядра","half_light_radius":"Радиус половины светимости"}
            rows["parameter"]=rows["parameter"].replace(labels)
            st.dataframe(rows[list(columns)].rename(columns=columns),hide_index=True,width="stretch")
        else:
            st.caption("Для этого объекта пока нет сохранённых оценок из публикаций.")
        if cluster["host_evidence"]:
            with st.expander("Источники каталога"):
                st.json(cluster["host_evidence"],expanded=False)


@st.fragment
def diagrams(run,folder,version,membership_file,failed_check):
    identity=run["id"]
    sections={"Готовые":"bar_chart","Лаборатория":"science","Своя диаграмма":"tune","Карта неба":"travel_explore"}
    with st.container(key="chart-nav"):
        view=st.pills("Раздел диаграмм",list(sections),default="Готовые",required=True,
            format_func=lambda name:f":material/{sections[name]}: {name}",key="plots-mode-"+identity,
            label_visibility="collapsed",wrap=True,persist_state="session")
    from gcrp.lab_ui import group_panel, laboratory
    allowed_member=None if failed_check else membership_file
    group_panel(store,run,allowed_member,view=="Лаборатория")
    if view=="Лаборатория":
        laboratory(run,allowed_member,display_star)
    elif view=="Готовые":
        show_charts(identity,folder,version,membership_file,failed_check,display_star)
    elif view=="Своя диаграмма":
        from gcrp.chart_editor import show_custom
        show_custom(store,identity,folder,version,allowed_member,display_star,research=research)
    else:
        from gcrp.sky_ui import show_sky
        show_sky(store,run,None if failed_check else membership_file,display_star)


def profile_requests(identity,job):
    requests=None if network_panel else st.expander("Запросы Gaia",key=f"profile-requests-{identity}",on_change="rerun")
    if requests and requests.open:
        with requests:
            if job:
                st.caption(f'Номер запуска · {job["display_id"]}')
            if job and job.get("error_type"):
                st.caption(f'Ошибка последней попытки · {job["error_type"]}')
            request_journal(identity)


def cluster_research(cluster):
    cluster_id=cluster["id"]
    runs=research.list(cluster["id"])
    if not runs:
        st.info("Сохранённых исследований этого скопления пока нет.")
        st.button("Начать исследование",type="primary",icon=":material/add:",on_click=open_new_research,args=(cluster_id,))
        return
    versions={r["id"]:r for r in runs}
    widget_key=f"research-version-{cluster_id}"
    preferred=st.session_state.pop("preferred_run",None)
    identity=next((r["id"] for r in runs if not r["archived_at"]),runs[0]["id"])
    if len(versions)>1:
        if preferred in versions:
            st.session_state[widget_key]=preferred
        numbers={run_id:len(versions)-index for index,run_id in enumerate(versions)}
        with st.expander(f"История исследований · {len(versions)}"):
            identity=st.selectbox("Какое исследование открыть",list(versions),index=list(versions).index(identity),key=widget_key,
                format_func=lambda v:("В архиве · " if versions[v]["archived_at"] else "")+
                    f'{format_display_time(versions[v]["created_at"],time_style)} · '
                    f'{RUN_STATES.get(versions[v]["state"],versions[v]["state"])} · №{numbers[v]}')
        selected=versions[identity]
        st.caption(f'Открыто исследование · {format_display_time(selected["created_at"],time_style)} · '
                   f'{RUN_STATES.get(selected["state"],selected["state"])}')
    if versions[identity]["archived_at"]:
        st.caption("В архиве · результаты и сохранённые данные доступны. При продолжении запуск вернётся в активные.")
        if st.button("Вернуть из архива",key="restore-profile-"+identity,icon=":material/unarchive:"):
            from gcrp.run_groups import archive_run
            archive_run(queue,identity,False)
            st.session_state["preferred_run"]=identity
            st.rerun()
    run=research.get(identity);folder=Path(run["folder"])
    def select_for_run():
        return choose_models("recalc-"+identity,load_json(folder/"catalogue_snapshot.json") or cluster,
                             run["config"]["region"],run["config"]["model"].get("models",["xd"]))
    shared=(folder/"shared_snapshot.json").exists()
    configured=run["config"]["model"].get("models",["xd"])
    if not (folder/"report.json").exists():
        st.caption("Выбраны модели · "+", ".join(NAMES.get(k,k) for k in configured))
    if shared:
        st.caption("Импортированный снимок исследования. Доступны подготовленные данные и сохранённые результаты.")
    elif run["config"].get("mode")=="basic" and not (folder/"report.json").is_file():
        st.caption("Основная выборка Gaia. Дополнительные измерения можно добавить после расчёта.")
    elif run["config"].get("mode")=="extended" and not (folder/"report.json").is_file():
        st.caption("Исследование с дополнительными данными Gaia.")
    progress=load_json(folder/"analysis_progress.json")
    membership_file=profile_membership(folder,progress)
    preview=membership_file=="primary_membership.parquet"
    jobs=queue.list(run_id=identity,limit=1)
    job=jobs[0] if jobs else None
    active=bool(job and job["state"] in ("queued","running"))
    finished_run=run["state"]=="analysed_unvalidated" and not active and membership_file=="membership.parquet"
    stale_failure = job and job["state"]=="interrupted" and run["state"] in ("downloading","normalizing","analysing")
    if stale_failure:
        run = dict(run, state="interrupted")
    if run["state"] in ("downloading","normalizing","analysing") or active:
        st.subheader("Ход исследования")
        refresh_active_profile(identity,run["state"],membership_file,active)
        if active and st.button("Приостановить",help="Работа остановится на ближайшей контрольной точке."):
            queue.cancel(job["display_id"])
            st.rerun()
    elif not finished_run:
        status=research_progress(store.root,run,job)
        st.subheader("Ход исследования")
        st.caption(status.label)
        show_progress(status,f"profile-progress-{identity}",counts=store.request_counts(identity))
    if not finished_run:
        profile_requests(identity,job)
    elif len(versions)==1:
        parts=[job["display_id"] if job else None,format_display_time(run["created_at"],time_style),
               " + ".join(NAMES.get(k,k) for k in configured)]
        st.caption(" · ".join(p for p in parts if p))
    awaiting_stop=job and job["state"]=="cancelled" and run["state"] in ("downloading","normalizing","analysing")
    if not active and (run["state"]=="interrupted" or awaiting_stop):
        analyse_only=preview or (folder/"parent_run.json").exists() or (job and job["operation"]=="analyse")
        uncertain, retry = (False, None) if analyse_only else show_unconfirmed_tap(
            store, job, network_panel=network_panel, external_worker=external_worker)
        if awaiting_stop:
            st.info("Остановка запрошена. Продолжение начнётся после ближайшей контрольной точки.")
        elif job:
            show_failure(store,job,run,network_panel=network_panel,uncertain=uncertain)
        elif not uncertain:
            st.warning("Исследование прервано. Промежуточные данные сохранены.")
        if retry:
            try:
                enqueue_ui_task(identity,job["operation"],retry_tap=retry)
            except ValueError as error:
                st.warning(str(error))
            else:
                st.rerun()
        label = "Проверить ответ Gaia и продолжить" if uncertain else "Продолжить исследование"
        if st.button(label,type="primary",disabled=external_worker):
            enqueue_ui_task(identity,"analyse" if analyse_only else "full");st.rerun()
    if run["state"]=="planned":
        if active:
            st.info("Исследование в очереди.")
        elif st.button("Поставить в очередь",type="primary",disabled=external_worker):
            enqueue_ui_task(identity);st.rerun()
    normalized=(folder/"normalized.parquet").exists()
    if run["state"]=="data_ready_partial" and not active:
        show_partial_download(load_json(folder/"datasets.json") or {})
        if job and job["state"]=="interrupted":
            show_failure(store,job,run,network_panel=network_panel)
        if st.button("Продолжить исследование",type="primary",disabled=external_worker,
                     help="Догрузит недостающие продукты и выполнит анализ."):
            enqueue_ui_task(identity);st.rerun()
        if normalized:
            partial_models=select_for_run()
        if normalized and st.button("Рассчитать по сохранённым данным",disabled=external_worker or not partial_models,
                                    help="Создаст отдельную версию анализа с текущими таблицами."):
            partial=research.clone_analysis(identity,{**run["config"]["model"],"models":partial_models})
            enqueue_ui_task(partial["id"],"analyse")
            open_research(cluster_id,partial["id"])
            st.rerun()
    if not normalized:
        datasets=load_json(folder/"datasets.json") or {}
        loaded=[{"Таблица":name,"Строк":item["rows"]} for family in ("positional","products")
                for name,item in datasets.get(family,{}).items() if item.get("status")=="complete"]
        if loaded:
            with st.expander("Уже полученные таблицы"):
                st.dataframe(loaded,hide_index=True,width="stretch")
        return
    report=load_json(folder/"report.json") if membership_file=="membership.parquet" else None
    review=saved_review(folder,preview=preview) if membership_file else {}
    failed_check=review.get("status")=="failed_scientific_check"
    routine_check=bool(review) and not failed_check and set(review.get("warnings",[])) <= {"tree_checks_only"}
    if not routine_check:show_review(review)
    legacy_models=None
    if report and run["algorithm"]!=ALGORITHM and not active:
        legacy_models=select_for_run()
        if st.button("Пересчитать новой моделью",disabled=external_worker or not legacy_models,
                     type="primary" if failed_check else "secondary",
                     help="Создаст отдельное исследование по тем же звёздам. Запросов в Gaia не будет."):
            settings_model={**run["config"]["model"],"models":legacy_models}
            if "iteration_limit" in review.get("errors",[]):
                settings_model["max_iter"]=max(MembershipConfig().max_iter,settings_model.get("max_iter",100)*2)
            new=research.clone_analysis(identity,settings_model)
            enqueue_ui_task(new["id"],"analyse")
            open_research(cluster_id,new["id"])
            st.rerun()
        st.caption("Прежний расчёт сохранится в истории. Повторная загрузка из Gaia не нужна.")
    version=run["updated_at"]
    overview,stars,plots,exports,quality,validation,provenance=st.tabs(
        ["Результаты","Звёзды","Диаграммы","Экспорт","Качество","Проверка","Источники данных"],
        key=f"profile-view-{identity}",on_change="rerun")
    if overview.open:
        with overview:
            total,members,probability,unscored=profile_totals(str(folder),version,membership_file)
            if not report:
                st.metric("Источники Gaia в области",format_count(total),border=True)
                if members is not None and not failed_check and unscored!=total:
                    a,b=st.columns(2)
                    a.metric("Высокая вероятность членства",format_count(members),border=True)
                    b.metric("Сумма вероятностей членства",f"{probability:.1f}",border=True)
            if report:
                overview_numbers(total,members,probability,unscored,run["config"]["model"].get("high",.9),failed_check)
                if routine_check:
                    note="Проверены число кандидатов и их концентрация у центра." if "tree_checks_only" in review.get("warnings",[]) else "Внутренняя проверка пройдена."
                    st.caption(note+" Вероятности требуют внешней калибровки. Подробнее во вкладке «Проверка».")
                overview_actions(identity)
                st.subheader("Параметры скопления",anchor=False)
                params=[{"Параметр":k,**v} for k,v in report["parameters"].items()]
                if params and not failed_check:
                    from gcrp.workspace_ui import parameter_table
                    parameter_table(params)
                else:
                    st.caption("Нет надёжных оценок параметров для этой выборки.")
                if report.get("ensemble"):
                    errors=any(m.get("errors") for m in report["ensemble"].get("models",{}).values())
                    with st.expander("Модели и время расчёта",icon=":material/functions:",expanded=errors):
                        show_ensemble(report["ensemble"])
                with st.expander("Кинематика и видимый градиент RV"):st.json({"kinematics":report["kinematics"],"apparent_rotation":report["apparent_rotation"]})
                with st.expander("Пока не оценено"):st.json(report["not_estimated"])
                with st.expander("Наблюдаемая структура"):
                    versions=[load_json(path) for path in (folder/"structure").glob("*/report.json")]
                    if versions:
                        latest=max(versions,key=lambda item:item["created_at"])
                        st.caption("Центр и радиус половины веса относятся к наблюдаемой выборке. Проверка чувствительности исключает по одному сектору неба.")
                        st.json(latest,expanded=False)
                    if not versions and not failed_check and st.button("Оценить центр, радиус и форму"):
                        from gcrp.structure import structure_run
                        structure_run(research,identity);st.rerun()
                if (folder/"literature_comparison.csv").exists():
                    with st.expander("Сопоставление с литературой",icon=":material/menu_book:"):
                        try:
                            table=pd.read_csv(folder/"literature_comparison.csv")
                        except pd.errors.EmptyDataError:
                            st.caption("Для сравнения пока нет опубликованных значений.")
                        else:
                            st.dataframe(table,hide_index=True,width="stretch")
                st.subheader("Продолжить работу",anchor=False)
                st.button("Дополнить исследование",on_click=open_new_research,args=(cluster_id,identity),
                          icon=":material/add:",help="Выберите дополнительные данные Gaia. Текущий результат сохранится.")
                with st.expander("Пересчитать с другими настройками"):
                    model=run["config"]["model"]
                    choices=select_for_run() if legacy_models is None else legacy_models
                    if legacy_models is not None:
                        st.caption("Используется набор моделей, выбранный над вкладками.")
                    field=st.number_input("Компоненты звёздного поля",disabled="xd" not in choices,min_value=1,max_value=8,
                                          value=model.get("field_components",3),key=f"new-model-{identity}")
                    iterations=st.number_input("Максимум шагов для каждого старта",min_value=1,disabled="xd" not in choices,
                        value=int(model.get("max_iter",MembershipConfig().max_iter)),key=f"new-iterations-{identity}")
                    if st.button("Запустить отдельный расчёт",disabled=external_worker or not choices or active,
                                 help="Использует те же данные и сохраняет отдельный результат."):
                        new=research.clone_analysis(identity,{**model,"models":choices,"field_components":int(field),"max_iter":int(iterations)})
                        enqueue_ui_task(new["id"],"analyse")
                        open_research(cluster_id,new["id"])
                        st.rerun()
            elif preview:
                st.info("Проверка группы завершена. Формируем отчёт." if failed_check else "Основные вероятности готовы. Формируем отчёт.")
                st.caption("Вероятности требуют внешней калибровки.")
            else:
                st.info("Анализ ещё не выполнен.")
                if run["state"]=="data_ready" and not active:
                    choices=select_for_run()
                    separate=shared or choices!=list(configured)
                    label="Рассчитать отдельную версию" if separate else "Запустить анализ"
                    if st.button(label,type="primary",disabled=external_worker or not choices):
                        target=research.clone_analysis(identity,{**run["config"]["model"],"models":choices})["id"] if separate else identity
                        enqueue_ui_task(target,"analyse")
                        if separate:open_research(cluster_id,target)
                        st.rerun()
    if plots.open:
        with plots:
            diagrams(run,folder,version,membership_file,failed_check)
    if quality.open:
        with quality:
            if report:
                from gcrp.quality_ui import show_quality
                show_quality(folder,version,failed_check)
            else:
                st.info("Сводка качества появится после завершения расчёта.")
    if stars.open:
        with stars:
            show_star_list(identity,folder,version,membership_file)
    if provenance.open:
        with provenance:
            if finished_run:
                with st.expander("Исследование завершено · ход работы",icon=":material/task_alt:",
                                 key="profile-done-"+identity,on_change="rerun") as finished:
                    if finished.open:
                        status=research_progress(store.root,run,job)
                        st.caption(status.label)
                        show_progress(status,f"profile-progress-{identity}",counts=store.request_counts(identity))
                profile_requests(identity,job)
            if shared:
                with st.expander("Каталог на момент исследования"):
                    st.json(load_json(folder/"catalogue_snapshot.json"),expanded=False)
            with st.expander("Конфигурация исследования"):
                st.caption(f'Алгоритм {run["algorithm"]} · ID {run["id"]}')
                st.json(run["config"],expanded=False)
            with st.expander("Подготовка таблиц"):
                st.json(load_json(folder/"normalization.json"),expanded=False)
            with st.expander("Запросы и полученные данные"):
                st.json(load_json(folder/"datasets.json"),expanded=False)
            if report:
                with st.expander("Ограничения модели"):
                    st.json(report["limitations"])
    if validation.open:
        with validation:
            if routine_check:show_review(review)
            explain_review(review)
            if report and (not failed_check or review.get("legacy")):
                show_catalogue_check(research,identity)
            for path in (folder/"sensitivity").glob("*/manifest.json"):
                st.subheader("Устойчивость к выбору модели")
                check=load_json(path);st.dataframe(pd.DataFrame(check["runs"]),hide_index=True,width="stretch")
                st.caption("Диапазон P между этими моделями не является доверительным интервалом.")
            metrics=list((folder/"validation").glob("*/metrics.json"))
            if not metrics:st.info("Для этой версии внешнее сопоставление ещё не выполнено.")
            for path in metrics:
                check=load_json(path)
                st.write("Gaia EDR3 · Васильев и Баумгардт" if "vb2021-v2" in check.get("reference_path","") else check["independence"])
                show_metrics(check)
                bins=pd.DataFrame(check["reliability_bins"])
                if not bins.empty:
                    st.subheader("Проверка вероятностей")
                    st.caption(RELIABILITY_GUIDE)
                    st.plotly_chart(reliability_figure(bins),width="stretch",alt=RELIABILITY_GUIDE,
                                    key="reliability-"+identity+"-"+path.parent.name)
            recoveries=list((folder/"references"/"hugs-v1").rglob("recovery_by_radius_magnitude.csv"))
            for recovery in recoveries:
                st.subheader("Какие звёзды Hubble видит Gaia")
                st.caption(RECOVERY_GUIDE)
                values=pd.read_csv(recovery)
                st.plotly_chart(recovery_figure(values),width="stretch",alt=RECOVERY_GUIDE,
                                key="recovery-"+identity+"-"+recovery.parent.name)
                st.caption(f"Доли относятся только к каталогу Hubble. Версия сопоставления · {recovery.parent.name}")
                st.dataframe(values,hide_index=True,width="stretch")
    if exports.open:
        with exports:
            if preview:
                st.info("Полный экспорт появится после сравнительного этапа. Вероятности уже видны во вкладке «Звёзды».")
            else:
                categories=member_categories(str(folder),version,membership_file)
                provenance_data=load_json(folder/"datasets.json") or {}
                show_data_exports(identity,categories,report,active,provenance_data.get("shared_without_raw",False))


def show_data_exports(identity,categories,report,active,shared):
    options=["Таблицы звёзд","Файл для коллеги"]
    if report:
        options.append("Научный отчёт")
    icons={"Таблицы звёзд":"table_view","Файл для коллеги":"share","Научный отчёт":"description"}
    choice=st.segmented_control("Что скачать",options,default=options[0],required=True,
        key="export-kind-"+identity,format_func=lambda x:f":material/{icons[x]}: {x}")
    if choice=="Научный отчёт":
        show_report_export(identity)
        return
    if choice=="Файл для коллеги":
        from gcrp.sharing_ui import show_research_share
        show_research_share(research,identity,active,network_panel=network_panel)
        return
    st.caption("Для анализа в других программах. В ZIP войдут таблицы, описание столбцов и сведения об исследовании.")
    cat=st.selectbox("Какие звёзды скачать",[None,*categories],key=f"export-category-{identity}",
                     format_func=lambda value: MEMBER_LABELS.get(value,value) if value else "Все источники")
    format=st.selectbox("Формат таблиц",["parquet","csv","fits"],format_func=str.upper,
                        help="CSV подходит для электронных таблиц. FITS и Parquet сохраняют типы данных.")
    with st.expander("Состав архива"):
        raw=st.checkbox("Добавить исходные таблицы Gaia",value=not shared,disabled=shared)
        st.caption("Измерения Gaia, расчётные значения и метаданные сохраняются отдельными файлами. "
                   "Дополнительные наблюдения и изображения сохраняются полными пакетами.")
    signature=(format,cat,raw,research.get(identity)["updated_at"])
    last=f"export_path_{identity}"
    if st.button("Подготовить ZIP",type="primary",icon=":material/folder_zip:"):
        from gcrp.export import export_run
        with st.spinner("Экспорт пакетами…"):
            path=export_run(research,identity,format,cat,raw)
        st.session_state[last]=(signature,str(path))
    previous=st.session_state.get(last)
    if previous and previous[0]==signature:
        path=Path(previous[1])
        if path.is_file():
            if path.stat().st_size<100*1024**2:
                st.download_button("Скачать ZIP",path.read_bytes(),path.name,"application/zip",on_click="ignore")
            else:
                st.info("Архив сохранён на основном компьютере." if network_panel else "Архив сохранён на этом компьютере.")
            if not network_panel:
                with st.expander("Путь к архиву"):
                    st.code(str(path))


def show_report_export(run_id):
    from gcrp.reports import build_report

    extension=st.radio("Формат отчёта",["PDF","DOCX","HTML"],horizontal=True).lower()
    if extension=="pdf":
        st.caption("Для чтения, печати и отправки без редактирования.")
    elif extension=="docx":
        st.caption("Редактируемый отчёт для Word или другого текстового редактора.")
    elif extension=="html":
        st.caption("Интерактивный отчёт с диаграммами и сводкой качества. Открывается в браузере без сети.")
    target=store.root/"reports"/f"GCRP-{run_id}.{extension}"
    if st.button("Сформировать отчёт",type="primary"):
        with st.spinner("Формируем отчёт…"):
            build_report(research,run_id,target)
    if target.is_file():
        mime={"html":"text/html","pdf":"application/pdf","docx":"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
        st.download_button(f"Скачать {extension.upper()}",target.read_bytes(),target.name,mime[extension],on_click="ignore")


def gaia_access_page():
    st.title("Доступ к Gaia")
    label="Подключение с ключом" if settings.token else "Анонимное подключение"
    st.caption(f"Gaia@AIP · {label}")
    st.write("Здесь можно проверить связь с архивом. Ключ меняется в боковом разделе «Профиль».")
    show_access_check_button(settings,"access")
    show_latest_access(settings,time_style)
    show_download_mode(settings,refresh_credentials)
    journal=st.expander("Журнал запросов Gaia",key="archive-requests",on_change="rerun")
    if journal.open:
        with journal:
            request_journal()
    technical=st.expander("Схема архива и технические данные",key="archive-schema",on_change="rerun")
    if technical.open:
        with technical:
            report=load_json(store.root/"audit"/"latest.json")
            if report and report.get("tables"):
                st.caption("Сохранённое описание таблиц Gaia DR4")
                tables=report["tables"]
                selected=st.selectbox("Таблица Gaia",[table["name"] for table in tables])
                info=next(table for table in tables if table["name"]==selected)
                st.dataframe(pd.DataFrame(info["columns"]),hide_index=True,width="stretch")
                with st.expander("Сведения об аудите и Data Delivery"):
                    st.json({k:v for k,v in report.items() if k not in ("tables","authentication")},expanded=False)
                    if probe:=load_json(store.root/"audit"/"delivery_probe.json"):
                        st.json(probe,expanded=False)
            else:
                st.info("Сохранённого описания схемы пока нет.")


if "gcrp_section" not in st.session_state and queue.list(states=("running","queued"),limit=1):
    _open_section("Исследования")
with st.sidebar:
    sections=["Каталог","Исследования","Сравнение","Проекты","Поиск звезды"]
    if not network_panel:
        sections.extend(["Доступ к Gaia","Хранилище"])
    section=navigation([*sections,"Инструкция"],clear_research_navigation)
    if network_panel:
        st.caption("Локальная сеть · общие исследования")
        st.caption("Запросы и расчёты выполняются на основном компьютере. Закрытие этой вкладки не остановит работу.")
        time_style=load_time_style(store.root)
    else:
        st.caption(f"Gaia@AIP · {settings.masked_mode}")
        time_style=show_display_settings(store.root)
        show_profile(settings,refresh_credentials,time_style)
desktop=False if network_panel else show_desktop_controls(queue,worker)
if number:=st.session_state.pop("task_notice",None):
    st.toast(f"Исследование {number} поставлено в очередь.")
if external_worker:
    show_worker_status()
if section=="Исследования":
    if "cluster" in st.query_params:cluster_page(st.query_params["cluster"],from_researches=True)
    else:research_page()
elif section=="Сравнение":show_cluster_comparison(research,time_style,display_star)
elif section=="Проекты":
    if "cluster" in st.query_params:cluster_page(st.query_params["cluster"],from_project=True)
    else:show_projects(Projects(store),research,open_research,time_style)
elif section=="Инструкция":show_guide(show_researches)
elif section=="Хранилище" and not network_panel:show_storage(store,queue)
elif section=="Поиск звезды":source_page()
elif section=="Доступ к Gaia" and not network_panel:
    gaia_access_page()
elif "cluster" in st.query_params:cluster_page(st.query_params["cluster"])
else:show_catalogue(research.catalogue)
