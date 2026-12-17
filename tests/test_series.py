import pytest
import requests
from gcrp.archive import ArchiveHTTPError
from gcrp.jobs import Queue
from gcrp.config import Settings
from gcrp.research import Research
from gcrp.series import create_series, resolve, model_plan, pause, resume, series_status
from gcrp.storage import Store


@pytest.fixture
def series_queue(tmp_path):
    research=Research(Store(tmp_path))
    with research.store.connection() as db:
        db.executemany("""INSERT INTO clusters (id,primary_name,status,ra_deg,dec_deg)
                       VALUES (?,?,'candidate',10,0)""",[('a','M 13'),('b','M 15'),('c','M 3')])
    items,errors=resolve(research.catalogue,"M 13; M 15, M13\nXYZ_404")
    assert errors==["XYZ_404"] and len(items)==2
    queue=Queue(research)
    plan=model_plan(items,["random_forest","xd"])
    assert [m for _,_,m in plan]==[["xd"],["xd"]]
    create_series(queue,plan,"Test","group")
    return queue,plan,Settings(tmp_path)


def test_transaction_and_restart(series_queue):
    q,plan,_=series_queue
    create_series(q,plan,"Test","group")
    assert len(q.list())==2
    old=set((q.store.root/"research").iterdir())
    extra=model_plan(resolve(q.research.catalogue,"M 3")[0],["xd"])
    with pytest.raises(ValueError,match="уже исследуется"):
        create_series(q,extra+plan,"Other","g2")
    assert len(q.list())==2 and not series_status(q,"g2")[0]
    assert old==set((q.store.root/"research").iterdir())
    pause(q,"group")
    q=Queue(Research(Store(q.store.root)))
    assert series_status(q,"group")[1]["cancelled"]==2
    assert resume(q,"group")==2 and resume(q,"group")==0
    assert len(q.research.list())==2
    assert len({j["display_id"] for j in q.list()})==4
    assert all(q.research.get(j["run_id"])["config"]["positional"]==["gaia_source"] for j in q.list())


def complete(q,monkeypatch):
    def ready(rid,archive):
        q.research.state(rid,"data_ready")
    monkeypatch.setattr(q.research,"ingest",ready)
    monkeypatch.setattr(q.research,"analyse",lambda rid:q.research.state(rid,"analysed_unvalidated"))


def test_eta_and_completed_excluded_from_resume(series_queue,monkeypatch):
    q,plan,settings=series_queue
    complete(q,monkeypatch)
    assert q.work_one(settings)
    with q.store.connection() as db:
        db.execute("UPDATE series_items SET started_at='2026-01-01T02:00:00+00:00' WHERE ordinal=0")
        db.execute("UPDATE job_queue SET updated_at='2026-01-01T02:02:00+00:00' WHERE state='complete'")
    rows,counts,ratio,eta=series_status(q,"group")
    assert ratio==.5 and eta==120 and rows[0]["cluster_id"]=="a"
    pause(q,"group")
    assert resume(q,"group")==1
    assert q.work_one(settings)
    assert series_status(q,"group")[2:]==(1.,None)


def test_retry_unblocks_next_and_survives_reopen(series_queue,monkeypatch):
    q,_,settings=series_queue
    def timeout(rid,archive):
        q.research.state(rid,"interrupted")
        raise requests.Timeout()
    monkeypatch.setattr(q.research,"ingest",timeout)
    assert q.work_one(settings)
    q=Queue(Research(Store(q.store.root)))
    rows,counts,ratio,eta=series_status(q,"group")
    assert rows[0]["retry_at"] and counts["queued"]==2 and eta is None
    complete(q,monkeypatch)
    assert q.work_one(settings) and not q.work_one(settings)
    assert series_status(q,"group")[0][1]["job_state"]=="complete"
    monkeypatch.setattr(q.research,"ingest",timeout)
    for _ in range(3):
        with q.store.connection() as db:
            db.execute("UPDATE series_items SET retry_at=NULL")
        assert q.work_one(settings)
    rows,counts,ratio,eta=series_status(q,"group")
    assert rows[0]["retries"]==3 and counts["interrupted"]==1
    assert not q.work_one(settings) and len(q.list())==2


@pytest.mark.parametrize("status,task_state",[(504,"submitting"),(504,"submission_uncertain"),(403,None)])
def test_no_repeat_for_unknown_post_or_auth(series_queue,monkeypatch,status,task_state):
    q,_,settings=series_queue
    def fail(rid,archive):
        if task_state:
            t=q.store.task("tap","test",{})
            q.store.update_task(t["id"],task_state)
        raise ArchiveHTTPError(status,"/tap")
    monkeypatch.setattr(q.research,"ingest",fail)
    assert q.work_one(settings)
    rows,counts,*_=series_status(q,"group")
    assert counts["interrupted"]==1 and rows[0]["retries"]==0


def test_pause_while_waiting_for_archive(series_queue,monkeypatch):
    q,_,settings=series_queue
    def fail(rid,archive):
        pause(q,"group")
        raise requests.Timeout()
    monkeypatch.setattr(q.research,"ingest",fail)
    assert q.work_one(settings) and not q.work_one(settings)
    assert series_status(q,"group")[1]["cancelled"]==2


def test_resuming_series_leaves_archived_runs_untouched(series_queue):
    from gcrp.run_groups import archive_run
    q,_,settings=series_queue
    pause(q,"group")
    rid=series_status(q,"group")[0][0]["run_id"]
    archive_run(q,rid,True)
    assert resume(q,"group")==1
    assert not q.has_active(rid) and series_status(q,"group")[1]["archived"]==1
    archive_run(q,rid,False)
    assert not q.has_active(rid)
    assert resume(q,"group")==1
    assert q.has_active(rid)
