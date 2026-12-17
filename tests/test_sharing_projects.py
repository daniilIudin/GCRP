from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from gcrp.geometry import Region
from gcrp.jobs import Queue, Worker
from gcrp.normalize import star_records
from gcrp.projects import Projects
from gcrp.research import Research
from gcrp.sharing import export_snapshot, import_snapshot
from gcrp.storage import Store, atomic_json, digest_file


def research_run(root):
    research=Research(Store(root))
    cluster=str(uuid4())
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES (?,'M3','confirmed',10,0)",(cluster,))
    return research,research.create(cluster,Region(10,0,1),products=[])


def test_shared_research_round_trip_is_portable_and_deduplicated(tmp_path):
    origin,run=research_run(tmp_path/"sender")
    folder=Path(run["folder"])
    identity="5853498713190525696"
    alias="5853498713190525697"
    pq.write_table(pa.table({"source_id":[identity],"raw_ids_json":[f'["{alias}"]'],
                             "phot_g_mean_mag":[14.]}),folder/"normalized.parquet")
    pq.write_table(pa.table({"source_id":[identity],"p_member":[0.91],"category":["high_probability_member"]}),
                   folder/"membership.parquet")
    atomic_json(folder/"datasets.json",{"positional":{"gaia_source":{"table":"gaia_source","status":"complete",
                "rows":1,"pages":[{"path":str(tmp_path/"private.parquet"),"job_url":"https://gaia.example/private"}]}},
                "products":{},"delivery":{}})
    atomic_json(folder/"report.json",{"parameters":{},"limitations":[],"kinematics":{},"apparent_rotation":None,
                "not_estimated":{},"membership_counts":{},"status":"analysed_unvalidated","created_at":run["created_at"]})
    origin.state(run["id"],"analysed_unvalidated")
    archive=export_snapshot(origin,run["id"])
    with ZipFile(archive) as package:
        data=package.read("datasets.json").decode()
        assert str(tmp_path) not in data and "private" not in data
    receiver=Research(Store(tmp_path/"receiver"))
    recipient=import_snapshot(receiver,archive)
    assert import_snapshot(receiver,archive)==recipient
    saved=receiver.get(recipient)
    assert saved["id"]!=run["id"] and saved["state"]=="analysed_unvalidated"
    assert digest_file(Path(saved["folder"])/"membership.parquet")==digest_file(folder/"membership.parquet")
    assert not Queue(receiver).list() and not receiver.store.list_tasks()
    star=star_records(receiver,recipient,alias)
    assert star["source_id"]==identity and star["membership"][0]["p_member"]==0.91
    assert len(receiver.catalogue.search("M3"))==1
    assert len(receiver.list())==1


def test_import_rejects_unlisted_zip_entries(tmp_path):
    source=tmp_path/"invalid.zip"
    with ZipFile(source,"w") as archive:
        archive.writestr("../outside.txt","unexpected")
        archive.writestr("gcrp-research.json",'{"format":"gcrp-research-v1","source":{},"files":{}}')
    research=Research(Store(tmp_path/"destination"))
    with pytest.raises(ValueError):
        import_snapshot(research,source)
    assert not (research.store.root/"outside.txt").exists() and not research.list()


def test_projects_ui_groups_research_without_changing_originals(tmp_path,monkeypatch):
    research,run=research_run(tmp_path)
    monkeypatch.setenv("GCRP_DATA_DIR",str(tmp_path))
    monkeypatch.setenv("GCRP_NO_KEYRING","1")
    monkeypatch.setattr(Worker,"start",lambda worker:worker)
    st.cache_resource.clear()
    try:
        script=Path(__file__).parents[1]/"src/gcrp/ui.py"
        app=AppTest.from_file(str(script),default_timeout=15).run()
        app.sidebar.radio[0].set_value("Проекты").run()
        next(w for w in app.text_input if w.label=="Название проекта").set_value("Шаровые скопления")
        next(b for b in app.button if b.label=="Создать").click().run()
        next(w for w in app.selectbox if w.label=="Добавить исследование").select(run["id"])
        next(b for b in app.button if b.label=="Добавить в проект").click().run()
        assert not app.exception
        project=Projects(research.store).list()[0]
        assert project["total"]==1
        app.button(key=f"open-project-run-{run['id']}").click().run()
        assert app.title[0].value=="M3"
        next(b for b in app.button if b.label=="К проектам").click().run()
        app.button(key=f"remove-project-run-{run['id']}").click().run()
        assert not app.exception and not Projects(research.store).runs(project["id"])
        assert research.get(run["id"])["id"]==run["id"]
    finally:
        st.cache_resource.clear()


def test_same_size_membership_from_different_source_is_not_shared(tmp_path):
    research,run=research_run(tmp_path)
    folder=Path(run["folder"])
    pq.write_table(pa.table({"source_id":["5853498713190525696"]}), folder/"normalized.parquet")
    pq.write_table(pa.table({"source_id":pa.array(["5853498713190525697"],type=pa.large_string()),
                             "p_member":[.9],"category":["likely"]}),folder/"membership.parquet")
    atomic_json(folder/"report.json",{"sources":1})
    atomic_json(folder/"datasets.json",{"products":{},"positional":{}})
    research.state(run["id"],"analysed_unvalidated")
    with pytest.raises(ValueError,match="Идентификаторы"):
        export_snapshot(research,run["id"])
    assert not list((tmp_path/"shares").glob("*.zip"))
