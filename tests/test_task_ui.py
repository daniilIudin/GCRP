import csv
import json
from pathlib import Path

import pytest
import pyarrow as pa
import pyarrow.parquet as pq
import streamlit as st
from streamlit.testing.v1 import AppTest

from gcrp.geometry import Region
from gcrp.ingest import region_manifest_path
from gcrp.jobs import Queue, Worker
from gcrp.research import Research
from gcrp.storage import Store, atomic_json
from gcrp.task_ui import requests_csv


@pytest.fixture
def task_app(tmp_path, monkeypatch):
    monkeypatch.setenv("GCRP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GCRP_NO_KEYRING", "1")
    monkeypatch.setattr(Worker, "start", lambda worker: worker)
    st.cache_resource.clear()
    yield
    st.cache_resource.clear()


def test_research_workflow_and_scoped_archive_requests(tmp_path, task_app):
    store = Store(tmp_path)
    research = Research(store)
    with store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) "
                   "VALUES ('cl','M3','candidate',10,0)")
        db.execute("INSERT INTO catalogue_sources VALUES ('test','Test','https://example.invalid','1','2026-01-01')")
        db.execute("INSERT INTO cluster_aliases VALUES ('cl','M3','m3','test')")
    run = research.create("cl", Region(10, 0, 1), products=[])
    research.create("cl", Region(10, 0, 1), products=[])
    queue = Queue(research)
    job = queue.get(queue.enqueue(run["id"]))
    research.state(run["id"], "downloading")
    with store.connection() as db:
        db.execute("UPDATE job_queue SET state='running' WHERE id=?", (job["id"],))
    atomic_json(region_manifest_path(tmp_path, "gaia_source", Region(10, 0, 1)),
                {"status": "downloading", "expected_rows": 80000, "position_page_rows": 50000,
                 "pages": [{"rows": 50000}]})
    atomic_json(Path(run["folder"]) / "ingestion_progress.json", {
        "stage": "positional", "table": "gaia_source", "tap_tables": [0, 10],
    })
    with store.for_queue_job(job["id"]):
        archive = store.task("tap", "retrieved", {"adql": "SELECT TOP 1 source_id FROM gaiadr4.gaia_source"})
        delivery = store.task("data_delivery", "delivery", {"product": "epoch_photometry"})
    provider_id = "b3ce9ce8-27d8-4e8c-a736-6964bf5c50f5"
    store.update_task(archive["id"], "complete", remote_url=f"https://gaia.aip.de/tap/async/{provider_id}")
    uncertain = store.task("tap", "uncertain", {"adql": "SELECT COUNT(*) FROM gaiadr4.gaia_source"})
    store.update_task(uncertain["id"], "submission_uncertain")

    script = Path(__file__).parents[1] / "src" / "gcrp" / "ui.py"
    app = AppTest.from_file(str(script), default_timeout=15).run()
    assert "Задачи" not in app.sidebar.radio[0].options
    app.sidebar.radio[0].set_value("Исследования").run()
    assert not app.exception and app.title[0].value == "Исследования"
    app.sidebar.radio(key="gcrp-time-style").set_value("readable").run()
    assert any(f"сегодня в" in item.value and job["display_id"] in item.value for item in app.caption)
    assert len(app.get("plotly_chart")) == 2
    charts = [json.loads(chart.proto.spec) for chart in app.get("plotly_chart")]
    assert any(chart["layout"]["annotations"][0]["text"] == "1,7%" for chart in charts)
    assert any(chart["data"][0]["values"] == [0.05, 0.95, 0., 1., 0., 1.] for chart in charts)
    assert not app.get("progress")
    assert any("Запросов принято Gaia · 1" in item.value for item in app.caption)
    next(button for button in app.button if button.key == f'open-research-{run["id"]}').click().run()
    assert not app.exception
    assert app.selectbox(key="research-version-cl").value == run["id"]
    assert any(item.label == "История исследований · 2" for item in app.expander)
    assert all(button.label not in ("Новое исследование", "Начать исследование") for button in app.button)
    assert any(item.label == "Подробности прогресса" for item in app.expander)
    assert any("1 из 2" in item.value and "TAP с проверками 4" in item.value for item in app.caption)
    assert any("TAP** · 1 в журнале · 1 принято Gaia" in item.value for item in app.markdown)
    atomic_json(Path(run["folder"]) / "ingestion_progress.json", {
        "stage": "supplemental", "tap_tables": [2, 10], "supplemental_packages": [15, 60], "batches_by_table": {"xp_summary": [5, 10]},
    })
    app.run()
    chart = json.loads(app.get("plotly_chart")[0].proto.spec)
    assert chart["data"][0]["values"] == [0.25, 0.75, 0., 1., 0., 1.]
    assert chart["layout"]["annotations"][0]["text"] == "8,3%"
    for batches in ([15,60],[0,12]):
        atomic_json(Path(run["folder"]) / "ingestion_progress.json", {
            "stage":"supplemental","supplemental_packages":batches,"tap_tables":[4,10],
        })
        app.run()
        chart=json.loads(app.get("plotly_chart")[0].proto.spec)
        assert chart["layout"]["annotations"][0]["text"]=="13,3%"
        assert any("4 из 10 таблиц TAP" in item.value for item in app.caption)
    research.state(run["id"], "normalizing")
    atomic_json(Path(run["folder"]) / "normalization_progress.json", {"steps_completed": 1})
    app.run()
    chart = json.loads(app.get("plotly_chart")[0].proto.spec)
    assert chart["data"][0]["values"] == pytest.approx([1., 0., 1/3, 2/3, 0., 1.])
    assert chart["layout"]["annotations"][1]["text"] == "всего"
    assert chart["layout"]["annotations"][0]["text"] == "44,4%"
    assert any("Объединяем измерения звёзд" in row.value for row in app.markdown)
    app.session_state[f'profile-requests-{run["id"]}'] = True
    app.run()
    assert not app.exception
    ledger = next(frame.value for frame in app.dataframe if "ID в Gaia TAP" in frame.value.columns)
    assert set(ledger["ID в GCRP"]) == {archive["display_id"], delivery["display_id"]}
    assert ledger.loc[ledger["ID в GCRP"] == archive["display_id"], "ID в Gaia TAP"].iloc[0] == provider_id
    assert ledger["Обновлено"].str.startswith("сегодня в").all()
    visible = [name for name in ledger.columns if name != "ID в Data Delivery"]
    app.multiselect(key=f'gaia-request-columns-{run["id"]}').set_value(visible).run()
    assert not app.exception

    app.sidebar.radio[0].set_value("Доступ к Gaia").run()
    app.session_state["archive-requests"] = True
    app.run()
    assert not app.exception
    ledger = app.dataframe[0].value
    assert list(ledger.columns) == visible
    assert set(ledger["ID в GCRP"]) == {archive["display_id"], uncertain["display_id"], delivery["display_id"]}
    assert provider_id in ledger["ID в Gaia TAP"].values
    assert "id" not in ledger.columns

    next(control for control in app.selectbox if control.label == "Служба").select("Gaia TAP").run()
    next(control for control in app.selectbox if control.label == "Статус").select("Требуют внимания").run()
    assert not app.exception
    assert list(app.dataframe[0].value["ID в GCRP"]) == [uncertain["display_id"]]

    search = next(control for control in app.text_input if control.label == "Поиск запроса")
    search.set_value(provider_id).run()
    assert not app.exception
    assert list(app.dataframe[0].value["ID в GCRP"]) == [archive["display_id"]]
    assert {archive["display_id"], provider_id} <= {block.value for block in app.code}

    search = next(control for control in app.text_input if control.label == "Поиск запроса")
    search.set_value(uncertain["display_id"]).run()
    next(button for button in app.button if button.label == "Переотправить как новую").click().run()
    assert not app.exception
    retry = next(row for row in store.list_tasks(kind="tap") if row["state"]=="planned")
    assert any(retry["display_id"] in label.value for label in app.caption)
    assert retry["remote_job_id"] is None
    assert store.get_task(uncertain["display_id"])["state"] == "submission_uncertain"

    app.sidebar.radio[0].set_value("Исследования").run()
    next(button for button in app.button if button.label == "Новое исследование").click().run()
    assert app.title[0].value == "Новое исследование"
    next(field for field in app.text_input if field.label == "Найти скопление").set_value("M3").run()
    next(button for button in app.button if button.label == "M3").click().run()
    next(control for control in app.number_input if control.label == "Радиус области, °").set_value(0.75).run()
    next(button for button in app.button if button.label == "Запустить исследование").click().run()
    assert not app.exception and app.title[0].value == "M3"
    assert app.sidebar.radio[0].value == "Исследования"
    created = research.list()[0]
    assert app.selectbox(key="research-version-cl").value == created["id"]
    assert research.get(created["id"])["config"]["region"]["radius_deg"] == 0.75
    basic = research.get(created["id"])["config"]
    assert basic["mode"] == "basic" and basic["positional"] == ["gaia_source"]
    assert not basic["products"] and not basic["associations"] and not basic["delivery"]
    assert queue.list(run_id=created["id"])[0]["state"] == "queued"

    app.session_state["research_create_open"] = True
    app.session_state["research_create_cluster"] = "cl"
    app.session_state["research_extends"] = created["id"]
    app.query_params.clear()
    app.run()
    assert app.radio(key=f'scope-{created["id"]}').value == "extended"
    next(control for control in app.multiselect if control.label == "Какие данные добавить").set_value(["variable"]).run()
    next(button for button in app.button if button.label == "Запустить исследование").click().run()
    assert not app.exception
    extended = research.get(research.list()[0]["id"])["config"]
    assert extended["mode"] == "extended" and extended["extends"] == created["id"]
    assert extended["product_groups"] == ["variable"] and extended["positional"] == basic["positional"]
    assert extended["region"] == basic["region"] and extended["data_snapshot"] == basic["data_snapshot"]
    assert research.get(created["id"])["config"] == basic

    app.sidebar.radio[0].set_value("Инструкция").run()
    assert not app.exception and app.title[0].value == "Как пользоваться GCRP"
    assert next(button for button in app.button if button.label == "Открыть исследования")
    app.sidebar.radio(key="gcrp-time-style").set_value("short").run()
    reopened = AppTest.from_file(str(script), default_timeout=15).run()
    assert reopened.sidebar.radio(key="gcrp-time-style").value == "short"
    reopened.sidebar.radio[0].set_value("Доступ к Gaia").run()
    reopened.session_state["archive-requests"] = True
    reopened.run()
    assert not reopened.exception
    assert list(reopened.dataframe[0].value.columns) == visible
    assert reopened.dataframe[0].value["Обновлено"].str.fullmatch(r"\d{2}:\d{2}").all()


