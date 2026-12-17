import os

import pytest

from gcrp.archive import Archive
from gcrp.config import Settings
from gcrp.discovery import parse_tables
from gcrp.storage import Store


@pytest.mark.integration
@pytest.mark.skipif(os.getenv('GCRP_INTEGRATION')!='1',reason='Explicit real-network integration run required')
def test_real_dr4_metadata_and_query(tmp_path):
    archive=Archive(Settings.load(),Store(tmp_path))
    path=archive.download(archive.settings.tap_url+'/tables',tmp_path/'tables.xml')
    tables=parse_tables(path)
    assert any(t['name']=='gaiadr4.all_source_astrometry' for t in tables)
    rows=archive.query('SELECT TOP 1 source_id FROM gaiadr4.gaia_source WHERE source_id>9007199254740992',
                       maxrec=2,queue='30s',format='parquet',expected_rows=1)
    assert len(rows)==1
    assert int(rows['source_id'][0])>2**53

