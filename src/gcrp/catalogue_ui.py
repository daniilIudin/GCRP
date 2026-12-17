from __future__ import annotations

import streamlit as st


PAGE_SIZE = 12
GAIA_LABELS = {
    "not_assessed": "Данные Gaia ещё не проверены",
    "sources_available": "Есть источники Gaia",
    "no_sources_in_footprint": "Источники в области не найдены",
}
CATALOGUE_LABELS = {"confirmed": "Подтверждённое скопление", "candidate": "Кандидат в скопления"}
GAIA_FILTERS = {"Все": None, "Есть источники": "sources_available",
                "Ещё не проверено": "not_assessed", "Источники не найдены": "no_sources_in_footprint"}
EXAMPLES = ("Омега Центавра", "47 Тукана", "M3", "M13", "M15")
DEFAULT_FILTERS = ("Все", "Все", False)


def _open_cluster(cluster_id):
    st.query_params["cluster"] = cluster_id


def _turn_page(page_key, direction):
    st.session_state[page_key] += direction


def _change_query(key, value):
    st.session_state[key] = value


def _clear_filters():
    st.session_state.update(catalogue_galaxy="Все", catalogue_coverage="Все", catalogue_saved=False)


def _links(key, options):
    with st.container(horizontal=True, gap="small"):
        for index, option in enumerate(options):
            st.button(option, key=f"{key}-example-{index}", on_click=_change_query, args=(key,option))


def cluster_input(key, label, placeholder):
    # Keep a separate copy across transitions that unmount the widget.
    saved = key + "_saved_term"
    st.session_state.setdefault(key,st.session_state.get(saved,""))
    term = st.text_input(label, key=key, type="search", live="250ms", max_chars=160,
                         placeholder=placeholder, autocomplete="off").strip()
    st.session_state[saved] = term
    return term


def _host(value):
    return "Млечный Путь" if value=="Milky Way" else " ".join(value.split()) if value else ""


def _cards(records, select, prefix, *, show_coverage=True):
    for start in range(0,len(records),2):
        columns = st.columns(2)
        for column, record in zip(columns,records[start:start+2]):
            with column.container(border=True,gap="xsmall",key=f"cat-card-{prefix}-{record['id']}"):
                st.button(" ".join(record["primary_name"].split()),key=f'{prefix}-{record["id"]}',
                          type="tertiary",width="stretch",icon=":material/arrow_forward:",
                          icon_position="right",on_click=select,args=(record["id"],))
                if record["search_aliases"]:
                    st.text(" · ".join(record["search_aliases"]))
                notes=[_host(record["host_galaxy"])]
                if record["status"]=="candidate" or not notes[0]:
                    notes.append(CATALOGUE_LABELS.get(record["status"]))
                if show_coverage and record["gaia_status"]!="not_assessed":
                    notes.append(GAIA_LABELS.get(record["gaia_status"]))
                if record["research_count"]:
                    notes.append(f'Исследований · {record["research_count"]}')
                if record["ra_deg"] is not None and record["dec_deg"] is not None:
                    notes.append(f'RA {record["ra_deg"]:.3f}°  Dec {record["dec_deg"]:+.3f}°')
                st.caption(" · ".join(note for note in notes if note) or "Координаты неизвестны")


def _results(catalogue, term, select, *, setup=False, filters=DEFAULT_FILTERS):
    key = "new_cluster" if setup else "catalogue"
    page_key = key+"_page"
    host,status,only_saved = filters
    current = (term,*filters)
    if st.session_state.get(key+"_filters")!=current:
        st.session_state[page_key]=0
    st.session_state[key+"_filters"]=current
    page=st.session_state.setdefault(page_key,0)
    args=dict(host=None if host=="Все" else host,gaia_status=GAIA_FILTERS[status],
              with_research=only_saved,limit=PAGE_SIZE)
    found=catalogue.find(term,offset=page*PAGE_SIZE,**args)
    if page and not found.rows:
        page=st.session_state[page_key]=0
        found=catalogue.find(term,**args)
    if not found.rows:
        if found.suggestions:
            st.caption("Возможно, вы имели в виду")
            _links(key+"_search",found.suggestions)
        elif filters!=DEFAULT_FILTERS:
            st.info("По этим условиям ничего не найдено. Сбросьте фильтры или уточните название.")
        else:
            st.info("Скопление не найдено. Проверьте номер или попробуйте другое название.")
        return
    if term and found.total>1 and (found.rows[0].get("search_exact") or term.isdigit()):
        st.caption("У этого обозначения несколько совпадений. Сверьте другие названия и координаты.")
    if term and found.total==1 and found.rows[0].get("search_exact"):
        st.caption("Точное совпадение · "+("Выберите скопление для настройки исследования" if setup else "Нажмите на название, чтобы открыть карточку"))
    else:
        count=f"{found.total:,}".replace(","," ")
        span=f" · Показаны {page*PAGE_SIZE+1}–{page*PAGE_SIZE+len(found.rows)}" if found.total>PAGE_SIZE else ""
        st.caption(f"Найдено скоплений · {count}{span}")
    _cards(found.rows,select,"choose-cluster" if setup else "open",show_coverage=not setup)
    if found.total>PAGE_SIZE:
        previous,label,following=st.columns([1,2,1],vertical_alignment="center")
        previous.button("Назад",disabled=page==0,on_click=_turn_page,args=(page_key,-1),width="stretch")
        label.caption(f"Страница {page+1} из {(found.total+PAGE_SIZE-1)//PAGE_SIZE}")
        following.button("Далее",disabled=(page+1)*PAGE_SIZE>=found.total,
                         on_click=_turn_page,args=(page_key,1),width="stretch")