def test_request_journal_pages_by_number_and_exports_all_filtered_rows(tmp_path, task_app):
    store = Store(tmp_path)
    for i in range(105):
        store.task("tap", str(i), {})
    store.task("data_delivery", "delivery", {})
    with store.connection() as db:
        db.execute("UPDATE tasks SET updated_at='2027-01-01T00:00:00+00:00' WHERE display_id='GCRP-000001'")
    script = Path(__file__).parents[1] / "src" / "gcrp" / "ui.py"
    app = AppTest.from_file(str(script), default_timeout=15).run()
    app.sidebar.radio[0].set_value("Доступ к Gaia").run()
    app.session_state["archive-requests"] = True
    app.run()
    app.selectbox(key="gaia-request-kind-archive").select("Gaia TAP").run()
    assert app.dataframe[0].value["ID в GCRP"].tolist() == [f"GCRP-{i:06d}" for i in range(105, 5, -1)]
    app.button(key="next-archive").click().run()
    assert app.dataframe[0].value["ID в GCRP"].tolist() == [f"GCRP-{i:06d}" for i in range(5, 0, -1)]
    rows = list(csv.DictReader(requests_csv(store, {"kind": "tap", "sort_by_number": True}).decode("utf-8-sig").splitlines()))
    assert len(rows) == 105 and rows[-1]["ID в GCRP"] == "GCRP-000001"
    assert rows[-1]["Обновлено"] == "2027-01-01T00:00:00+00:00"


