import json
from pathlib import Path
from types import SimpleNamespace
from dataclasses import asdict

from astropy.table import Table
import pytest

from gcrp.geometry import Region,offsets
from gcrp.ingest import download_region_table
from gcrp.storage import Store


def test_keyset_pagination_has_no_total_cap_and_resumes(tmp_path,monkeypatch):
    import gcrp.ingest as module
    monkeypatch.setattr(module,'schema',lambda a:{'gaia_source':{'columns':[{'name':n} for n in ('source_id','ra','dec')]}})
    counts=[]
    def count(*args, refresh=False):
        assert refresh
        counts.append(args)
        return 5
    monkeypatch.setattr(module,'count',count)
    calls=[]
    preflight=[]
    class Fake:
        store=Store(tmp_path)
        settings=SimpleNamespace(shard_rows=2,cache_namespace="")
        def query(self,query,**kw):
            if 'MIN(source_id)' in query:
                preflight.append(query)
                return Table({'n':[5],'min_id':[11],'max_id':[15]})
            calls.append(query)
            if len(calls)==2:raise TimeoutError('Interrupted')
            ids=[11,12] if len(calls)==1 else ([13,14] if len(calls)==3 else [15])
            t=Table({'source_id':ids,'ra':[10.]*len(ids),'dec':[0.]*len(ids)})
            path=tmp_path/f'{len(calls)}.parquet';t.write(path)
            t.meta.update(gcrp_raw_path=str(path),gcrp_remote_job_url='retained-job')
            return t
    archive=Fake();region=Region(10,0,1)
    with pytest.raises(TimeoutError):download_region_table(archive,'gaia_source',region)
    result=download_region_table(archive,'gaia_source',region)
    assert result['rows']==5 and len(result['pages'])==3
    assert 'source_id>12' in calls[2] and 'source_id>14' in calls[3]
    assert download_region_table(archive,'gaia_source',region)==result
    assert len(calls)==4
    assert len(preflight)==len(counts)==1


def test_legacy_count_only_manifest_resumes_with_original_page_size(tmp_path, monkeypatch):
    import hashlib
    import gcrp.ingest as module

    region = Region(10, 0, 1)
    key = hashlib.sha256(json.dumps(["gaia_source", asdict(region)], sort_keys=True).encode()).hexdigest()
    checkpoint = tmp_path / "regions" / key / "manifest.json"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_text(json.dumps({"status":"downloading", "expected_rows":3, "pages":[]}))
    monkeypatch.setattr(module, "schema", lambda archive: {"gaia_source": {"columns":[{"name":k} for k in ("source_id", "ra", "dec")]}})
    calls = []

    class Fake:
        store = Store(tmp_path)
        settings = SimpleNamespace(shard_rows=2, position_page_rows=10, cache_namespace="")

        def query(self, query, **kwargs):
            calls.append(query)
            if "MIN(source_id)" in query:
                return Table({"n":[3], "min_id":[11], "max_id":[13]})
            if "verified_n" in query:
                return Table({"verified_n":[3]})
            ids = [11, 12] if "TOP 2" in query else [13]
            rows = Table({"source_id":ids, "ra":[10.] * len(ids), "dec":[0.] * len(ids)})
            path = tmp_path / f"part-{len(calls)}.parquet"
            rows.write(path)
            rows.meta.update(gcrp_raw_path=str(path), gcrp_remote_job_url="retained-job")
            return rows

    manifest = download_region_table(Fake(), "gaia_source", region)
    assert manifest["rows"] == 3
    assert [row["rows"] for row in manifest["pages"]] == [2, 1]
    assert "MIN(source_id)" in calls[0]
    assert "TOP 2" in calls[1]
    assert "verified_n" in calls[-1]


def test_spherical_offsets_wrap_ra():
    x,y,r=offsets([.1],[0.],359.9,0.)
    assert .199<x[0]<.201 and .199<r[0]<.201


def test_region_rejects_nonfinite_and_invalid():
    for values in ((0,91,1),(360,0,1),(0,0,0),(0,float('nan'),1)):
        with pytest.raises(ValueError):Region(*values)


def test_explicit_direct_selection_preserves_every_requested_id(tmp_path,monkeypatch):
    import gcrp.ingest as module
    monkeypatch.setattr(module,'schema',lambda a:{'ap_chem':{'columns':[{'name':'source_id'}]}})
    calls=[]
    class Fake:
        store=Store(tmp_path)
        settings=SimpleNamespace(shard_rows=20,tap_id_batch=2,cache_namespace='')
        def query(self,query,**kwargs):
            assert kwargs.get('uploads') is None
            ids=[int(v) for v in query.split(' IN (')[1].split(')')[0].split(',')]
            calls.append(ids)
            if 'COUNT(*)' in query:return Table({'n':[len(ids)]})
            result=Table({'source_id':ids,'fem_gspspec':[float(v) for v in ids]})
            path=tmp_path/f'part-{len(calls)}.parquet';result.write(path)
            result.meta.update(gcrp_raw_path=str(path),gcrp_remote_job_url='retained-job')
            return result
    batches=[]
    result=module.download_ids_table(Fake(),'ap_chem',[5,2,7,2,1],selection_route='integer_in',
                                     on_batch=lambda done,total:batches.append((done,total)))
    assert result['rows']==4
    assert [v for group in calls[::2] for v in group]==[1,2,5,7]
    assert all(p['selection_route']=='integer_in' for p in result['pages'])
    assert batches==[(0,2),(1,2),(2,2)]


@pytest.mark.parametrize("received_indices", [(1, 0), (0,), (0, 0)])
def test_flags_batch_uses_exact_ids_or_falls_back_to_count(tmp_path, monkeypatch, received_indices):
    import pyarrow as pa
    import pyarrow.parquet as pq

    import gcrp.ingest as module
    from gcrp.archive import ArrowResult, IncompleteResult
    from gcrp.config import Settings

    monkeypatch.setattr(module, "schema", lambda archive: {"all_source_flags": {"columns": [{"name": "source_id"}]}})
    ids = [1454779713205115264, 1454779713205115265]
    returned = [ids[index] for index in received_indices]
    calls = []

    class Fake:
        store = Store(tmp_path)
        settings = Settings(tmp_path)

        def query(self, query, *, expected_rows, **kwargs):
            calls.append(("count" if "COUNT(" in query else "data", expected_rows))
            if "COUNT(" in query:
                return {"n": [len(returned)]}
            assert kwargs["maxrec"] == expected_rows + 1
            if len(returned) != expected_rows:
                raise IncompleteResult("Received fewer rows than requested IDs")
            table = pa.table({"source_id": returned, "has_xp": [None] * len(returned)})
            path = tmp_path/f"part-{len(calls)}.parquet"
            pq.write_table(table, path)
            result = ArrowResult(table)
            result.meta.update(gcrp_raw_path=str(path), gcrp_remote_job_url="retained-job")
            return result

    result = module.download_ids_table(Fake(), "all_source_flags", ids)
    assert result["rows"] == len(returned)
    assert pq.read_table(result["pages"][0]["path"])["source_id"].to_pylist() == returned
    if received_indices == (1, 0):
        assert calls == [("data", 2)]
        assert result["pages"][0]["verification"] == "exact_source_ids"
    else:
        assert calls == [("data", 2), ("count", 1), ("data", len(returned))]
        assert result["pages"][0]["verification"] == "archive_row_count"
    assert module.download_ids_table(Fake(), "all_source_flags", ids) == result
