from dataclasses import replace
import json
from pathlib import Path

import pytest
import requests

from gcrp.archive import Archive, ArchiveError, ArchiveHTTPError, ArchiveJobError, Cancelled, IncompleteResult, process_planned_tap_resubmission
from gcrp.config import Settings
from gcrp.storage import Store, digest_file
from gcrp.tap_attempts import prepare_tap_resubmission


def votable(status="OK", trailing=""):
    return f'''<?xml version="1.0"?>
    <VOTABLE xmlns="http://www.ivoa.net/xml/VOTable/v1.3" version="1.3">
     <RESOURCE type="results"><INFO name="QUERY_STATUS" value="{status}"/>
      <TABLE><FIELD name="source_id" datatype="long"/>
       <DATA><TABLEDATA><TR><TD>5853498713190525696</TD></TR></TABLEDATA></DATA>
      </TABLE>{trailing}</RESOURCE></VOTABLE>'''


def test_trailing_overflow_is_rejected(tmp_path):
    p=tmp_path/"result.vot"
    p.write_text(votable(trailing='<INFO name="QUERY_STATUS" value="OVERFLOW"/>'))
    with pytest.raises(IncompleteResult):Archive.validate_votable(p)


def test_error_and_missing_status_are_rejected(tmp_path):
    p=tmp_path/"result.vot"
    p.write_text(votable("ERROR"))
    with pytest.raises(ArchiveError):Archive.validate_votable(p)
    p.write_text(votable().replace('<INFO name="QUERY_STATUS" value="OK"/>',''))
    with pytest.raises(IncompleteResult):Archive.validate_votable(p)


def test_offline_cache_preserves_64_bit_id(tmp_path,monkeypatch):
    import hashlib
    store=Store(tmp_path); archive=Archive(Settings(tmp_path),store)
    query="SELECT source_id FROM gaiadr4.gaia_source"
    key=hashlib.sha256((archive.settings.tap_url+'\n'+query+'\nNone').encode()).hexdigest()
    p=tmp_path/'raw'/'tap'/(key+'.vot');p.parent.mkdir(parents=True);p.write_text(votable())
    task=store.task('tap',key,{'adql':query});store.update_task(task['id'],'complete',result_path=str(p))
    monkeypatch.setattr(archive,'request',lambda *a,**k:pytest.fail('Offline cache used network'))
    result=archive.query(query)
    assert int(result['source_id'][0])==5853498713190525696


def test_token_never_in_repr_and_proxy_not_inherited(tmp_path):
    settings=Settings(tmp_path,token='private-example-value')
    assert 'private-example-value' not in repr(settings)
    archive=Archive(settings,Store(tmp_path))
    assert archive.session.trust_env is False
    assert archive.session.headers['Authorization']=='Token private-example-value'


@pytest.mark.parametrize('url',['https://other.example/result','http://gaia.aip.de/result'])
def test_credentials_not_sent_to_unsafe_url(tmp_path,url):
    archive=Archive(Settings(tmp_path,token='secret'),Store(tmp_path))
    with pytest.raises(ArchiveError):archive.request('GET',url)


def test_uncertain_submission_is_not_retried(tmp_path,monkeypatch):
    archive=Archive(Settings(tmp_path,poll_interval=0),Store(tmp_path)); calls=[]
    def request(*args,**kw):
        calls.append(args)
        raise requests.ReadTimeout('ambiguous submission')
    monkeypatch.setattr(archive,'request',request)
    with pytest.raises(requests.ReadTimeout):archive.query('SELECT source_id FROM gaiadr4.gaia_source')
    with pytest.raises(requests.ReadTimeout):archive.query('SELECT source_id FROM gaiadr4.gaia_source')
    assert [method for method,url in calls].count('POST')==1
    assert calls[-1][0]=='GET'


def test_gateway_error_recovers_a_late_runid_without_duplicate_post(tmp_path,monkeypatch):
    store=Store(tmp_path)
    archive=Archive(Settings(tmp_path,poll_interval=0),store)
    calls=[]
    def request(method,url,**kwargs):
        calls.append(method)
        if method=="POST":
            raise ArchiveHTTPError(503,"/tap/async")
        task=store.list_tasks()[0]
        found=f'<jobref xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="late"><runId>GCRP-{task["id"]}</runId></jobref>'
        body=f'<jobs>{found if calls.count("GET")>1 else ""}</jobs>'
        return type("Response",(),{"content":body.encode()})()
    monkeypatch.setattr(archive,"request",request)
    monkeypatch.setattr(archive,"wait",lambda *a: None)
    monkeypatch.setattr(archive,"result_url",lambda *a: "https://gaia.aip.de/result")
    monkeypatch.setattr(archive,"download",lambda url,path: (path.parent.mkdir(parents=True,exist_ok=True),path.write_text(votable())))
    assert len(archive.query('SELECT source_id FROM gaiadr4.gaia_source'))==1
    [task]=store.list_tasks()
    assert task["remote_job_id"]=="late" and task["state"]=="complete"
    assert calls==["POST","GET","GET"]
    assert json.loads(task["detail_json"])["last_archive_error"]["status_code"]==503


