import pytest

from gcrp.discovery import parse_tables, relevant
from gcrp.storage import Store


def test_registered_input_cannot_be_silently_changed(tmp_path):
    store=Store(tmp_path);p=tmp_path/'original.xml';p.write_text('original')
    first=store.register(p,'gaiadr4.example',None)
    assert first==store.register(p,'gaiadr4.example',None)
    p.write_text('modified')
    with pytest.raises(ValueError,match='modified'):store.register(p,'gaiadr4.example',None)


def test_metadata_is_discovered_with_namespace_and_column_units(tmp_path):
    p=tmp_path/'tables.xml'
    p.write_text('''<tableset xmlns="http://www.ivoa.net/xml/VOSITables/v1.0">
    <schema><name>gaiadr4</name><table><name>gaiadr4.all_source_astrometry</name>
    <description>Astrometry</description><column><name>ra</name><unit>deg</unit>
    <dataType arraysize="1">DOUBLE</dataType></column></table>
    <table><name>epoch_photometry</name><column><name>source_id</name></column></table>
    </schema><schema><name>gaiadr3</name><table><name>gaiadr3.gaia_source</name></table></schema></tableset>''')
    tables=parse_tables(p)
    assert len(tables)==2
    assert tables[0]['columns'][0]['unit']=='deg'
    assert tables[1]['documented_route']=='data_delivery'
    assert all(not t['access_tested'] for t in tables)


def test_product_scope_does_not_claim_all_products_are_stellar():
    assert relevant('gaiadr4.nss_two_body_orbit')
    assert relevant('gaiadr4.crowded_field_source')
    assert not relevant('gaiadr4.sso_source')

