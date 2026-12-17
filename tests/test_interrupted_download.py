"""Regression cases for interrupted streams and Windows file sharing."""
import io
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import requests

from gcrp.archive import Archive, ArchiveHTTPError, Cancelled, IncompleteResult
from gcrp.config import Settings
from gcrp.geometry import Region
from gcrp.ingest import download_ids_table, download_region_table, region_manifest_path
from gcrp.jobs import Queue
from gcrp.research import Research
from gcrp.research_progress import research_progress
from gcrp.run_failures import explain, report_for
from gcrp.storage import Store, atomic_json, replace_file
from gcrp.transfer import SplitPage

REGION = Region(10., 0., 1.)
TABLE = "gaia_source"


class Body:
    status_code = 200
    headers = {"Transfer-Encoding": "chunked"}

    def __init__(self, data=None):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def iter_content(self, size):
        if self.data is None:
            yield b"PAR1" + b"x" * (512 * 1024)
            raise requests.exceptions.ChunkedEncodingError()
        stream = io.BytesIO()
        pq.write_table(pa.table(self.data), stream)
        yield stream.getvalue()


@pytest.fixture
def client(tmp_path):
    store = Store(tmp_path)
    atomic_json(tmp_path / "audit/latest.json", {"tables": [
        {"name": name, "columns": [{"name": c} for c in ("source_id", "ra", "dec")]}
        for name in (TABLE, "all_source_flags")
    ]})
    return Archive(Settings(tmp_path, poll_interval=0), store)


def test_failed_stream_splits_and_survives_pause_after_first_small_page(client, tmp_path):
    queries, file_gets = [], []
    path = region_manifest_path(tmp_path, TABLE, REGION)
    start = 5853498713190525697
    end = start + 11999

    def handle(method, url, **kw):
        if method == "POST":
            queries.append(kw["data"]["QUERY"])
            return SimpleNamespace(headers={"Location": str(len(queries))})
        if not url.endswith("/data"):
            return SimpleNamespace(content=b'<job><phase>COMPLETED</phase><result id="parquet" href="data"/></job>')
        index = int(url.split("/")[-2])
        file_gets.append(index)
        query = queries[index-1]
        if "MIN(source_id)" in query:
            return Body(dict(n=[12000], min_id=[start], max_id=[end]))
        if "verified_n" in query:
            return Body(dict(verified_n=[12000]))
        previous = int(re.search(r"source_id>(-?\d+)", query)[1])
        if "TOP" not in query and previous == -1:
            return Body()
        first = max(start, previous+1)
        assert "TOP 5000" in query or end-first < 5000
        return Body({"source_id": range(first, min(first+5000, end+1))})

    def pause():
        if path.exists() and len(json.loads(path.read_bytes())["pages"]) == 1:
            raise Cancelled()

    client.request = handle
    client.before_request = pause
    with pytest.raises(Cancelled):
        download_region_table(client, TABLE, REGION)
    assert file_gets == [1, 2, 2, 3]
    partial = json.loads(path.read_bytes())
    assert partial["position_page_rows"] == 5000
    assert partial["page_reductions"][0]["task"] == "GCRP-000002"
    assert partial["pages"][0]["rows"] == 5000
    client.before_request = None
    final = download_region_table(client, TABLE, REGION)
    assert final["rows"] == 12000
    ids = [i for page in final["pages"] for i in pq.read_table(page["path"])["source_id"].to_pylist()]
    assert ids == list(range(start, end+1))
    assert file_gets == [1, 2, 2, 3, 4, 5, 6]
    assert len(queries) == len(set(queries)) == 6
    assert "verified_n" in queries[-1]
    assert download_region_table(client, TABLE, REGION) == final and len(file_gets) == 7


@pytest.mark.parametrize("error", [Cancelled(), requests.Timeout(), ArchiveHTTPError(403, "/"),
                                    ArchiveHTTPError(429, "/"), IncompleteResult("count")])
