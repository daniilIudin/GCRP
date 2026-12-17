import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import requests

from gcrp.archive import Archive, ArchiveHTTPError, IncompleteResult
from gcrp.config import Settings
from gcrp.geometry import Region
from gcrp.jobs import Queue
from gcrp.research import Research
from gcrp.storage import Store, atomic_json, digest_file


@pytest.fixture
def local(tmp_path):
    research=Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Test','candidate',10,0)")
    return Queue(research),Settings(tmp_path,poll_interval=0)


def create(q,**options):
    return q.research.create("c",Region(10,0,1),associations=False,**options)


def test_retries_durable_order_id_bound_and_cancel(local,monkeypatch):
    q,settings=local
    first,second=[create(q,products=[])["id"] for _ in range(2)]
    job=q.enqueue(first)
    display=q.get(job)["display_id"]
    more=q.enqueue(second,"ingest")
    def execute(identity,client):
        if identity==first:
            q.research.state(first,"interrupted")
            raise requests.exceptions.ChunkedEncodingError()
    monkeypatch.setattr(q.research,"ingest",execute)
    assert q.work_one(settings)
    q=Queue(q.research)
    assert q.get(display)["retry_at"] and q.get(display)["retries"]==1
    assert q.work_one(settings) and q.get(more)["state"]=="complete" and not q.work_one(settings)
    for i in [2,3,4]:
        q.retry_now(job)
        assert q.work_one(settings)
        assert q.get(display)["retries"]==min(i,3)
    assert q.get(display)["state"]=="interrupted" and not q.get(display)["retry_at"]
    assert len(q.list())==2
    other=q.enqueue(first)
    assert q.work_one(settings) and q.get(other)["retries"]==1
    q.cancel(q.get(other)["display_id"])
    q.retry_now(other)
    assert not q.work_one(settings) and not q.get(other)["retry_at"]
    assert q.get(other)["state"]=="cancelled"


@pytest.mark.parametrize("case",["ambiguous","submitting","auth","wrong_count","cancel","analysis"])
def test_no_automatic_repeat_when_it_is_unsafe(local,monkeypatch,case):
    q,settings=local
    run=create(q,products=[])
    job=q.enqueue(run["id"],"analyse" if case=="analysis" else "full")
    def fail(*args):
        if case in {"ambiguous","submitting"}:
            t=q.store.task("tap","key",{})
            q.store.update_task(t["id"],"submitting" if case=="submitting" else "submission_uncertain")
        if case=="auth":raise ArchiveHTTPError(401,"/tap")
        if case=="wrong_count":raise IncompleteResult("Wrong count")
        if case=="cancel":
            q.cancel(job)
            return
        raise requests.Timeout()
    monkeypatch.setattr(q.research,"analyse",fail)
    monkeypatch.setattr(q.research,"ingest",fail)
    assert q.work_one(settings)
    saved=q.get(job)
    assert saved["state"]==("cancelled" if case=="cancel" else "interrupted")
    assert not saved["retry_at"] and not q.work_one(settings)


def test_late_cancel_does_not_undo_pause(local,monkeypatch):
    q,settings=local
    job=q.enqueue(create(q,products=[])["id"],"analyse")
    monkeypatch.setattr(q.research,"analyse",lambda rid:q.cancel(job))
    assert q.work_one(settings)
    assert q.get(job)["state"]=="cancelled"


def test_extended_selection_replanned_and_then_reused(local,monkeypatch,tmp_path):
    q,settings=local
    run=create(q,products=["all_source_rvs"],positional=["gaia_source","crowded_field_source"])
    job=q.enqueue(run["id"],"ingest")
    source=5853498713190525697
    seen=[]
    def region(archive,table,region):
        if table=="crowded_field_source" and not seen:raise requests.ReadTimeout()
        path=tmp_path/(table+".parquet")
        pq.write_table(pa.table({"source_id":[source if table=="gaia_source" else source+1]}),path)
        return dict(table=table,rows=1,status="complete",pages=[dict(path=str(path),sha256=digest_file(path))])
    def supplemental(archive,plan,progress,save):
        for name,ids,_,_ in plan:
            seen.append(list(ids))
            save(name,dict(table=name,status="complete",rows=0,pages=[]),None)
    monkeypatch.setattr("gcrp.research.schema",lambda a:{})
    monkeypatch.setattr("gcrp.research.download_region_table",region)
    monkeypatch.setattr("gcrp.research.download_supplemental_tables",supplemental)
    monkeypatch.setattr("gcrp.normalize.normalize",lambda *args:{"sources":len(seen)})
    assert q.work_one(settings) and q.get(job)["retry_at"]
    assert q.research.get(run["id"])["state"]=="data_ready_partial"
    with q.store.connection() as db:
        db.execute("UPDATE job_retries SET retry_at='2001-01-01T00:00:00+00:00'")
    assert q.work_one(settings) and q.get(job)["state"]=="complete"
    assert q.research.get(run["id"])["state"]=="data_ready"
    q.research.ingest(run["id"],Archive(settings,q.store))
    assert seen==[[source],[source,source+1]]


@pytest.mark.parametrize("reason",["missing","changed","different_run","truncated"])
def test_report_cannot_mask_missing_or_mismatched_membership(local,reason):
    q,settings=local
    run=create(q,products=[])
    folder=Path(run["folder"])
    path=folder/"membership.parquet"
    pq.write_table(pa.table({"source_id":[1]}),path)
    report={"run_id":run["id"],"membership_sha256":digest_file(path),"sources":1}
    if reason=="missing":path.unlink()
    if reason=="changed":pq.write_table(pa.table({"source_id":[2]}),path)
    if reason=="different_run":report["run_id"]="different"
    if reason=="truncated":report["sources"]=2
    atomic_json(folder/"report.json",report)
    q.research.state(run["id"],"analysing")
    job=q.enqueue(run["id"],"analyse")
    assert q.work_one(settings) and q.get(job)["state"]=="interrupted"
    assert q.get(job)["error_type"]=="IncompleteResult"
    assert q.research.get(run["id"])["state"]=="interrupted"
