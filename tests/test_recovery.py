"""Recovery from a lost TAP acknowledgement, using an isolated two-row fixture."""
import json
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from gcrp.archive import Archive, ArchiveHTTPError
from gcrp.config import Settings
from gcrp.geometry import Region
from gcrp.ingest import region_manifest_path
from gcrp.jobs import Queue, Worker
from gcrp.research import Research
from gcrp.research_progress import research_progress
from gcrp.storage import Store, atomic_json, digest_file
from gcrp.tap_attempts import pending_tap_confirmations, tap_resubmission


@pytest.fixture
def interrupted(tmp_path, monkeypatch):
    store = Store(tmp_path)
    research = Research(store)
    with store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('cl','M3','candidate',10,0)")
    region = Region(10,0,1)
    run = research.create("cl", region, positional=["gaia_source"], associations=False, products=[])
    queue = Queue(research)
    settings = Settings(tmp_path, poll_interval=0)
    atomic_json(tmp_path / "audit/latest.json", {"tables":[
        {"name":"gaia_source", "columns":[{"name":key} for key in ("source_id","ra","dec")]}]})
    shard = tmp_path / "saved.parquet"
    pq.write_table(pa.table({"source_id":[1,2]}),shard)
    manifest = region_manifest_path(tmp_path,"gaia_source",region)
    atomic_json(manifest, {"status":"downloading","expected_rows":2,"max_source_id":2,"position_page_rows":2,
                           "pages":[{"rows":2,"last_source_id":2,"path":str(shard),"sha256":digest_file(shard)}]})
    posts = []
    def request(self,method,url,**kwargs):
        if method=="GET":
            return SimpleNamespace(content=b"<jobs/>")
        posts.append(kwargs["data"])
        assert method=="POST" and "COUNT(*) AS verified_n" in posts[-1]["QUERY"]
        if len(posts)==1:
            raise ArchiveHTTPError(504,"/tap/async")
        return SimpleNamespace(headers={"Location":"https://gaia.aip.de/tap/async/final"})

    def download(self,url,path):
        path.parent.mkdir(parents=True,exist_ok=True)
        pq.write_table(pa.table({"verified_n":[2]}),path)

    monkeypatch.setattr(Archive,"request",request)
    monkeypatch.setattr(Archive,"wait",lambda *args:None)
    monkeypatch.setattr(Archive,"result_url",lambda *args:"https://gaia.aip.de/result")
    monkeypatch.setattr(Archive,"download",download)
    monkeypatch.setattr("gcrp.normalize.normalize",lambda *args:{"sources":2})
    monkeypatch.setenv("GCRP_DATA_DIR",str(tmp_path))
    monkeypatch.setenv("GCRP_NO_KEYRING","1")
    monkeypatch.setattr(Worker,"start",lambda w:w)
    job_id = queue.enqueue(run["id"],"ingest")
    assert queue.work_one(settings)
    job = queue.get(job_id)
    assert job["state"]=="interrupted" and job["error_type"]=="ArchiveHTTPError"
    task, = pending_tap_confirmations(store, job)
    st.cache_resource.clear()
    yield SimpleNamespace(store=store, queue=queue, run=run["id"], job=job_id, task=task, settings=settings,
                          manifest=manifest, posts=posts, research=research)
    st.cache_resource.clear()


def test_legacy_checkpoint_and_explicit_resume_from_card(interrupted):
    t=interrupted
    current=t.research.get(t.run)
    checkpoint=Path(current["folder"])/"ingestion_progress.json"
    assert json.loads(checkpoint.read_text())["stage"]=="positional"
    atomic_json(checkpoint,{"stage":"supplemental","table":None,"tap_tables":[0,1]})
    progress=research_progress(t.store.root,current,t.queue.get(t.job))
    assert progress.table.received==progress.table.total==2
    assert progress.detail=="Проверка полноты таблицы"
    assert progress.fractions[0]==pytest.approx(2/3)
    app=AppTest.from_file(str(Path(__file__).parents[1]/'src/gcrp/ui.py'),default_timeout=20)
    app.query_params["cluster"]="cl"
    app.run()
    assert not app.exception
    assert any("HTTP 504" in x.value and t.task["display_id"] in x.value for x in app.warning)
    assert any("verified_n" in x.value for x in app.code)
    assert len(t.posts)==1
    next(x for x in app.button if x.label=="Повторить сверку и продолжить").click().run()
    assert not app.exception
    next_job,=t.queue.list(run_id=t.run,states=("queued",))
    assert t.queue.enqueue(t.run,"ingest",retry_tap=(t.job,t.task["id"]))==next_job["id"]
    assert t.queue.work_one(t.settings)
    assert t.queue.get(next_job["id"])["state"]=="complete"
    assert t.research.get(t.run)["state"]=="data_ready"
    assert len(t.posts)==2 and t.posts[0]["RUNID"]!=t.posts[1]["RUNID"]
    assert t.posts[0]["QUERY"]==t.posts[1]["QUERY"]
    assert json.loads(t.manifest.read_text())["status"]=="complete"
    assert t.store.get_task(t.task["id"])==t.task
    child=tap_resubmission(t.store,t.task)
    assert child["state"]=="complete"
    assert "last_archive_error" not in json.loads(child["detail_json"])
    assert not pending_tap_confirmations(t.store,t.queue.get(t.job))


def test_resume_without_confirmation_never_reposts_or_accepts_stale_retry(interrupted):
    t=interrupted
    new=t.queue.enqueue(t.run,"ingest")
    assert t.queue.work_one(t.settings)
    assert len(t.posts)==1 and t.queue.get(new)["state"]=="interrupted"
    with pytest.raises(ValueError):
        t.queue.enqueue(t.run,retry_tap=(t.job,t.task["id"]))
    assert not t.queue.has_active(t.run) and not tap_resubmission(t.store,t.task)


def test_cancelled_retry_cannot_start_as_journal_task(interrupted):
    t=interrupted
    new=t.queue.enqueue(t.run,retry_tap=(t.job,t.task["id"]))
    t.queue.cancel(new)
    assert not t.queue.work_one(t.settings)
    assert len(t.posts)==1


def test_retry_does_not_bypass_count_validation(interrupted, monkeypatch):
    t=interrupted
    def different_count(self,url,path):
        path.parent.mkdir(parents=True,exist_ok=True)
        pq.write_table(pa.table({"verified_n":[3]}),path)
    monkeypatch.setattr(Archive,"download",different_count)
    new=t.queue.enqueue(t.run,"ingest",retry_tap=(t.job,t.task["id"]))
    assert t.queue.work_one(t.settings)
    assert t.queue.get(new)["error_type"]=="IncompleteResult"
    assert json.loads(t.manifest.read_text())["status"]!="complete"


def test_phone_has_diagnosis_without_manual_retry_or_adql(interrupted,monkeypatch):
    monkeypatch.setenv("GCRP_LOCAL_AUTHORITY","127.0.0.1:1234")
    app=AppTest.from_file(str(Path(__file__).parents[1]/'src/gcrp/ui.py'),default_timeout=20)
    app.query_params["cluster"]="cl"
    app.run()
    assert not app.exception
    assert any("HTTP 504" in x.value for x in app.warning)
    assert all(x.label!="Повторить сверку и продолжить" for x in app.button)
    assert all("verified_n" not in x.value for x in app.code)
