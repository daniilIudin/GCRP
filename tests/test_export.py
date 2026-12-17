import json
from pathlib import Path
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from astropy.table import Table

from gcrp.export import export_table


@pytest.mark.parametrize('format',['parquet','csv','fits'])
def test_batched_export_preserves_ids_and_missing_values(tmp_path,format):
    source=tmp_path/'input.parquet'
    pq.write_table(pa.table({'source_id':pa.array([5853498713190525696,5853498713190525697],type=pa.int64()),
                            'value':pa.array([1.,None]),'label':['valid','missing']}),source)
    result=export_table(source,tmp_path/format,format,batch_size=1)
    assert result['rows']==2 and len(result['files'])==2
    paths=[tmp_path/format/f['path'] for f in result['files']]
    if format=='parquet':assert pq.read_table(paths[0])['source_id'][0].as_py()==5853498713190525696
    elif format=='csv':assert '5853498713190525696' in paths[0].read_text()
    else:
        assert int(Table.read(paths[0])['source_id'][0])==5853498713190525696
        assert np.ma.is_masked(Table.read(paths[1])['value'][0])


def test_membership_category_filters_only_selected_rows(tmp_path):
    path=tmp_path/'sources.parquet';members=tmp_path/'membership.parquet'
    pq.write_table(pa.table({'source_id':['1','2','3'],'ra':[1.,2.,3.]}),path)
    pq.write_table(pa.table({'source_id':['1','2'],'category':['high_probability_member','high_probability_field']}),members)
    result=export_table(path,tmp_path/'selected','parquet',category='high_probability_member',membership_path=members)
    assert result['rows']==1
    assert pq.read_table(tmp_path/'selected'/'part-000000.parquet')['source_id'].to_pylist()==['1']