def test_partial_download_exposes_counts_and_resumable_actions(tmp_path, task_app):
    store = Store(tmp_path)
    research = Research(store)
    with store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) "
                   "VALUES ('cl','M3','candidate',10,0)")
    run = research.create("cl", Region(10, 0, 1), products=["xp_summary"])
    research.state(run["id"], "data_ready_partial")
    folder = Path(run["folder"])
    atomic_json(folder / "datasets.json", {
        "positional": {"gaia_source": {"status": "complete", "rows": 1}},
        "products": {"xp_summary": {"status": "interrupted", "error_type": "Cancelled"}},
    })
    pq.write_table(pa.table({"source_id": [1]}), folder / "normalized.parquet")

    script = Path(__file__).parents[1] / "src" / "gcrp" / "ui.py"
    app = AppTest.from_file(str(script), default_timeout=15)
    app.query_params["cluster"] = "cl"
    app.run()
    assert not app.exception
    assert any("Основные таблицы** · 1 из 1" in item.value and "Дополнительные таблицы** · 0 из 1" in item.value
               for item in app.markdown)
    assert any(expander.label == "Что осталось загрузить · 1" for expander in app.expander)
    assert all(expander.label != "История исследований · 1" for expander in app.expander)
    assert any(expander.label == "Справка о скоплении" for expander in app.expander)
    next(button for button in app.button if button.label == "Рассчитать по сохранённым данным").click().run()
    assert not app.exception
    clone = research.list("cl")[0]
    assert clone["id"] != run["id"]
    assert Queue(research).list(run_id=clone["id"])[0]["operation"] == "analyse"
    assert research.get(run["id"])["state"] == "data_ready_partial"

    app.selectbox(key="research-version-cl").select(run["id"]).run()
    next(button for button in app.button if button.label == "Продолжить исследование").click().run()
    assert not app.exception
    assert Queue(research).list(run_id=run["id"])[0]["operation"] == "full"


