import streamlit as st
from .study_quality import diagnostics, summary, quality_figures, NOTES


@st.cache_data(max_entries=16)
def _quality(folder, version, failed):
    return diagnostics(folder, failed)


def show_quality(folder,version,failed):
    st.subheader("Качество исследования")
    d=_quality(str(folder),version,failed)
    for text in summary(d,folder):
        st.write(text)
    st.caption("Охват рассчитан среди зарегистрированных источников. Долю пропущенных Gaia звёзд так определить нельзя.")
    if d["total"]:
        st.dataframe([{"Данные":k,"Есть":v,"Нет":d["total"]-v,"Охват":100*v/d["total"]}
            for k,v in d["coverage"].items()],hide_index=True,width="stretch",
            column_config={"Охват":st.column_config.ProgressColumn(min_value=0,max_value=100,format="%.1f%%")})
    charts=quality_figures(d)
    if charts:
        title=st.selectbox("Что проверить",list(charts))
        st.caption(NOTES[title])
        st.plotly_chart(charts[title],width="stretch",alt=NOTES[title])
    if d["scored"]:
        st.caption("При порогах 80%, 90% и 95% в выборке останется соответственно "
                   +" · ".join(f"{d['counts'][i]:,}".replace(","," ") for i in (80,90,95))+" звёзд.")
