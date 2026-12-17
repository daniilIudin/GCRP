from pathlib import Path
import pyarrow as pa
import pyarrow.parquet as pq

from gcrp.research import Research
from gcrp.storage import Store,atomic_json,digest_file
from gcrp.geometry import Region
from gcrp.normalize import normalize,star_records


def test_priority_keeps_covariance_in_one_solution_and_raw_fields(tmp_path):
    research=Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")
    run=research.create('c',Region(10,0,1),products=[])
    def manifest(table,rows):
        path=tmp_path/(table+'.parquet');pq.write_table(pa.Table.from_pylist(rows),path)
        return {'table':table,'status':'complete','rows':len(rows),'pages':[{'path':str(path),'sha256':digest_file(path)}]}
    gaia=manifest('gaia_source',[{'source_id':123,'winning_source_id_astro':456,'ra':10.,'dec':0.,
        'pmra':1.,'pmra_error':.1,'pmdec':2.,'pmdec_error':.2,'parallax':None,'parallax_error':None,'pmra_pmdec_corr':.7,
        'extra_raw_field':'keep me','phot_g_mean_flux_over_error':100.}])
    astro=manifest('all_source_astrometry',[{'source_id':456,'ra':10.,'dec':0.,'pmra':9.,'pmra_error':.9,
        'pmdec':8.,'pmdec_error':.8,'parallax':5.,'parallax_error':.5,'pmra_pmdec_corr':-.9}])
    match=manifest('all_source_match',[{'source_id':123,'cf_source_id':456,'matching_detail':'official match'}])
    data={'positional':{'gaia_source':gaia,'all_source_astrometry':astro},
          'products':{'all_source_match':match},'delivery':{}}
    atomic_json(Path(run['folder'])/'datasets.json',data)
    result=normalize(research,run,data)
    assert result['sources']==1
    row=pq.read_table(result['normalized_path']).to_pylist()[0]
    assert row['pmra']==1 and row['pmra_pmdec_corr']==.7 and row['parallax'] is None
    assert row['phot_g_mean_mag_error']>.01
    raw=star_records(research,run['id'],'456')
    assert raw['source_id']=='123'
    assert raw['tables']['gaia_source'][0]['extra_raw_field']=='keep me'
    assert raw['tables']['all_source_match'][0]['matching_detail']=='official match'


def test_supplemental_photometry_errors_and_valid_systemic_RV(tmp_path):
    research=Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")
    run=research.create('c',Region(10,0,1),products=[])
    def manifest(table,rows):
        path=tmp_path/(table+'.parquet');pq.write_table(pa.Table.from_pylist(rows),path)
        return {'table':table,'status':'complete','rows':len(rows),'pages':[{'path':str(path),'sha256':digest_file(path)}]}
    astro=manifest('all_source_astrometry',[{'source_id':123,'ra':10.,'dec':0.}])
    phot=manifest('all_source_photometry',[{'source_id':123,'phot_g_mean_mag':15.,'phot_g_mean_flux_over_error':100.}])
    rvs=manifest('all_source_rvs',[{'source_id':123,'has_systemic_rv':True,'radial_velocity_sys':100.,'radial_velocity_sys_error':1.,
        'radial_velocity_single_is_valid':True,'radial_velocity_single':130.,'radial_velocity_single_error':1.}])
    result=normalize(research,run,{'positional':{'all_source_astrometry':astro},'products':{'all_source_photometry':phot,'all_source_rvs':rvs},'delivery':{}})
    row=pq.read_table(result['normalized_path']).to_pylist()[0]
    assert row['phot_g_mean_mag_error']>.01
    assert row['radial_velocity']==100 and row['rv_table'].endswith(':radial_velocity_sys')


def test_star_membership_preview_waits_for_ready_checkpoint(tmp_path):
    research=Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")
    run=research.create('c',Region(10,0,1),products=[])
    folder=Path(run['folder'])
    atomic_json(folder/'datasets.json',{'positional':{},'products':{},'delivery':{}})
    pq.write_table(pa.table({'source_id':['123'],'p_member':[.7]}),folder/'primary_membership.parquet')

    atomic_json(folder/'analysis_progress.json',{'primary_checkpoint_ready':True})
    assert 'membership' not in star_records(research,run['id'],'123')
    atomic_json(folder/'primary_checkpoint.json',{})
    atomic_json(folder/'analysis_progress.json',{'primary_checkpoint_ready':False})
    assert 'membership' not in star_records(research,run['id'],'123')

    atomic_json(folder/'analysis_progress.json',{'primary_checkpoint_ready':True})
    preview=star_records(research,run['id'],'123')
    assert preview['membership_stage']=='primary_checkpoint'
    assert preview['membership'][0]['p_member']==.7

    pq.write_table(pa.table({'source_id':['123'],'p_member':[.9]}),folder/'membership.parquet')
    final=star_records(research,run['id'],'123')
    assert final['membership_stage']=='final'
    assert final['membership'][0]['p_member']==.9
