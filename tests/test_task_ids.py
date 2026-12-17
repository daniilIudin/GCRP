from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

from gcrp.catalogue import SCHEMA as catalogue_schema
from gcrp.config import Settings
from gcrp.geometry import Region
from gcrp.jobs import Queue, SCHEMA as queue_schema
from gcrp.research import Research, SCHEMA as research_schema
from gcrp.storage import Store, SCHEMA as store_schema
from gcrp.tap_attempts import prepare_tap_resubmission, tap_resubmission


def add_cluster(db):
    db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")


def test_migrates_legacy_queue_and_archive_in_one_stable_order(tmp_path):
    date = "2026-12-11T11:22:33+00:00"
    tap_url = "https://gaia.aip.de/tap/async/job-123"
    with sqlite3.connect(tmp_path / "gcrp.sqlite") as db:
        for schema in (store_schema, catalogue_schema, research_schema, queue_schema):
            db.executescript(schema)
        add_cluster(db)
        db.execute("INSERT INTO research_runs VALUES ('run','c','old','planned','{}',?,?,?,NULL)",
                   (date, date, str(tmp_path)))
        db.execute("INSERT INTO job_queue VALUES ('legacy-queue','run','ingest','queued',?,?,NULL)", (date, date))
        db.execute("INSERT INTO tasks VALUES ('uncertain','tap','a','submission_uncertain',NULL,NULL,?,?,?)",
                   (json.dumps({"adql":"SELECT source_id FROM gaiadr4.gaia_source"}), date, date))
        db.execute("INSERT INTO tasks VALUES ('known','tap','b','complete',?,NULL,'{}','2026-12-11T11:21',?)",
                   (tap_url, date))
    queue = Queue(Research(Store(tmp_path)))
    store = queue.store
    assert store.get_task("known")["display_id"] == "GCRP-000001"
    assert store.get_task("GCRP-000001")["remote_url"] == tap_url
    assert store.find_tasks("job-123")[0]["id"] == "known"
    assert store.find_tasks(tap_url)[0]["remote_job_id"] == "job-123"
    job = queue.get("gcrp-000002")
    assert job["id"] == "legacy-queue" and job["cluster_id"] == "c" and job["cluster_name"] == "Fixture"
    assert store.list_tasks(queue_id=job["id"]) == []
    original = store.list_tasks(state="submission_uncertain", limit=1)[0]
    assert original["display_id"] == "GCRP-000003" and original["remote_job_id"] is None
    queue.cancel(job["display_id"])
    assert queue.get("legacy-queue")["state"] == "cancelled"
    replacement = prepare_tap_resubmission(store, original["display_id"])
    assert replacement["display_id"] == "GCRP-000004"
    assert json.loads(replacement["detail_json"])["retry_of"] == "uncertain"
    assert prepare_tap_resubmission(store, original["id"]) == tap_resubmission(store, original)
    store = Store(tmp_path)
    assert store.get_task(original["display_id"]) == original
    assert store.task("fixture", "new", {})["display_id"] == "GCRP-000005"


def test_queue_links_reused_query_and_returns_provider_id_ambiguities(tmp_path, monkeypatch):
    research = Research(Store(tmp_path))
    store = research.store
    with store.connection() as db:
        add_cluster(db)
    run = research.create("c", Region(10, 0, 1), products=[])
    queue = Queue(research)
    queue_id = queue.enqueue(run["id"], "ingest")
    tap = store.task("tap", "first", {})
    tap_url = "https://gaia.aip.de/tap/async/known"
    store.update_task(tap["id"], "complete", remote_url=tap_url)

    def ingest(run_id, archive):
        assert archive.store.task("tap", "first", {})["id"] == tap["id"]
        dds = archive.store.task("data_delivery", "second", {})
        archive.store.update_task(dds["id"], "complete",
                                  remote_url="https://gaia.aip.de/uws/data-delivery/known")
        research.state(run_id, "data_ready")

    monkeypatch.setattr(research, "ingest", ingest)
    assert queue.work_one(Settings(tmp_path))
    job = queue.list(limit=1)[0]
    assert job["id"] == queue_id and job["state"] == "complete"
    related = store.list_tasks(queue_id=job["display_id"])
    assert {task["display_id"] for task in related} == {"GCRP-000002", "GCRP-000003"}
    assert len(store.find_tasks("known")) == 2
    assert store.find_tasks(tap_url) == [store.get_task(tap["id"])]
    unrelated = store.task("fixture", "third", {})
    assert unrelated["id"] not in {task["id"] for task in store.list_tasks(queue_id=queue_id)}


def test_parallel_allocations_keep_display_ids_unique_and_dedup_stable(tmp_path):
    research = Research(Store(tmp_path))
    store = research.store
    with store.connection() as db:
        add_cluster(db)
    run = research.create("c", Region(10, 0, 1), products=[])
    queue = Queue(research)

    def create(index):
        if index % 2:
            return queue.enqueue(run["id"])
        return store.task("tap", str(index % 6), {})["id"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        identities = list(pool.map(create, range(24)))
    assert len(set(identities)) == 4
    rows = queue.list() + store.list_tasks()
    assert sorted(row["display_id"] for row in rows) == [
        "GCRP-000001", "GCRP-000002", "GCRP-000003", "GCRP-000004",
    ]
