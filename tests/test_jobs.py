from pathlib import Path
from threading import Event

from gcrp.config import Settings
from gcrp.geometry import Region
from gcrp.jobs import Queue,Worker
from gcrp.research import Research
from gcrp.storage import Store, atomic_json


def test_durable_queue_deduplicates_active_work_and_preserves_cancellation(tmp_path,monkeypatch):
    research=Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")
    run=research.create('c',Region(10,0,1),products=[])
    queue=Queue(research);job=queue.enqueue(run['id'],'analyse')
    assert queue.enqueue(run['id'],'analyse')==job
    queue.cancel(job)
    assert not queue.work_one(Settings(tmp_path))
    again=queue.enqueue(run['id'],'analyse');calls=[]
    monkeypatch.setattr(research,'analyse',lambda run_id:calls.append(run_id))
    assert queue.work_one(Settings(tmp_path))
    assert calls==[run['id']]
    assert {r['id']:r['state'] for r in queue.list()}=={job:'cancelled',again:'complete'}


def test_only_one_worker_can_claim_a_data_directory(tmp_path):
    queue=Queue(Research(Store(tmp_path)))
    first=Worker(queue,Settings(tmp_path));second=Worker(queue,Settings(tmp_path))
    assert first.acquire()
    try:assert not second.acquire()
    finally:first.lock.close()


def test_new_panel_can_follow_progress_and_wait_for_previous_worker(tmp_path,monkeypatch):
    research=Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")
    run=research.create('c',Region(10,0,1),products=[])
    old_queue=Queue(research)
    job=old_queue.enqueue(run['id'])
    active=Worker(old_queue,Settings(tmp_path))
    assert active.acquire()
    with research.store.connection() as db:
        db.execute("UPDATE job_queue SET state='running' WHERE id=?",(job,))

    new_queue=Queue(Research(Store(tmp_path)))
    owned=Event()
    def work_one(_):
        assert new_queue.get(job)['state']=='complete'
        owned.set()
        return False
    monkeypatch.setattr(new_queue,'work_one',work_one)
    follow=Worker(new_queue,Settings(tmp_path)).start()
    try:
        assert follow.waiting_for_worker.is_set()
        assert new_queue.get(job)['state']=='running'
        assert not owned.is_set()
        with research.store.connection() as db:
            db.execute("UPDATE job_queue SET state='complete' WHERE id=?",(job,))
        assert new_queue.get(job)['state']=='complete'
    finally:
        active.lock.close()
    try:
        assert owned.wait(5)
        assert not follow.waiting_for_worker.is_set()
    finally:
        follow.stop.set()
        follow.thread.join(5)


def test_worker_restores_resume_state_after_cancelled_session_exits(tmp_path):
    research=Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")
    run=research.create('c',Region(10,0,1),products=[])
    queue=Queue(research)
    job=queue.enqueue(run['id'])
    research.state(run['id'],'downloading')
    queue.cancel(job)
    worker=Worker(queue,Settings(tmp_path))
    assert worker.acquire()
    try:
        assert research.get(run['id'])['state']=='interrupted'
        assert queue.get(job)['state']=='cancelled'
        assert queue.get(queue.enqueue(run['id']))['run_id']==run['id']
    finally:
        worker.lock.close()


def test_stopping_during_ingest_does_not_attempt_more_tables(tmp_path, monkeypatch):
    research = Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")
    run = research.create("c", Region(10, 0, 1), products=[])
    queue = Queue(research)
    job = queue.enqueue(run["id"])
    attempted = []

    def download(archive, table, region):
        attempted.append(table)
        queue.cancel(job)
        archive.query(f"SELECT source_id FROM gaiadr4.{table}")

    monkeypatch.setattr("gcrp.research.schema", lambda archive: {})
    monkeypatch.setattr("gcrp.research.download_region_table", download)
    assert queue.work_one(Settings(tmp_path))
    assert attempted == ["gaia_source"]
    assert queue.get(job)["state"] == "cancelled"
    assert research.get(run["id"])["state"] == "interrupted"
    assert not research.store.list_tasks()

def test_recovered_full_job_uses_already_committed_analysis_files(tmp_path,monkeypatch):
    research=Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")
    run=research.create("c",Region(10,0,1),products=[])
    folder=Path(run["folder"])
    (folder/"normalized.parquet").touch()
    (folder/"membership.parquet").touch()
    atomic_json(folder/"report.json",{"run_id":run["id"]})
    research.state(run["id"],"analysing")

    def unexpected_ingest(*args):
        raise AssertionError("An already analysed run must resume without archive ingestion")

    monkeypatch.setattr(research,"ingest",unexpected_ingest)
    queue=Queue(research)
    queue.enqueue(run["id"],"full")
    assert queue.work_one(Settings(tmp_path))
    assert queue.list()[0]["state"]=="complete"
    assert research.get(run["id"])["state"]=="analysed_unvalidated"
