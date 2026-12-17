from pathlib import Path

import streamlit as st
from streamlit.testing.v1 import AppTest

from gcrp.geometry import Region
from gcrp.jobs import Worker
from gcrp.research import Research
from gcrp.storage import Store


def test_catalogue_opens_results_and_restores_search_and_saved_filter(tmp_path, monkeypatch):
    monkeypatch.setenv("GCRP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GCRP_NO_KEYRING", "1")
    monkeypatch.setattr(Worker, "start", lambda worker: worker)
    st.cache_resource.clear()
    try:
        research = Research(Store(tmp_path))
        with research.store.connection() as db:
            db.execute("INSERT INTO catalogue_sources VALUES (?,?,?,?,?)",
                       ("fixture","Fixture","https://example.invalid","1","2026-01-01"))
            for key, name in (("c3", "NGC 5272"), ("c33", "M33 candidate")):
                db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) "
                           "VALUES (?,?,'candidate',10,0)", (key, name))
            db.executemany("INSERT INTO cluster_aliases VALUES (?,?,?,?)",
                           [("c3","M3","m3","fixture"),("c33","M33","m33","fixture")])
        research.create("c3", Region(10, 0, 1), products=[])
        script = Path(__file__).parents[1] / "src" / "gcrp" / "ui.py"
        app = AppTest.from_file(str(script), default_timeout=15).run()
        app.text_input(key="catalogue_search").set_value("M3").run()
        app.checkbox(key="catalogue_saved").check().run()
        assert not app.exception
        assert "M33 candidate" not in {button.label for button in app.button}
        next(button for button in app.button if button.label == "NGC 5272").click().run()
        assert not app.exception and app.title[0].value == "NGC 5272"
        next(button for button in app.button if button.label == "К каталогу").click().run()
        assert not app.exception
        assert app.text_input(key="catalogue_search").value == "M3"
        assert app.checkbox(key="catalogue_saved").value is True
    finally:
        st.cache_resource.clear()
