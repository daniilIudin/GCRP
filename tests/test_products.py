from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from gcrp.archive import Archive, ArchiveError
from gcrp.config import Settings
from gcrp.products import data_delivery, recover_delivery_job
from gcrp.storage import Store


@pytest.mark.parametrize('count',[0,1001])
def test_delivery_cannot_truncate_source_list_to_service_limit(tmp_path,count):
    archive=Archive(Settings(tmp_path),Store(tmp_path))
    with pytest.raises(ValueError,match='1000'):
        data_delivery(archive,'https://gaia.aip.de/tap/async/test','epoch_astrometry',count)


def test_delivery_does_not_use_unrelated_tap_job(tmp_path):
    archive=Archive(Settings(tmp_path),Store(tmp_path))
    with pytest.raises(ValueError,match='AIP TAP'):
        data_delivery(archive,'https://other.example/tap/async/test','epoch_astrometry',1)


@pytest.mark.parametrize("shared_input", [False, True])
def test_legacy_delivery_recovery_requires_one_local_submission(tmp_path, monkeypatch, shared_input):
    archive = Archive(Settings(tmp_path), Store(tmp_path))
    tap_url = archive.settings.tap_url + "/async/input-1"
    product = "xp_epoch_spectrum"
    input_detail = {"input_job": tap_url, "product": product, "source_count": 1}
    task = archive.store.task("data_delivery", "first", input_detail)
    archive.store.update_task(task["id"], "submission_uncertain")
    if shared_input:
        second = archive.store.task("data_delivery", "second", {**input_detail, "product": "epoch_astrometry"})
        archive.store.update_task(second["id"], "submission_uncertain")
    now = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
    collection = archive.settings.delivery_url
    job_url = collection + "/matching-job"

    def request(method, url):
        assert method == "GET"
        if url == collection:
            xml = (f'<jobs xmlns:xlink="http://www.w3.org/1999/xlink">'
                   f'<jobref xlink:href="{job_url}"><creationTime>{now}</creationTime></jobref></jobs>')
        else:
            assert url == job_url
            xml = '<job><parameters><parameter id="job_id">input-1</parameter></parameters></job>'
        return SimpleNamespace(content=xml.encode())

    monkeypatch.setattr(archive, "request", request)
    if shared_input:
        with pytest.raises(ArchiveError, match="Could not uniquely recover"):
            recover_delivery_job(archive, task, tap_url, product)
    else:
        assert recover_delivery_job(archive, task, tap_url, product) == job_url
        updated = archive.store.task("data_delivery", "first", input_detail)
        assert updated["state"] == "recovered"
        assert updated["remote_url"] == job_url


def test_delivery_recovery_uses_explicit_echoed_runid_with_shared_input(tmp_path, monkeypatch):
    archive = Archive(Settings(tmp_path), Store(tmp_path))
    tap_url = archive.settings.tap_url + "/async/input-1"
    product = "xp_epoch_spectrum"
    task = archive.store.task("data_delivery", "first", {"input_job": tap_url, "product": product, "run_id": "requested"})
    second = archive.store.task("data_delivery", "second", {"input_job": tap_url, "product": "epoch_astrometry", "run_id": "other"})
    for item in (task, second):
        archive.store.update_task(item["id"], "submission_uncertain")
    collection = archive.settings.delivery_url
    job_url = collection + "/matching-job"

    def request(method, url):
        assert method == "GET"
        if url == collection:
            xml = (f'<jobs xmlns:xlink="http://www.w3.org/1999/xlink">'
                   f'<jobref xlink:href="{collection}/other-job"><runId>other</runId></jobref>'
                   f'<jobref xlink:href="{job_url}"><runId>requested</runId></jobref></jobs>')
        else:
            assert url == job_url
            xml = '<job><runId>requested</runId><parameters><parameter id="job_id">input-1</parameter></parameters></job>'
        return SimpleNamespace(content=xml.encode())

    monkeypatch.setattr(archive, "request", request)
    assert recover_delivery_job(archive, task, tap_url, product) == job_url


def test_delivery_rejects_invalid_file_before_promotion(tmp_path,monkeypatch):
    import pyarrow as pa
    import pyarrow.parquet as pq
    archive=Archive(Settings(tmp_path),Store(tmp_path))
    tap=archive.settings.tap_url+"/async/original"
    sent=[]
    def submit(*args,**kwargs):
        sent.append(1)
        return SimpleNamespace(headers={"Location":"saved-dds"})
    monkeypatch.setattr(archive,"request",submit)
    monkeypatch.setattr(archive,"wait",lambda *args: None)
    monkeypatch.setattr(archive,"result_links",lambda url:{"parquet":"file"})
    monkeypatch.setattr(archive,"download",lambda url,path:(path.parent.mkdir(parents=True,exist_ok=True),path.write_bytes(b"broken")))
    with pytest.raises(ArchiveError,match="unrecognized"):
        data_delivery(archive,tap,"epoch_astrometry",1)
    assert not list(tmp_path.rglob("*.product"))
    monkeypatch.setattr(archive,"download",lambda url,path:pq.write_table(pa.table({"source_id":[1,1]}),path))
    assert data_delivery(archive,tap,"epoch_astrometry",1)["rows"]==2
    assert data_delivery(archive,tap,"epoch_astrometry",1)["cached"]
    assert sent==[1]
