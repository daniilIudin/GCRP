import json
from pathlib import Path
from types import SimpleNamespace

from astropy.table import Table
import pytest

from gcrp.archive import IncompleteResult
from gcrp.geometry import Region
from gcrp.research import Research, download_research_deliveries, normalize_delivery_source_ids
from gcrp.storage import Store, digest_file


def test_delivery_scope_preserves_large_source_ids_as_strings():
    assert normalize_delivery_source_ids(None) is None
    assert normalize_delivery_source_ids("5853498713190525697\n12, 12; 3") == ["3", "12", "5853498713190525697"]
    for bad in ("", "-12", "0", "1e18", "9223372036854775808", "1.0", [True], 1):
        with pytest.raises(ValueError, match="Gaia source_id"):
            normalize_delivery_source_ids(bad)


def mocked_archive(calls, batch_size=100, source_result=None):
    def query(sql, **kwargs):
        calls.append(sql)
        requested = [int(value) for value in sql.split(" IN (")[1].rstrip(")").split(",")]
        if sql.startswith("SELECT COUNT("):
            return Table({"n":[len(requested)]})
        return Table({"source_id":requested if source_result is None else source_result},
                     meta={"gcrp_remote_job_url":"saved-tap-job"})

    return SimpleNamespace(settings=SimpleNamespace(delivery_transfer_batch=batch_size,delivery_batch=1000), query=query)


def test_dds_uses_only_selected_ids_and_reuses_verified_flags_count(tmp_path, monkeypatch):
    native = 5853498713190525697
    raw = tmp_path / "flags.parquet"
    Table({"source_id":[3, 4, native]}).write(raw)
    datasets = {"delivery":{}, "products":{"all_source_flags":{"status":"complete", "rows":3,
        "pages":[{"path":str(raw), "sha256":digest_file(raw)}]}}}
    calls = []
    archive = mocked_archive(calls)
    monkeypatch.setattr("gcrp.products.data_delivery", lambda a, job, kind, n: {"rows":n})
    download_research_deliveries(archive, [3, 4, native], ["epoch_astrometry"], ["3", str(native)], datasets, lambda: None)
    assert len(calls) == 1
    assert calls[0].endswith(f"IN (3,{native})")
    assert datasets["delivery_scope"]["source_ids"] == ["3", str(native)]
    result = datasets["delivery"]["epoch_astrometry:0"]
    assert result["input_source_ids"] == ["3", str(native)]
    assert result["expected_count_source"] == "verified_local_flag_snapshot"
    download_research_deliveries(archive, [3, 4, native], ["epoch_astrometry"], ["3", str(native)], datasets, lambda: None)
    assert len(calls) == 1


def test_legacy_all_area_batches_keep_offset_and_old_results(monkeypatch):
    calls = []
    archive = mocked_archive(calls, batch_size=1000)
    datasets = {"delivery":{"epoch_astrometry:0":{"rows":100}}, "products":{}}
    monkeypatch.setattr("gcrp.products.data_delivery", lambda a, job, kind, n: {"rows":n})
    download_research_deliveries(archive, list(range(1, 104)), ["epoch_astrometry"], None, datasets, lambda: None)
    assert len(calls) == 2 and all(sql.endswith("IN (101,102,103)") for sql in calls)
    assert datasets["delivery_scope"]["selection"] == "all_area"
    assert datasets["delivery"]["epoch_astrometry:0"] == {"rows":100}
    assert datasets["delivery"]["epoch_astrometry:100"]["rows"] == 3


def test_unexpected_dds_source_id_stops_before_submission(monkeypatch):
    archive = mocked_archive([], source_result=[3, 3])
    monkeypatch.setattr("gcrp.products.data_delivery", lambda *unused: pytest.fail("Invalid input submitted to DDS"))
    with pytest.raises(IncompleteResult, match="source_id"):
        download_research_deliveries(archive, [3, 4], ["epoch_astrometry"], None,
                                    {"delivery":{}, "products":{}}, lambda: None)


def test_all_area_dds_waits_for_its_complete_positional_scope(tmp_path, monkeypatch):
    research = Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")
    run = research.create("c", Region(10, 0, 1), products=[], delivery=["epoch_astrometry"],
                          positional=["gaia_source", "crowded_field_source"], associations=False)
    datasets_path = Path(run["folder"]) / "datasets.json"
    observed = []
    fail_crowded_field = True

    def download_region(archive, table, region):
        if table == "crowded_field_source" and fail_crowded_field:
            raise TimeoutError
        identity = 1 if table == "gaia_source" else 2
        path = tmp_path / (table + ".parquet")
        Table({"source_id":[identity]}).write(path)
        return {"table":table, "status":"complete", "rows":1, "pages":[{"path":str(path)}]}

    monkeypatch.setattr("gcrp.research.schema", lambda archive: {})
    monkeypatch.setattr("gcrp.research.download_region_table", download_region)
    monkeypatch.setattr("gcrp.normalize.normalize", lambda *unused: {"sources":2})
    monkeypatch.setattr("gcrp.research.download_research_deliveries",
                        lambda archive, area_ids, *unused: observed.append(area_ids))
    archive = SimpleNamespace(check_active=lambda: None)
    research.ingest(run["id"], archive)
    assert not observed
    assert json.loads(datasets_path.read_text())["delivery_waiting_for_complete_source_scope"]
    assert research.get(run["id"])["state"] == "data_ready_partial"
    fail_crowded_field = False
    research.ingest(run["id"], archive)
    assert observed == [[1, 2]]
    assert "delivery_waiting_for_complete_source_scope" not in json.loads(datasets_path.read_text())
    assert research.get(run["id"])["state"] == "data_ready"
