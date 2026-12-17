import streamlit as st

from .comparison_ui import show_comparison
from .display_preferences import format_display_time
from .research_progress import RUN_STATES


def show_projects(projects,research,open_research,time_style):
    st.title("Проекты")
    empty=not projects.list()
    if empty:
        st.caption("Объедините исследования по теме или сравните два запуска для одного скопления.")
    with st.expander("Создать проект",expanded=empty,icon=":material/create_new_folder:"):
        with st.form("create-project",clear_on_submit=True):
            name=st.text_input("Название проекта",placeholder="Например, Скопления Геркулеса")
            if st.form_submit_button("Создать",type="primary"):
                try:
                    st.session_state["active-project"]=projects.save(name)
                except ValueError as error:
                    st.error(str(error))
    choices={item["id"]:item for item in projects.list()}
    if not choices:
        return
    project=st.selectbox("Проект",list(choices),key="active-project",
                         format_func=lambda key:choices[key]["name"])
    with st.expander("Переименовать проект",icon=":material/edit:"):
        with st.form(f"rename-project-{project}"):
            name=st.text_input("Новое название",choices[project]["name"])
            if st.form_submit_button("Сохранить название"):
                try:
                    projects.save(name,project)
                    st.rerun()
                except ValueError as error:
                    st.error(str(error))

    runs={item["id"]:item for item in research.list()}
    saved=projects.runs(project)

    def label(identity):
        run=runs[identity]
        name=" ".join(run["primary_name"].split())
        return f'{name} · {format_display_time(run["created_at"],time_style)} · {RUN_STATES.get(run["state"],run["state"])}'

    available=[identity for identity in runs if identity not in saved]
    if available:
        with st.form(f"add-project-run-{project}"):
            selected=st.selectbox("Добавить исследование",available,index=None,format_func=label)
            if st.form_submit_button("Добавить в проект") and selected:
                projects.add(project,selected)
                st.rerun()
    if not saved:
        st.info("Выберите исследование и нажмите «Добавить в проект»." if available else
                "Пока нет исследований. Откройте «Исследования» и запустите первое или импортируйте файл коллеги.")
    else:
        st.subheader(f"Исследования в проекте · {len(saved)}",anchor=False)
        show_comparison(project, [run for identity, run in runs.items() if identity in saved], label)
    for identity,run in runs.items():
        if identity not in saved:
            continue
        with st.container(border=True):
            view,remove=st.columns([3,1],vertical_alignment="center")
            view.button(label(identity),key=f"open-project-run-{identity}",width="stretch",
                        on_click=open_research,args=(run["cluster_id"],identity))
            if remove.button("Убрать из проекта",help="Само исследование останется в общем списке.",key=f"remove-project-run-{identity}",type="tertiary"):
                projects.remove(project,identity)
                st.rerun()
