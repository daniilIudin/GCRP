from pathlib import Path
import json

import numpy as np
import pandas as pd
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from gcrp.cluster_identity import ALGORITHM,select_references,review_identity,saved_review
from gcrp.membership import MembershipConfig, determine
from gcrp.reference import catalogue_match, verified_catalogue, vb_archive
from gcrp.geometry import Region
from gcrp.jobs import Queue,Worker
from gcrp.research import Research
from gcrp.storage import Store,atomic_json,digest_file
from gcrp.validation import evaluate


def measured(parameter,value,unit,bib="2020A",error=None):
    return dict(parameter=parameter,value=value,unit=unit,bibcode=bib,source_id="catalogue",uncertainty=error)


def test_prior_uses_cited_pair_and_preserves_rank_without_unit_mixing():
    rows=[measured("pmra",1,"mas/yr"), measured("pmdec",2,"mas/yr","2021B"),
          measured("radial_velocity",3,"km/s",error=.5),measured("radial_velocity",5,"km/s",error=2),
          measured("radial_velocity",42,"m/s",error=.1),measured("distance",-1,"kpc")]
    ref=select_references(rows)
    assert set(ref)=={"radial_velocity"} and ref["radial_velocity"]["value"]==3
    rows.append(measured("pmdec",4,"mas/yr"))
    assert select_references(rows)==select_references(reversed(rows))
    assert select_references(rows)["pmdec"]["value"]==4


def test_scientific_check_fails_for_unrelated_group_despite_convergence():
    refs={"pmra":{"value":-2.38},"pmdec":{"value":-1.53},"distance":{"value":28.6}}
    review=review_identity([.66,-4.58,.86,43],np.diag([20,25,2,80000]),.86,.5,refs,MembershipConfig())
    assert review["status"]=="failed_scientific_check"
    assert {"motion_mismatch","diffuse_profile","broad_motion","broad_rv"} <= set(review["errors"])


def test_vb_archive_requires_unique_complete_name_and_expected_checksum(tmp_path):
    paths=["catalogues/NGC_104_47Tuc.txt","catalogues/Arp_2.txt","catalogues/NGC_1040.txt"]
    assert catalogue_match(paths,{"primary_name":"47 Tuc","aliases":["NGC 104"]})==paths[0]
    assert catalogue_match(paths,{"primary_name":"Cl Arp   2","aliases":["Arp 2"]})==paths[1]
    for item in ({"primary_name":"NGC 10"},{"primary_name":"NGC 104","aliases":["Arp 2"]}):
        with pytest.raises(ValueError):catalogue_match(paths,item)
    path=vb_archive(tmp_path);path.parent.mkdir(parents=True);path.write_bytes(b"wrong-version")
    with pytest.raises(ValueError):verified_catalogue(tmp_path)
    assert path.read_bytes()==b"wrong-version"


def test_no_candidates_is_not_zero_precision():
    p=pd.DataFrame(dict(source_id=["1","2"],p_member=[.2,.01]))
    ref=pd.DataFrame(dict(source_id=["1","2"],reference_probability=[1.,0.],split=["test"]*2))
    metrics,_=evaluate(p,ref)
    assert metrics["precision_among_labelled_sources"] is None
    assert metrics["selected"]==0 and metrics["selection_recall_including_unscored_positives"]==0


def sample():
    rng=np.random.default_rng(91)
    n=400
    r=np.sqrt(rng.uniform(size=n));r[:160]*=.12
    angle=rng.uniform(0,2*np.pi,n)
    d=pd.DataFrame(dict(source_id=np.arange(1,n+1),radius_deg=r,x_deg=r*np.sin(angle),y_deg=r*np.cos(angle),
                       quality_json="{}",association_ambiguous=False,radial_velocity=np.nan,radial_velocity_error=np.nan))
    for feature,mean in zip(("pmra","pmdec","parallax"),(-1,-3,.1)):
        d[feature]=np.r_[rng.normal(mean,.08,160),rng.normal(2,2,n-160)]
        d[feature+"_error"]=.05
    return d


def test_invalid_fit_exposes_no_false_positive_or_field_labels():
    result=determine(sample(),{"radius_deg":1},MembershipConfig(max_iter=1),{"pmra":-1,"pmdec":-3})
    assert result["model"]["status"]=="failed_scientific_check"
    assert np.isnan(result["p_member"]).all()
    assert "iteration_limit" in json.loads(result["limitations_json"][0])
    assert set(result["category"])=={"uncertain"}


def test_two_starts_keep_cmd_separate_and_move_away_from_prior(monkeypatch):
    monkeypatch.setattr("gcrp.photometry.cmd_diagnostic",lambda data,p,**kwargs:(np.full(len(p),.25),{}))
    result=determine(sample(),{"radius_deg":1},MembershipConfig(use_cmd=True,control_inner_deg=.35),
                     {"pmra":-.85,"pmdec":-3.1},comparisons=False)
    assert result["model"]["identity_check"]["start_overlap"]>.9
    assert result["model"]["means"][0,0]<-.9
    assert np.all(result["p_with_cmd"]==.25)
    assert np.median(result["p_member"][:160])>.9
    np.testing.assert_array_equal(result["p_member"],result["p_astrometry"])


def test_legacy_warning_reanalysis_preserves_files_and_queues_analysis_only(tmp_path,monkeypatch):
    st.cache_resource.clear()
    monkeypatch.setenv("GCRP_DATA_DIR",str(tmp_path))
    monkeypatch.setenv("GCRP_NO_KEYRING","1")
    monkeypatch.setattr(Worker,"start",lambda worker:worker)
    research=Research(Store(tmp_path));queue=Queue(research)
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('cl','Test','candidate',10,0)")
    run=research.create("cl",Region(10,0,1),products=[])
    with research.store.connection() as db:
        db.execute("UPDATE research_runs SET algorithm='gcrp-0.1-xd',state='analysed_unvalidated'")
    folder=Path(run["folder"])
    sample().to_parquet(folder/"normalized.parquet")
    pd.DataFrame(dict(source_id=np.arange(1,401),p_member=.99,category="high_probability_member")).to_parquet(folder/"membership.parquet")
    atomic_json(folder/"datasets.json",{"positional":{},"products":{},"delivery":{}})
    atomic_json(folder/"model.json",{"means":[[0.,0.,0.]],"scale_deg":1.3,"intrinsic_covariance":[np.eye(3).tolist()]})
    atomic_json(folder/"report.json",{"parameters":{},"kinematics":{},"apparent_rotation":{},"not_estimated":{}})
    before={path.name:digest_file(path) for path in folder.iterdir() if path.is_file()}
    assert "diffuse_profile" in saved_review(folder)["errors"]
    app=AppTest.from_file(str(Path(__file__).parents[1]/"src/gcrp/ui.py"),default_timeout=15)
    app.query_params["cluster"]="cl"
    app.run()
    assert not app.exception and any("связать" in error.value for error in app.error)
    next(button for button in app.button if button.label=="Пересчитать новой моделью").click().run()
    assert not app.exception
    job,=queue.list()
    assert job["operation"]=="analyse" and job["run_id"]!=run["id"]
    new=research.get(job["run_id"])
    assert new["algorithm"]==ALGORITHM
    assert digest_file(Path(new["folder"])/"normalized.parquet")==before["normalized.parquet"]
    assert before=={path.name:digest_file(path) for path in folder.iterdir() if path.is_file()}
    st.cache_resource.clear()
