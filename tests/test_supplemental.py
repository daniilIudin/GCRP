import json
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace

import keyring
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from gcrp.archive import Archive
from gcrp.config import PRIMARY_ACCOUNT, Settings
from gcrp.geometry import Region
from gcrp.jobs import Queue, Worker
from gcrp.research import Research
from gcrp.storage import Store
from gcrp.supplemental import download_supplemental_tables


def test_parallel_tables_share_primary_token_and_keep_links(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, token="primary-test", tap_parallel_tables=2)
    store = Store(tmp_path)
    research = Research(store)
    with store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")
    run = research.create("c", Region(10, 0, 1), products=[])
    job = Queue(research).enqueue(run["id"])
    barrier = Barrier(2, timeout=5)
    third_started = Event()
    sessions = {}
    reports = []
    saved = {}

    def fake_download(client, table, ids, selection_route, on_batch):
        assert client.session.headers["Authorization"] == "Token primary-test"
        sessions[table] = client.session
        task = store.task("tap", table, {"account_ref": PRIMARY_ACCOUNT})
        store.update_task(task["id"], "complete", remote_url=f"https://gaia.aip.de/tap/async/{table}")
        on_batch(0, 1)
        if table in {"one", "two"}:
            barrier.wait()
        if table == "one":
            assert third_started.wait(5)
        if table == "three":
            third_started.set()
        on_batch(1, 1)
        return {"status": "complete"}

    monkeypatch.setattr("gcrp.supplemental.download_ids_table", fake_download)
    with store.for_queue_job(job):
        download_supplemental_tables(Archive(settings, store),
            [(name, [1], "upload", 1) for name in ("one", "two", "three")],
            lambda stage, **data: reports.append(data),
            lambda table, result, error: saved.update({table: (result, error)}))
    assert len(set(sessions.values())) == 3
    assert all(error is None and result["status"] == "complete" for result, error in saved.values())
    assert max(len(item["batches_by_table"]) for item in reports) == 2
    assert reports[-1]["remaining_product_batches"] == 0
    assert {item["supplemental_packages"][1] for item in reports} == {3}
    assert reports[0]["supplemental_packages"] == (0, 3)
    assert reports[-1]["supplemental_packages"] == (3, 3)
    assert store.request_counts(run["id"])["tap"]["confirmed"] == 3


@pytest.mark.parametrize("state", ["submitted", "submission_uncertain"])
def test_already_sent_job_recovers_with_its_original_key(tmp_path, monkeypatch, state):
    store = Store(tmp_path)
    owner = "previous-owner"
    lookup = []
    def read_key(service, account):
        lookup.append(account)
        return "old-test"
    monkeypatch.setattr(keyring, "get_password", read_key)
    task = store.task("tap", "saved-job", {"account_ref": owner})
    remote = "https://gaia.aip.de/tap/async/42"
    store.update_task(task["id"], state, remote_url=remote if state == "submitted" else None)
    task = store.get_task(task["id"])
    recovered = []

    def recover(client, identity):
        recovered.append(identity)
        assert client.session.headers["Authorization"] == "Token old-test"
        return remote

    def wait(client, url, identity):
        assert client.session.headers["Authorization"] == "Token old-test"
        assert (url, identity) == (remote, task["id"])

    def download(client, url, target):
        assert client.session.headers["Authorization"] == "Token old-test"
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.table({"source_id": [1]}), target)

    monkeypatch.setattr(Archive, "recover_tap_job", recover)
    monkeypatch.setattr(Archive, "wait", wait)
    monkeypatch.setattr(Archive, "result_url", lambda client, url, format: url + "/result")
    monkeypatch.setattr(Archive, "download", download)
    monkeypatch.setattr(Archive, "_start_tap_job", lambda *args: pytest.fail("Legacy job was submitted again"))
    archive = Archive(Settings(data_dir=tmp_path, token="primary-test"), store)
    result = archive._execute_tap_task(task, "cache", "SELECT source_id", maxrec=2, queue="2h", cache=True,
                                       format="parquet", expected_rows=1, uploads=None, language="ADQL")
    assert result["source_id"] == [1]
    assert lookup == [f"gaia.aip.de/account/{owner}"]
    assert recovered == ([task["id"]] if state == "submission_uncertain" else [])
    assert json.loads(store.get_task(task["id"])["detail_json"])["account_ref"] == owner


def test_unsent_legacy_task_is_submitted_with_primary_key(tmp_path, monkeypatch):
    store = Store(tmp_path)
    task = store.task("tap", "unsent-job", {"account_ref": "previous-owner"})
    monkeypatch.setattr(keyring, "get_password", lambda *_: pytest.fail("Unsent task opened an old key"))

    def submit(client, method, url, **kwargs):
        assert method == "POST" and url.endswith("/async")
        assert client.session.headers["Authorization"] == "Token primary-test"
        return SimpleNamespace(headers={"Location": "https://gaia.aip.de/tap/async/43"})

    def download(client, url, target):
        target.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.table({"source_id": [1]}), target)

    monkeypatch.setattr(Archive, "request", submit)
    monkeypatch.setattr(Archive, "wait", lambda *args: None)
    monkeypatch.setattr(Archive, "result_url", lambda client, url, format: url + "/result")
    monkeypatch.setattr(Archive, "download", download)
    archive = Archive(Settings(data_dir=tmp_path, token="primary-test"), store)
    result = archive._execute_tap_task(task, "cache", "SELECT source_id", maxrec=2, queue="2h", cache=True,
                                       format="parquet", expected_rows=1, uploads=None, language="ADQL")
    assert result["source_id"] == [1]
    assert json.loads(store.get_task(task["id"])["detail_json"])["account_ref"] == PRIMARY_ACCOUNT


def test_single_profile_and_download_preferences_survive_upgrade(tmp_path, monkeypatch):
    legacy = tmp_path / "gaia_account_groups.json"
    old_config = '{"active_group":"Earlier","groups":{"Earlier":["other"]},"parallel":true}'
    legacy.write_text(old_config)
    monkeypatch.setenv("GCRP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GCRP_NO_KEYRING", "1")
    monkeypatch.delenv("GCRP_TAP_PARALLEL_TABLES", raising=False)
    monkeypatch.setattr(Worker, "start", lambda worker: worker)
    st.cache_resource.clear()
    try:
        script = Path(__file__).parents[1]/"src/gcrp/ui.py"
        assert Settings.load().tap_parallel_tables == 2
        app = AppTest.from_file(str(script), default_timeout=15).run()
        app.sidebar.radio[0].set_value("Доступ к Gaia").run()
        assert not app.exception
        assert app.title[0].value == "Доступ к Gaia"
        assert all(button.label != "Группы Gaia" for button in app.sidebar.button)
        assert [item.label for item in app.sidebar.text_input if item.label == "Токен Gaia@AIP"] == ["Токен Gaia@AIP"]
        assert not any(item.label in {"Имя группы", "Ключ аккаунта"} for item in app.text_input)
        control = next(item for item in app.checkbox if item.label == "Загружать две таблицы одновременно")
        assert control.value
        control.uncheck()
        next(item for item in app.button if item.label == "Применить режим загрузки").click().run()
        assert not app.exception and Settings.load().tap_parallel_tables == 1
        assert json.loads((tmp_path/"download_preferences.json").read_text()) == {"parallel": False}
        assert legacy.read_text() == old_config
    finally:
        st.cache_resource.clear()
