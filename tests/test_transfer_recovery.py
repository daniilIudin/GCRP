from types import SimpleNamespace
import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import requests

from gcrp.archive import Archive, ArchiveError, ArchiveHTTPError, Cancelled
from gcrp.config import Settings
from gcrp.storage import Store
from gcrp.transfer import download_once, TransferInterrupted

URL="https://gaia.aip.de/file?secret=do-not-save"
TAG='"item-1"'


class Response:
    def __init__(self,data,code=200,etag=TAG,length=None,span=None,stop=None):
        self.data=data
        self.status_code=code
        self.headers={"ETag":etag,"Content-Length":str(length if length is not None else len(data))}
        if span:self.headers["Content-Range"]=span
        self.stop=stop

    def __enter__(self):return self
    def __exit__(self,*exc):pass

    def iter_content(self,size):
        yield self.data
        if self.stop:raise self.stop


@pytest.fixture
def client(tmp_path):
    return Archive(Settings(tmp_path,poll_interval=0),Store(tmp_path))


def responses(client,*steps):
    requests_sent=[]
    iterator=iter(steps)
    def get(method,url,**kw):
        assert method=="GET"
        requests_sent.append(kw["headers"])
        obj=next(iterator)
        if isinstance(obj,Exception):raise obj
        return obj
    client.request=get
    return requests_sent


def test_reopen_validated_checkpoint(tmp_path,client):
    dest=tmp_path/"file"
    dest.write_bytes(b"previous")
    responses(client,Response(b"abc",length=6,stop=Cancelled()))
    with pytest.raises(Cancelled):client.download(URL,dest)
    assert dest.read_bytes()==b"previous"
    meta=(tmp_path/"file.part.json").read_text()
    assert "do-not-save" not in meta and json.loads(meta)["size"]==3
    with (tmp_path/"file.part").open("ab") as f:f.write(b"uncommitted")
    restarted=Archive(client.settings,client.store)
    sent=responses(restarted,Response(b"def",206,span="bytes 3-5/6"))
    assert restarted.download(URL,dest).read_bytes()==b"abcdef"
    assert sent==[{"Accept-Encoding":"identity","Range":"bytes=3-","If-Range":TAG}]
    assert not list(tmp_path.glob("file.part*"))


@pytest.mark.parametrize("second",[
    Response(b"def",206,span="bytes 3-5/6",etag='"changed"'),
    Response(b"def",206,span="bytes 1-3/6"),
    Response(b"def",206,span="bytes 3-5/7"),
    ArchiveHTTPError(416,"/file")
])
def test_rejected_range_restarts_and_never_splices(client,tmp_path,second):
    sent=responses(client,Response(b"abc",length=6,stop=requests.exceptions.ChunkedEncodingError()),
                   second,Response(b"new"))
    assert client.download(URL,tmp_path/"body").read_bytes()==b"new"
    assert ["Range" in r for r in sent]==[False,True,False]


@pytest.mark.parametrize("reason",["weak","corrupt","other_url","compressed"])
def test_untrusted_prefix_never_reused(client,tmp_path,reason):
    dest=tmp_path/"file"
    broken=Response(b"abc",length=6,etag=('W/'+TAG if reason=="weak" else TAG),stop=Cancelled())
    if reason=="compressed":broken.headers["Content-Encoding"]="gzip"
    sent=responses(client,broken,Response(b"123456"))
    with pytest.raises(Cancelled):client.download(URL,dest)
    if reason=="corrupt":(tmp_path/"file.part").write_bytes(b"xyz")
    client.download(URL+"2" if reason=="other_url" else URL,dest)
    assert all("Range" not in h for h in sent)
    assert dest.read_bytes()==b"123456"


def test_ignored_range_truncates_and_auth_error_not_retried(client,tmp_path):
    sent=responses(client,Response(b"abc",length=6),Response(b"replacement"),ArchiveHTTPError(403,"/file"))
    path=client.download(URL,tmp_path/"data")
    assert "Range" in sent[1]
    with pytest.raises(ArchiveHTTPError):client.download(URL,path)
    assert path.read_bytes()==b"replacement" and len(sent)==3


@pytest.mark.parametrize("body",[Response(b""),Response(b"x",206,span="bytes 0-0/1"),Response(b"large",length=3)])
def test_reject_invalid_response(tmp_path,client,body):
    responses(client,body)
    dest=tmp_path/"output"
    with pytest.raises(TransferInterrupted):download_once(client,URL,dest)
    assert not dest.exists()


def test_result_metadata_retries_safe_get_and_orphan_never_resubmits(client,monkeypatch):
    task=client.store.task("tap","key",{})
    client.store.update_task(task["id"],"submitting")
    replies=iter([b"<jobs/>"]*3+[b"<broken",b'<results><result id="parquet" href="saved"/></results>'])
    def request(method,*a,**kwargs):
        assert method=="GET"
        return SimpleNamespace(content=next(replies))
    monkeypatch.setattr(client,"request",request)
    with pytest.raises(ArchiveError,match="Cannot uniquely"):
        client.recover_tap_job(task["id"])
    assert client.store.get_task(task["id"])["state"]=="submission_uncertain"
    assert client.result_url("https://gaia.aip.de/tap/async/test","parquet").endswith("/test/saved")


def test_confirmed_download_retry_preserves_job_and_registered_input(tmp_path,client,monkeypatch):
    original=tmp_path/"original"
    pq.write_table(pa.table({"source_id":[5853498713190525697]}),original)
    blob=original.read_bytes()
    submits=[]
    def mock_get(method,url,**kw):
        if method=="POST":
            submits.append(url)
            return SimpleNamespace(headers={"Location":"saved"})
        if url.endswith("/saved"):
            return SimpleNamespace(content=b'<job><phase>COMPLETED</phase><result id="parquet" href="data"/></job>')
        return Response(blob[:16],length=len(blob),stop=requests.exceptions.ChunkedEncodingError())
    monkeypatch.setattr(client,"request",mock_get)
    query=lambda:client.query("SELECT source_id FROM gaiadr4.gaia_source",format="parquet",expected_rows=1)
    with pytest.raises(requests.exceptions.ChunkedEncodingError):query()
    [record]=client.store.list_tasks()
    assert record["state"]=="completed" and record["remote_job_id"]=="saved"
    def resume(method,url,**kw):
        assert method=="GET"
        if url.endswith("/saved"):return mock_get(method,url,**kw)
        return Response(blob)
    monkeypatch.setattr(client,"request",resume)
    table=query()
    assert len(submits)==1 and table["source_id"]==[5853498713190525697]
    from pathlib import Path
    dest=Path(table.meta["gcrp_raw_path"])
    dest.write_bytes(b"broken")
    other=tmp_path/"other"
    pq.write_table(pa.table({"source_id":[1]}),other)
    blob=other.read_bytes()
    with pytest.raises(ValueError,match="differs from registered"):query()
    assert dest.read_bytes()==b"broken"
    blob=original.read_bytes()
    assert query()["source_id"]==[5853498713190525697]
    assert len(client.store.list_tasks())==1 and dest.read_bytes()==blob