def test_failed_phase_start_checks_saved_job_before_sending_again(tmp_path,monkeypatch):
    store=Store(tmp_path)
    archive=Archive(Settings(tmp_path,poll_interval=0),store)
    task=store.task("tap","fixture",{})
    url="https://gaia.aip.de/tap/async/saved"
    store.update_task(task["id"],"submitted",remote_url=url)
    phases=iter(["PENDING",requests.ReadTimeout(),"QUEUED","COMPLETED"])
    sent=[]
    def phase(job_url):
        assert job_url==url
        state=next(phases)
        if isinstance(state,Exception):raise state
        return state
    def start(method,target,**kwargs):
        sent.append((method,target))
        raise ArchiveHTTPError(503,"/tap/async/saved/phase")
    monkeypatch.setattr(archive,"phase",phase)
    monkeypatch.setattr(archive,"request",start)
    archive.wait(url,task["id"])
    assert sent==[("POST",url+"/phase")]
    saved=store.get_task(task["id"])
    assert saved["state"]=="completed" and saved["remote_job_id"]=="saved"


def test_truncated_transfer_retries_without_promoting_incomplete_file(tmp_path,monkeypatch):
    archive=Archive(Settings(tmp_path,poll_interval=0),Store(tmp_path))
    target=tmp_path/"result.parquet"
    bodies=iter([b"cut",b"complete"])
    closed=[]
    class Response:
        status_code=200
        headers={"Content-Length":"8"}
        def __enter__(self): return self
        def __exit__(self,*args): closed.append(True)
        def iter_content(self,size):
            assert not target.exists()
            yield next(bodies)
    monkeypatch.setattr(archive,"request",lambda *args,**kwargs: Response())
    assert archive.download("https://gaia.aip.de/result",target)==target
    assert target.read_bytes()==b"complete"
    assert closed==[True,True]


def test_missing_uploaded_table_is_not_resubmitted_on_resume(tmp_path,monkeypatch):
    store=Store(tmp_path)
    archive=Archive(Settings(tmp_path),store)
    url="https://gaia.aip.de/tap/async/saved"
    requests_sent=[]
    class Accepted:
        headers={"Location":url}
    class Failed:
        content=b'<job><phase>ERROR</phase><errorSummary>relation "tap_upload.gcrp_ids" does not exist</errorSummary></job>'
    def request(method,target,**kwargs):
        requests_sent.append(method)
        return Accepted() if method=="POST" else Failed()
    monkeypatch.setattr(archive,"request",request)
    query='SELECT source_id FROM gaiadr4.gaia_source'
    for _ in range(2):
        with pytest.raises(ArchiveJobError,match="upload_missing"):
            archive.query(query)
    assert requests_sent==["POST","GET"]
    [task]=store.list_tasks()
    assert json.loads(task["detail_json"])["last_archive_error"]["reason"]=="upload_missing"


def test_cancellation_before_post_distinguishes_unsent_and_unregistered_requests(tmp_path, monkeypatch):
    store = Store(tmp_path)
    cancelled = True

    def check():
        if cancelled or store.list_tasks(state="submitting"):
            raise Cancelled()

    archive = Archive(Settings(tmp_path), store, before_request=check)
    monkeypatch.setattr(archive.session, "request", lambda *a, **k: pytest.fail("Unexpected archive traffic"))
    with pytest.raises(Cancelled):
        archive.query("SELECT source_id FROM gaiadr4.gaia_source")
    assert not store.list_tasks()
    cancelled = False
    with pytest.raises(Cancelled):
        archive.query("SELECT source_id FROM gaiadr4.gaia_source")
    [task] = store.list_tasks()
    assert task["state"] == "planned" and task["remote_url"] is None


