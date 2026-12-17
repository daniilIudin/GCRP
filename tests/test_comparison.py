from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from gcrp.comparison import compare_memberships
from gcrp.geometry import Region
from gcrp.jobs import Worker
from gcrp.projects import Projects
from gcrp.storage import atomic_json

from test_sharing_projects import research_run


FIRST_ID = 5853498713190525696


def save_membership(path, ids, probabilities, categories):
    pq.write_table(pa.table({"source_id": ids, "p_member": probabilities, "category": categories}), path)


def test_comparison_preserves_ids_and_missing_probabilities(tmp_path):
    first, second = tmp_path/"first.parquet", tmp_path/"second.parquet"
    save_membership(first, [str(FIRST_ID+i) for i in (0, 1, 2)], [0.82, None, 0.55],
                    ["probable_member", "insufficient_data", "probable_member"])
    save_membership(second, [FIRST_ID+1, FIRST_ID+3, FIRST_ID], [0.20, 0.1, 0.98],
                    ["uncertain", "probable_field", "high_probability_member"])
    result = compare_memberships(first, second)
    assert (result.common, result.first_only, result.second_only, result.scored_in_both) == (2, 1, 1, 1)
    assert result.stars.loc[FIRST_ID, "delta_pp"] == pytest.approx(16)
    assert pd.isna(result.stars.loc[FIRST_ID+1, "delta_pp"])
    assert result.stars.loc[FIRST_ID+2, "presence"] == "left_only"
    assert result.stars.loc[FIRST_ID+3, "presence"] == "right_only"
    assert result.transitions.to_dict() == {
        ("probable_member", "high_probability_member"): 1, ("insufficient_data", "uncertain"): 1,
    }
    assert compare_memberships(second, first).stars.loc[FIRST_ID, "delta_pp"] == pytest.approx(-16)
    save_membership(first, [FIRST_ID, FIRST_ID], [0.3, 0.6], ["uncertain", "probable_member"])
    with pytest.raises(ValueError, match="повторяющиеся"):
        compare_memberships(first, second)


def test_projects_compare_from_normal_entry_point(tmp_path, monkeypatch):
    research, a = research_run(tmp_path)
    b = research.create(a["cluster_id"], Region(10, 0, 1), products=[])
    projects = Projects(research.store)
    project = projects.save("Сравнение M3")
    for run, p, category in ((a, 0.65, "probable_member"), (b, 0.94, "high_probability_member")):
        folder = Path(run["folder"])
        save_membership(folder/"membership.parquet", [FIRST_ID], [p], [category])
        atomic_json(folder/"report.json", {})
        research.state(run["id"], "analysed_unvalidated")
        projects.add(project, run["id"])
    monkeypatch.setenv("GCRP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GCRP_NO_KEYRING", "1")
    monkeypatch.setattr(Worker, "start", lambda worker: worker)
    st.cache_resource.clear()
    try:
        script = Path(__file__).parents[1]/"src/gcrp/ui.py"
        app = AppTest.from_file(str(script), default_timeout=15).run()
        app.sidebar.radio[0].set_value("Проекты").run()
        app.session_state[f"compare-{project}"] = True
        app.run()
        next(w for w in app.selectbox if w.label == "Первое исследование").select(a["id"]).run()
        next(w for w in app.selectbox if w.label == "Второе исследование").select(b["id"]).run()
        next(w for w in app.button if w.label == "Сравнить").click().run()
        assert not app.exception
        assert next(w for w in app.metric if w.label == "Сменили категорию").value == "1"
        result = next(w.value for w in app.dataframe if "source_id" in w.value)
        assert result.iloc[0].source_id == str(FIRST_ID)
        assert result.iloc[0].delta_pp == pytest.approx(29)
        next(w for w in app.selectbox if w.label == "Какие источники показать").select("Только в первом").run()
        assert any(w.value == "В этой выборке нет источников." for w in app.info)
    finally:
        st.cache_resource.clear()
