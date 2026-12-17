import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from gcrp import fast_models as fm
from gcrp.membership import MembershipConfig,determine
from gcrp.export import DERIVED_COLUMNS
from gcrp.geometry import Region
from gcrp.research import Research
from gcrp.storage import Store

REGION={"ra":205.55,"dec":28.38,"radius_deg":1.0}
REFS={k:{"value":v} for k,v in zip(fm.REQUIRED,(-1.,-3.,10.,4.))}


def sample():
    rng=np.random.default_rng(391)
    r=np.sqrt(rng.uniform(size=320))
    r[:120]*=.08
    angle=rng.uniform(0,2*np.pi,len(r))
    d=pd.DataFrame(dict(source_id=np.arange(1,len(r)+1),radius_deg=r,x_deg=r*np.sin(angle),y_deg=r*np.cos(angle),
                       quality_json="{}",association_ambiguous=False,radial_velocity=np.nan,radial_velocity_error=np.nan))
    for feature,mean in zip(("pmra","pmdec","parallax"),(-1,-3,.1)):
        d[feature]=np.r_[rng.normal(mean,.08,120),rng.normal(2,2,len(r)-120)]
        d[feature+"_error"]=.05
    d.loc[5,"parallax"]=np.nan
    d.loc[6,"pmdec_error"]=0
    d.loc[7,"pmra_pmdec_corr"]=1.4
    return d


@pytest.mark.parametrize("names",[[],["xd","xd"],"xd",["bad"],None,["xd",{}]])
def test_invalid_selection_rejected_before_creating_run(tmp_path,names):
    research=Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('cl','Test','candidate',10,0)")
    with pytest.raises(ValueError):
        research.create("cl",Region(10,0,1),model={"models":names})
    with research.store.connection() as db:
        assert db.execute("SELECT count(*) FROM research_runs").fetchone()[0]==0


def test_manifest_and_excluded_area():
    with np.load(fm.BUNDLE,allow_pickle=False) as bundle:
        m=json.loads(str(bundle["manifest"]))
        assert list(fm.FEATURES)==m["features"]
        fields={f["name"]:f for fold in m["folds"] for f in fold["fields"]}
        assert len(fields)==125
        assert not {Path(k).stem for k in fields}.intersection(m["training"]["holdout"])
        for f in fields.values():
            ra,dec,r=f["cone"]
            i=fm.fold_for({"ra":ra,"dec":dec,"radius_deg":r},m)
            if i is not None:
                assert f not in m["folds"][i]["fields"]
        assert fm.fold_for({"ra":270.,"dec":-30.,"radius_deg":90.},m) is None


def test_model_mean_uses_only_finite_selected_scores_and_reclassifies():
    data=sample()
    result=determine(data,REGION,MembershipConfig(models=list(reversed(fm.NAMES))),references=REFS)
    assert result["model"]["ensemble"]["selected"]==list(fm.NAMES)
    assert not any(k in result for k in ("p_gmm","hdbscan_label"))
    all_scores=pd.DataFrame({k:result[k] for k in fm.COLUMNS.values()})
    assert set(all_scores)|{"models_scored"}<=DERIVED_COLUMNS.keys()
    np.testing.assert_array_equal(result["models_scored"],all_scores.count(axis=1))
    np.testing.assert_allclose(result["p_member"],all_scores.mean(axis=1),rtol=1e-14,equal_nan=True)
    assert result["models_scored"][0]==3
    assert result["models_scored"][5]==1
    assert result["p_member"][5]==result["p_astrometry"][5]
    assert "partial_model_coverage" in result["limitations_json"][5]
    for i in [6,7]:
        assert result["category"][i]=="insufficient_data" and np.isnan(result["p_member"][i])
    np.testing.assert_array_equal(result["category"]=="high_probability_member",result["p_member"]>=.9)


@pytest.mark.parametrize("names",[["catboost"],["random_forest"],["catboost","random_forest"]])
def test_tree_only_does_no_other_work(monkeypatch,names):
    monkeypatch.setattr("gcrp.membership.fit_xd",lambda *a,**kw:pytest.fail("Unexpected XD"))
    seen=[]
    original=fm.score
    def track(x,weights,name):
        seen.append(name)
        return original(x,weights,name)
    monkeypatch.setattr(fm,"score",track)
    result=determine(sample(),REGION,MembershipConfig(models=names,use_cmd=True),references=REFS)
    assert seen==names
    assert set(fm.COLUMNS.values()).intersection(result)=={fm.COLUMNS[k] for k in names}
    assert result["models_scored"][0]==len(names)
    assert np.isnan(result["p_member"][5])
    assert result["category"][5]=="insufficient_data"
    assert "p_with_cmd" not in result


def test_skipped_models_are_visible_and_do_not_contribute():
    result=determine(sample(),REGION,MembershipConfig(models=["catboost","xd"],max_iter=1),references=REFS)
    assert "iteration_limit" in result["model"]["ensemble"]["models"]["xd"]["errors"]
    assert "skipped_model" in result["model"]["identity_check"]["warnings"]
    np.testing.assert_array_equal(result["p_member"],result["p_catboost"])
    assert np.isnan(result["p_astrometry"]).all()
    for region,refs,reason in [(REGION,{},"missing_references"),
                               ({"ra":270.,"dec":-30.,"radius_deg":90.},REFS,"training_overlap")]:
        result=determine(sample(),region,MembershipConfig(models=["catboost"]),references=refs)
        assert reason in result["model"]["identity_check"]["errors"]
        assert np.isnan(result["p_member"]).all() and not result["models_scored"].any()


def test_model_control_roundtrip():
    ui=AppTest.from_string("""
import streamlit as st
from gcrp.model_ui import choose_models
refs=[dict(parameter=k,value=v,unit=u,bibcode="2020A",source_id="author")
      for k,v,u in zip(["pmra","pmdec","distance","half_light_radius"],[-1.,-3.,10.,4.],
                       ["mas/yr","mas/yr","kpc","arcmin"])]
selected=choose_models("test",{"literature":refs},{"ra":205.55,"dec":28.38,"radius_deg":1.},["xd"])
st.button("Start",disabled=not selected)
st.session_state["selected"]=selected
""",default_timeout=15).run()
    assert not ui.exception and ui.session_state["selected"]==["xd"]
    ui.checkbox[0].uncheck().run()
    assert ui.button[0].disabled and ui.warning
    ui.checkbox[2].check().run()
    ui.checkbox[1].check().run()
    assert not ui.button[0].disabled
    assert ui.session_state["selected"]==["catboost","random_forest"]