def choose_cluster(catalogue, select):
    term=cluster_input("new_cluster_search","Найти скопление","Название, обозначение или номер, например 5139")
    if term:
        _results(catalogue,term,select,setup=True)
        return
    _links("new_cluster_search",EXAMPLES)
    with catalogue.store.connection() as db:
        recent=db.execute("""SELECT c.id,c.primary_name FROM clusters c JOIN research_runs r ON r.cluster_id=c.id
            WHERE c.status!='merged' GROUP BY c.id ORDER BY MAX(r.created_at) DESC,c.id LIMIT 6""").fetchall()
    if recent:
        st.caption("Недавно исследованные скопления")
        with st.container(horizontal=True,gap="small"):
            for row in recent:
                st.button(" ".join(row["primary_name"].split()),key="recent-"+row["id"],
                          on_click=select,args=(row["id"],),icon=":material/history:")


def show_catalogue(catalogue):
    st.title("Шаровые скопления",anchor=False)
    st.caption("Выберите скопление, чтобы посмотреть сведения о нём или начать исследование.")
    term=cluster_input("catalogue_search","Поиск по названию или обозначению","М13, NGC 5139, 47 Тукана или 6205")
    saved=st.session_state.get("catalogue_filters",("",*DEFAULT_FILTERS))
    with catalogue.store.connection() as db:
        hosts=[row[0] for row in db.execute(
            "SELECT DISTINCT host_galaxy FROM clusters WHERE host_galaxy IS NOT NULL "
            "AND status!='merged' ORDER BY host_galaxy!='Milky Way',host_galaxy")]
    host_options=["Все",*hosts]
    st.session_state.setdefault("catalogue_saved",saved[3])
    st.session_state.setdefault("catalogue_galaxy",saved[1] if saved[1] in host_options else "Все")
    st.session_state.setdefault("catalogue_coverage",saved[2])
    if not term and saved[1:]==DEFAULT_FILTERS:
        with st.container(horizontal=True,gap="xsmall",vertical_alignment="center",key="examples"):
            st.caption("Примеры")
            for i,example in enumerate(EXAMPLES):
                st.button(example,key=f"catalogue_search-example-{i}",on_click=_change_query,args=("catalogue_search",example))
        with catalogue.store.connection() as db:
            recent=db.execute("""SELECT c.id,c.primary_name FROM clusters c JOIN research_runs r ON r.cluster_id=c.id
                    WHERE c.status!='merged' AND NOT EXISTS (SELECT 1 FROM research_archive a WHERE a.run_id=r.id)
                    GROUP BY c.id ORDER BY MAX(r.updated_at) DESC,c.id LIMIT 5""").fetchall()
        if recent:
            with st.container(horizontal=True,gap="xsmall",vertical_alignment="center",key="recent-clusters"):
                st.caption("Недавние")
                for row in recent:
                    st.button(" ".join(row["primary_name"].split()),key="catalogue-recent-"+row["id"],
                              icon=":material/history:",type="tertiary",on_click=_open_cluster,args=(row["id"],))
    with st.expander("Фильтры каталога",expanded=saved[1:]!=DEFAULT_FILTERS):
        only_saved=st.checkbox("Только с исследованиями",key="catalogue_saved")
        galaxy,coverage=st.columns(2)
        host=galaxy.selectbox("Галактика",host_options,key="catalogue_galaxy",format_func=_host)
        status=coverage.selectbox("Данные Gaia",list(GAIA_FILTERS),key="catalogue_coverage")
    filters=(host,status,only_saved)
    if filters!=DEFAULT_FILTERS:
        st.button("Сбросить фильтры",on_click=_clear_filters,icon=":material/filter_alt_off:",type="tertiary")
    _results(catalogue,term,_open_cluster,filters=filters)
    with st.expander("Источники каталога"):
        st.caption("Названия и координаты взяты из SIMBAD и каталога Harris. Русские названия помогают при поиске. Статус Gaia отражает данные, проверенные в приложении.")
