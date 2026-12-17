from pathlib import Path

import streamlit as st

from .sharing import export_snapshot, import_snapshot


def show_research_import(research, open_research):
    with st.container(border=True):
        st.subheader("Импортировать исследование",anchor=False)
        st.caption("Откройте файл GCRP, который вам передал коллега.")
        upload=st.file_uploader("Файл исследования",type="zip",key="research-import")
        with st.expander("Путь к большому архиву на диске"):
            local=st.text_input("Путь к ZIP-файлу").strip()
        if st.button("Импортировать",disabled=upload is None and not local):
            try:
                with st.spinner("Проверяем и сохраняем исследование…"):
                    if upload is not None:
                        identity=import_snapshot(research,upload)
                    else:
                        with Path(local).expanduser().open("rb") as file:
                            identity=import_snapshot(research,file)
                run=research.get(identity)
            except (OSError,ValueError) as error:
                st.error(str(error))
            else:
                open_research(run["cluster_id"],identity)
                st.rerun()


def show_research_share(research, identity, active, *, network_panel=False):
    st.caption("В файл GCRP входят подготовленные данные, сведения об источниках и доступные результаты. "
               "Коллега открывает его через «Исследования» → «Импортировать исследование».")
    if active:
        st.info("Файл можно подготовить после завершения текущего запуска.")
    key=f"research-share-{identity}"
    if st.button("Подготовить файл для коллеги",type="primary",disabled=active):
        try:
            with st.spinner("Готовим файл исследования…"):
                st.session_state[key]=str(export_snapshot(research,identity))
        except (OSError,ValueError) as error:
            st.error(str(error))
    if st.session_state.get(key):
        path=Path(st.session_state[key])
        if path.is_file():
            if path.stat().st_size<100*1024**2:
                st.download_button("Скачать файл исследования",data=path.read_bytes,file_name=path.name,
                                   mime="application/zip",on_click="ignore")
            else:
                st.info("Файл сохранён на основном компьютере.")
                if not network_panel:
                    st.code(str(path))
