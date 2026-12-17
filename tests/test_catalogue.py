import csv
import json

from gcrp.catalogue import Catalogue, SimbadImporter, normalized_name
from gcrp.storage import Store


def test_alias_normalization_keeps_distinct_objects(tmp_path):
    catalogue=Catalogue(Store(tmp_path))
    with catalogue.store.connection() as db:
        db.execute("INSERT INTO catalogue_sources VALUES ('s','fixture','1','2026-12-10','{}')")
        for identity in ('a','b'):
            db.execute("INSERT INTO clusters(id,primary_name,status) VALUES (?,?,'candidate')",(identity,identity))
            db.execute("INSERT INTO cluster_aliases VALUES (?,?,?,'s')",(identity,'Shared 1','SHARED1'))
    assert len(catalogue.search('shared 1'))==2
    assert normalized_name('NAME Omega Cen')=='OMEGACEN'


def test_import_preserves_missing_coordinates_candidates_and_literature(tmp_path,monkeypatch):
    catalogue=Catalogue(Store(tmp_path));importer=SimbadImporter(catalogue)
    basic=tmp_path/'basic.csv';aliases=tmp_path/'aliases.csv';hosts=tmp_path/'hosts.csv'
    columns=['oid','main_id','otype','ra','dec','coo_bibcode','coo_qual','pmra','pmdec','pm_bibcode','pm_qual',
             'plx_value','plx_err','plx_bibcode','plx_qual','rvz_radvel','rvz_err','rvz_bibcode','rvz_qual',
             'galdim_majaxis','galdim_minaxis','galdim_bibcode','galdim_qual']
    row={x:'' for x in columns};row.update(oid='1',main_id='Fixture A',otype='Gl?',pmra='2.1',pm_bibcode='fixture-reference')
    with basic.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=columns);w.writeheader();w.writerow(row)
    aliases.write_text('oid,id\n1,Alternative A\n')
    hosts.write_text('oid,host_name,host_type,membership,link_bibcode\n1,Fixture Galaxy,G,100,fixture-host-reference\n')
    monkeypatch.setattr(importer,'fetch',lambda label,*a:({'basic':basic,'identifiers':aliases,'hosts':hosts}[label],1))
    report=importer.import_all();assert report['objects']==1
    found=catalogue.search('Alternative A');assert len(found)==1
    obj=catalogue.get(found[0]['id'])
    assert obj['status']=='candidate' and obj['ra_deg'] is None
    assert obj['gaia_status']=='not_assessed'
    assert obj['host_galaxy']=='Fixture Galaxy'
    assert obj['literature'][0]['bibcode']=='fixture-reference'
    assert obj['literature'][0]['value']==2.1
    importer.import_all()
    assert len(catalogue.search('Alternative A'))==1