def test_cancellation_after_post_keeps_the_remote_id(tmp_path, monkeypatch):
    store = Store(tmp_path)
    archive = Archive(Settings(tmp_path), store)
    remote = "https://gaia.aip.de/tap/async/accepted"

    def request(method, url, **kwargs):
        assert method == "POST"
        return type("Response", (), {"headers": {"Location": remote}})()

    def stop_wait(*args):
        raise Cancelled()

    monkeypatch.setattr(archive, "request", request)
    monkeypatch.setattr(archive, "wait", stop_wait)
    with pytest.raises(Cancelled):
        archive.query("SELECT source_id FROM gaiadr4.gaia_source")
    [task] = store.list_tasks()
    assert task["state"] == "submitted" and task["remote_job_id"] == "accepted"


def test_user_resubmission_is_durable_and_normal_query_reuses_its_cache(tmp_path, monkeypatch):
    store = Store(tmp_path)
    settings = Settings(tmp_path, token="secret-fixture",poll_interval=0)
    archive = Archive(settings, store)
    query = "SELECT source_id FROM TAP_UPLOAD.usersample"
    upload = tmp_path / "sample.vot"
    upload.write_text(votable())
    posts = []

    def request(self, method, url, **kwargs):
        if method == "GET":
            raise requests.ReadTimeout()
        posts.append((kwargs["data"], kwargs["files"]["usersample"][1].read()))
        if len(posts) == 1:
            raise requests.ReadTimeout()
        return type("Response", (), {"headers": {"Location": "https://gaia.aip.de/tap/async/new"}})()

    def download(self, url, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(votable())
        return path

    monkeypatch.setattr(Archive, "request", request)
    monkeypatch.setattr(Archive, "wait", lambda *args: None)
    monkeypatch.setattr(Archive, "result_url", lambda *args: "https://gaia.aip.de/result")
    monkeypatch.setattr(Archive, "download", download)
    with pytest.raises(requests.ReadTimeout):
        archive.query(query, queue="30s", maxrec=3, uploads={"usersample": upload})
    with store.connection() as db:
        original = dict(db.execute("SELECT * FROM tasks").fetchone())
    replacement = prepare_tap_resubmission(store, original["id"])
    assert replacement["state"] == "planned"
    assert replacement["id"] != original["id"]
    assert prepare_tap_resubmission(store, original["id"])["id"] == replacement["id"]
    assert len(posts) == 1
    assert process_planned_tap_resubmission(settings, store)
    assert not process_planned_tap_resubmission(settings, store)
    assert len(posts) == 2
    old_payload, old_data = posts[0]
    new_payload, new_data = posts[1]
    assert old_data == new_data == upload.read_bytes()
    assert new_payload.pop("RUNID") != old_payload.pop("RUNID")
    assert new_payload == old_payload
    result = archive.query(query, queue="30s", maxrec=3, uploads={"usersample": upload})
    assert len(posts) == 2
    assert len(result) == 1
    assert result.meta["gcrp_remote_job_url"].endswith("/new")
    with store.connection() as db:
        recorded_original = dict(db.execute("SELECT * FROM tasks WHERE id=?", (original["id"],)).fetchone())
        recorded_replacement = dict(db.execute("SELECT * FROM tasks WHERE id=?", (replacement["id"],)).fetchone())
        dataset = dict(db.execute("SELECT * FROM datasets").fetchone())
    assert recorded_original == original
    assert recorded_replacement["state"] == "complete"
    provenance = json.loads(dataset["metadata_json"])
    assert provenance["retry_of"] == original["id"]
    assert provenance["task_id"] == replacement["id"]
    assert "secret-fixture" not in json.dumps([recorded_original, recorded_replacement, dataset])


def test_worker_rejects_modified_saved_upload_before_resubmitting(tmp_path, monkeypatch):
    store = Store(tmp_path)
    upload = tmp_path / "sample.vot"
    upload.write_text(votable())
    task = store.task("tap", "fixture", {"adql": "SELECT source_id FROM TAP_UPLOAD.ids",
                       "uploads": {"ids": {"path": str(upload), "sha256": digest_file(upload)}}})
    store.update_task(task["id"], "submission_uncertain")
    replacement = prepare_tap_resubmission(store, task["id"])
    upload.write_text("Changed after the original task was recorded")
    monkeypatch.setattr(Archive, "request", lambda *args, **kwargs: pytest.fail("Modified upload sent to archive"))
    assert process_planned_tap_resubmission(Settings(tmp_path), store)
    assert not process_planned_tap_resubmission(Settings(tmp_path), store)
    with store.connection() as db:
        detail = json.loads(db.execute("SELECT detail_json FROM tasks WHERE id=?", (replacement["id"],)).fetchone()[0])
    assert detail["manual_worker_error"]["type"] == "ValueError"


def test_confirmed_terminal_error_gets_distinct_resumable_attempt(tmp_path,monkeypatch):
    archive=Archive(Settings(tmp_path),Store(tmp_path));submitted=[]
    class Response:
        headers={'Location':'https://gaia.aip.de/tap/async/attempt'}
    def request(method,url,**kwargs):
        if method=='POST':submitted.append(kwargs['data']['RUNID'])
        return Response()
    monkeypatch.setattr(archive,'request',request)
    def wait(url,identity):
        if len(submitted)==1:
            archive.store.update_task(identity,'error')
            raise ArchiveError('Remote job entered ERROR')
    monkeypatch.setattr(archive,'wait',wait)
    monkeypatch.setattr(archive,'result_url',lambda *args:'https://gaia.aip.de/result')
    def download(url,path):
        path.parent.mkdir(parents=True,exist_ok=True);path.write_text(votable());return path
    monkeypatch.setattr(archive,'download',download)
    with pytest.raises(ArchiveError):archive.query('SELECT source_id FROM gaiadr4.gaia_source')
    assert len(archive.query('SELECT source_id FROM gaiadr4.gaia_source'))==1
    assert len(set(submitted))==2
    with archive.store.connection() as db:
        states=[r[0] for r in db.execute('SELECT state FROM tasks')]
    assert sorted(states)==['complete','error']
    archive.query('SELECT source_id FROM gaiadr4.gaia_source')
    assert len(submitted)==2


def test_uses_advertised_votable_link_in_job_document(tmp_path,monkeypatch):
    archive=Archive(Settings(tmp_path),Store(tmp_path))
    class Response:
        content=b'''<uws:job xmlns:uws="http://www.ivoa.net/xml/UWS/v1.0" xmlns:xlink="http://www.w3.org/1999/xlink">
        <uws:results><uws:result id="result" xlink:href="results/result"/>
        <uws:result id="votable" xlink:href="results/votable"/></uws:results></uws:job>'''
    visited=[]
    def request(method,url):visited.append(url);return Response()
    monkeypatch.setattr(archive,'request',request)
    assert archive.result_url('https://gaia.aip.de/tap/async/test')=='https://gaia.aip.de/tap/async/test/results/votable'
    assert visited==['https://gaia.aip.de/tap/async/test']


def test_parquet_cannot_skip_completeness_check(tmp_path):
    archive=Archive(Settings(tmp_path),Store(tmp_path))
    with pytest.raises(ValueError,match='row count'):
        archive.query('SELECT * FROM gaiadr4.gaia_source',format='parquet')


def test_parquet_offline_cache_preserves_id_and_rejects_wrong_count(tmp_path,monkeypatch):
    import hashlib
    from astropy.table import Table
    archive=Archive(Settings(tmp_path),Store(tmp_path))
    query='SELECT source_id FROM gaiadr4.gaia_source'
    key=hashlib.sha256((archive.settings.tap_url+'\n'+query+'\n2\nparquet:1').encode()).hexdigest()
    p=tmp_path/'raw'/'tap'/(key+'.parquet');p.parent.mkdir(parents=True)
    Table({'source_id':[5853498713190525696]}).write(p,format='parquet')
    task=archive.store.task('tap',key,{});archive.store.update_task(task['id'],'complete')
    monkeypatch.setattr(archive,'request',lambda *a,**k:pytest.fail('Offline cache used network'))
    result=archive.query(query,maxrec=2,format='parquet',expected_rows=1)
    assert int(result['source_id'][0])==5853498713190525696


def test_native_arrow_handles_nullable_string_and_mismatched_count(tmp_path,monkeypatch):
    import hashlib
    import pyarrow as pa
    import pyarrow.parquet as pq
    archive=Archive(Settings(tmp_path),Store(tmp_path));query='SELECT source_id,name FROM gaiadr4.gaia_source'
    key=hashlib.sha256((archive.settings.tap_url+'\n'+query+'\nNone\nparquet:2').encode()).hexdigest()
    p=tmp_path/'raw'/'tap'/(key+'.parquet');p.parent.mkdir(parents=True)
    pq.write_table(pa.table({'source_id':pa.array([5853498713190525696,None],type=pa.int64()),'name':['a',None]}),p)
    result=archive.query(query,format='parquet',expected_rows=2)
    assert result['source_id']==[5853498713190525696,None] and result['name']==['a',None]
    p.unlink()
    pq.write_table(pa.table({'source_id':[1],'name':['a']}),p)
    with pytest.raises(IncompleteResult):archive.query(query,format='parquet',expected_rows=2)