def test_resume_button_is_visible_during_cancelled_download_checkpoint(tmp_path, task_app):
    store=Store(tmp_path)
    research=Research(store)
    with store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('cl','M3','candidate',10,0)")
    run=research.create('cl',Region(10,0,1),products=[])
    queue=Queue(research)
    old_job=queue.enqueue(run['id'])
    research.state(run['id'],'downloading')
    queue.cancel(old_job)

    script=Path(__file__).parents[1]/'src/gcrp/ui.py'
    app=AppTest.from_file(str(script),default_timeout=15)
    app.query_params['cluster']='cl'
    app.run()
    assert not app.exception
    next(button for button in app.button if button.label=='Продолжить исследование').click().run()
    assert not app.exception
    assert queue.list(run_id=run['id'])[0]['state']=='queued'
    assert queue.get(old_job)['state']=='cancelled'


def test_delayed_download_offers_resume_in_place(tmp_path, task_app):
    research = Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('cl','M3','candidate',10,0)")
    run = research.create("cl", Region(10, 0, 1), products=[])
    queue = Queue(research)
    job = queue.enqueue(run["id"])
    research.state(run["id"],"interrupted")
    with research.store.connection() as db:
        db.execute("INSERT INTO job_retries VALUES (?,2,?)", (job,"2030-05-07T01:23:00+00:00"))
    script = Path(__file__).parents[1] / "src" / "gcrp" / "ui.py"
    app = AppTest.from_file(str(script),default_timeout=15).run()
    app.sidebar.radio[0].set_value("Исследования").run()
    next(button for button in app.button if button.key == f'open-research-{run["id"]}').click().run()
    assert not app.exception
    assert any("2 из 3" in info.value for info in app.info)
    next(button for button in app.button if button.label=="Продолжить сейчас").click().run()
    assert not app.exception and not queue.get(job)["retry_at"]
    assert len(queue.list())==1 and not any(button.label=="Продолжить сейчас" for button in app.button)
