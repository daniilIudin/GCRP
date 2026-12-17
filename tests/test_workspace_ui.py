"""Regression tests for the workspace controls, independent of live Gaia queries."""
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest


@pytest.fixture
def isolated_resources():
    # session_settings is a singleton. Tests with distinct data directories
    # must not reuse a prior profile or queue, even inside a single process.
    st.cache_resource.clear()
    yield
    st.cache_resource.clear()


def test_clear_active_group_does_not_change_other_runs_or_filters():
    app = AppTest.from_string("""
import streamlit as st
from gcrp.lab_ui import active, region_widget, selection_toolbar
if 'ready' not in st.session_state:
    st.session_state.update({
        "ready": True, "region-r1": {"name": "sample", "ids": [1, 2]},
        "empty-area-r1": True, "editor-r1-fields-4-group": True,
        "editor-r1-fields-4-min": 0.75, "region-r2": {"ids": [3]},
        "editor-r2-fields-4-group": True, "star_r1": "42",
    })
if active("r1"):
    selection_toolbar("r1", active("r1"))
st.caption(region_widget("r1", "plot"))
""").run()
    assert not app.exception
    previous = app.caption[0].value
    assert app.button[0].label == "Снять выделение"
    app.button[0].click().run()
    assert not app.exception and not app.button
    assert previous != app.caption[0].value
    for key in ("region-r1", "empty-area-r1", "editor-r1-fields-4-group"):
        assert key not in app.session_state
    assert app.session_state["region-r2"]["ids"] == [3]
    assert app.session_state["editor-r2-fields-4-group"]
    assert app.session_state["editor-r1-fields-4-min"] == 0.75
    assert app.session_state["star_r1"] == "42"


def test_overview_shortcuts_only_target_the_selected_run():
    app = AppTest.from_string("""
import streamlit as st
from gcrp.workspace_ui import overview_actions
st.session_state["plots-mode-r2"]="Лаборатория"
overview_actions("r1")
""").run()
    for title, section in (("Список звёзд", "Звёзды"), ("Карта неба", "Диаграммы"),
                           ("Своя диаграмма", "Диаграммы"), ("Скачать", "Экспорт")):
        next(button for button in app.button if button.label == title).click().run()
        assert not app.exception
        assert app.session_state["profile-view-r1"] == section
        if section == "Диаграммы":
            assert app.session_state["plots-mode-r1"] == title
        assert app.session_state["plots-mode-r2"] == "Лаборатория"


def test_no_membership_totals_when_review_failed_or_no_scores(monkeypatch):
    from gcrp import workspace_ui
    cells = []
    monkeypatch.setattr(workspace_ui, "metric_strip", cells.extend)
    workspace_ui.overview_numbers(30, 20, 23.0, 0, .9, True)
    workspace_ui.overview_numbers(30, 0, 0., 30, .9, False)
    assert [value for _, value, _ in cells] == ["30", "30"]
    cells.clear()
    workspace_ui.overview_numbers(30, 8, 12.7, 1, .875, False)
    assert [value for _, value, _ in cells] == ["30", "8", "12,7"]
    assert "87,5%" in cells[1][2]


def test_research_tools_are_mutually_exclusive_and_close_on_second_click(tmp_path, monkeypatch, isolated_resources):
    from pathlib import Path
    from gcrp.jobs import Worker

    monkeypatch.setenv("GCRP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GCRP_NO_KEYRING", "1")
    monkeypatch.setattr(Worker, "start", lambda worker: worker)
    page = Path(__file__).parents[1] / "src/gcrp/ui.py"
    app = AppTest.from_file(str(page), default_timeout=15).run()
    app.sidebar.radio[0].set_value("Исследования").run()
    series, share = "Серия исследований", "Импортировать исследование"
    for label, expected in ((series, series), (share, share), (share, None)):
        next(b for b in app.button if b.label == label).click().run()
        assert not app.exception
        titles = {h.value for h in app.subheader}
        assert titles.intersection((series, share)) == ({expected} if expected else set())


def test_star_sort_uses_full_dataset_and_keeps_source_ids(tmp_path, monkeypatch, isolated_resources):
    from pathlib import Path
    import pandas as pd
    from gcrp.geometry import Region
    from gcrp.jobs import Worker
    from gcrp.research import Research
    from gcrp.storage import Store, atomic_json

    monkeypatch.setenv("GCRP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GCRP_NO_KEYRING", "1")
    monkeypatch.setattr(Worker, "start", lambda worker: worker)
    research = Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('cl','Sort','candidate',10,0)")
    run = research.create("cl", Region(10, 0, 1), products=[])
    folder = Path(run["folder"])
    ids = list(range(9007199254740993, 9007199254741096))
    pd.DataFrame({
        "source_id": ids, "ra": 10., "dec": 0., "pmra": 0., "pmdec": 0., "radial_velocity": 2.,
        "phot_g_mean_mag": [None] + [16.] * 100 + [5., 8.]
    }).to_parquet(folder / "normalized.parquet")
    pd.DataFrame({
        "source_id": ids, "p_member": [None] + [.4] * 101 + [.7],
        "category": ["insufficient_data"] + ["uncertain"] * 102
    }).to_parquet(folder / "membership.parquet")
    research.state(run["id"], "analysed_unvalidated")
    atomic_json(folder / "datasets.json", {"positional": {}, "products": {}, "delivery": {}})
    atomic_json(folder / "report.json", dict(sources=len(ids), parameters={}, kinematics={},
                                            apparent_rotation={}, not_estimated=[]))
    script = Path(__file__).parents[1] / "src/gcrp/ui.py"
    app = AppTest.from_file(str(script), default_timeout=15)
    app.query_params["cluster"] = "cl"
    app.run()
    assert not app.exception
    next(b for b in app.button if b.label == "Список звёзд").click().run()
    assert not app.exception
    for order, expected in (("Сначала яркие", ids[-2]), ("Сначала вероятные члены", ids[-1]),
                            ("Как в каталоге", ids[0])):
        app.selectbox(key="star-order-" + run["id"]).select(order).run()
        assert not app.exception
        assert app.dataframe[0].value["source_id"].iloc[0] == str(expected)