def test_query_failure_must_not_trigger_smaller_queries(client, tmp_path, error):
    calls = []

    def query(q, **kwargs):
        calls.append(q)
        if "COUNT" in q:
            return dict(n=[26000], min_id=[1], max_id=[26000])
        raise error
    client.query = query
    with pytest.raises(type(error)):
        download_region_table(client, TABLE, REGION)
    record = json.loads(region_manifest_path(tmp_path, TABLE, REGION).read_bytes())
    assert "page_reductions" not in record and len(calls) == 2


def test_product_split_resume_preserves_exact_id_verification(client, tmp_path):
    pages = []
    def query(q, **kw):
        size = kw["expected_rows"]
        pages.append(size)
        if size == 10000:
            raise SplitPage("GCRP-000001")
        if len(pages) == 2:
            raise Cancelled()
        first = 1 if len(pages) == 3 else 5001
        table = pa.table(dict(source_id=range(first, first+size)))
        path = tmp_path / f"part-{first}.parquet"
        pq.write_table(table, path)
        from gcrp.archive import ArrowResult
        result = ArrowResult(table)
        result.meta.update(gcrp_raw_path=str(path), gcrp_remote_job_url="result")
        return result
    client.query = query
    ids = range(1,10001)
    with pytest.raises(Cancelled):
        download_ids_table(client, "all_source_flags", ids)
    saved = download_ids_table(client, "all_source_flags", ids)
    assert pages == [10000, 5000, 5000, 5000]
    assert saved["rows"] == 10000
    assert all(p["verification"] == "exact_source_ids" for p in saved["pages"])


def test_win32_replace_retries_only_temporary_sharing_errors(tmp_path, monkeypatch):
    old = tmp_path/"saved"
    old.write_bytes(b"old")
    new = tmp_path/"new"
    new.write_bytes(b"checked")
    original = Path.replace
    calls = []

    def busy(path, dest):
        calls.append(dest)
        if len(calls) < 3:
            assert dest.read_bytes() == b"old"
            exc = PermissionError()
            exc.winerror = 32
            raise exc
        return original(path,dest)
    monkeypatch.setattr(Path,"replace",busy)
    monkeypatch.setattr("gcrp.storage.time.sleep",lambda t:None)
    replace_file(new,old)
    assert old.read_bytes() == b"checked" and len(calls) == 3
    with pytest.raises(FileNotFoundError):
        replace_file(new,old)
    assert len(calls) == 4


def test_retry_cannot_look_like_a_manual_stop(tmp_path):
    run = dict(state="interrupted",folder=str(tmp_path),config={})
    retry = research_progress(tmp_path, run, dict(state="queued",retry_at="2030-01-02T03:04:05"))
    assert retry.phases[0] == "retry" and "автоматически" in retry.action
    assert research_progress(tmp_path,run,dict(state="running")).phases[0] == "running"
    assert research_progress(tmp_path,run,dict(state="cancelled")).phases[0] == "stopped"
    assert research_progress(tmp_path,run,dict(state="interrupted")).phases[0] == "interrupted"


def test_failed_checkpoint_is_resumable_and_does_not_expose_user_data(client, monkeypatch, tmp_path):
    research = Research(client.store)
    queue = Queue(research)
    with client.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('cl','secret','candidate',10,0)")
    run = research.create("cl",REGION,products=[])
    job = queue.enqueue(run["id"])
    def fail(identity,archive):
        task = client.store.task("tap","test",{"adql":"secret","token":"secret"})
        client.record_failure(task["id"], "download",ArchiveHTTPError(403,"/secret"))
        exc = PermissionError("secret", "secret", "secret")
        exc.winerror = 32
        raise exc
    monkeypatch.setattr(research, "ingest", fail)
    assert queue.work_one(client.settings)
    state = research.get(run["id"])
    assert state["state"] == "interrupted" and queue.get(job)["state"] == "interrupted"
    info = report_for(client.store,queue.get(job),state)
    assert info["winerror"] == 32 and "Windows" in explain(info)
    assert info["request"]["status_code"] == 403
    assert "secret" not in json.dumps(info) and str(tmp_path) not in json.dumps(info)
