import json

import numpy as np
import pandas as pd
import pytest

from gcrp.chart_guide import SCATTER_PLOTS
from gcrp.explore import (
    axis_limits, chart_columns, chart_data, filtered, histogram_figure, paired_samples,
    picked_id, point_figure, ring_density, sample_points, sources,
)
from gcrp.cluster_compare import completed_runs, comparison_table, summary_row
from gcrp.star_insight import explain, tree_offsets

ID = "4689644901841120896"
MAP, CMD, PM = SCATTER_PLOTS


def sample():
    return pd.DataFrame(dict(source_id=[str(int(ID)+i) for i in range(5)],
        x_deg=[0,1,2,3,4], y_deg=[4,3,2,1,0], pmra=[0,1,np.nan,3,4], pmdec=[4,3,2,1,0],
        radius_deg=[0,1/60,2/60,3/60,4/60], p_member=[np.nan,.9,.5,0.,1.],
        phot_bp_mean_mag=[1,2,3,4,5],phot_rp_mean_mag=[0,2,2,2,3],phot_g_mean_mag=[9,8,7,6,5]))


def test_selection_uses_exact_ids_and_missing_estimates_are_explicit(tmp_path):
    frame = sample()
    frame.drop(columns="p_member").to_parquet(tmp_path/"normalized.parquet")
    frame[["source_id","p_member"]].iloc[::-1].to_parquet(tmp_path/"membership.parquet")
    data = sources(tmp_path,"membership.parquet",("x_deg","y_deg"),("p_member",))
    assert filtered(data,None).shape[0]==5
    assert filtered(data,0).shape[0]==4
    assert filtered(data,90).source_id.tolist()==[str(int(ID)+1),str(int(ID)+4)]
    assert filtered(data,100).source_id.tolist()==[str(int(ID)+4)]
    fig, marked = point_figure(data, MAP,"p_member",ID)
    assert marked and fig.data[1].customdata[0][0]==ID
    assert fig.data[0].customdata[0][0]==str(int(ID)+1)
    assert picked_id([{"customdata":[ID]}],set(data.source_id))==ID
    assert picked_id([{"customdata":[float(ID)]}],set(data.source_id)) is None
    assert picked_id([{"customdata":["unknown"]}],set(data.source_id)) is None
    assert picked_id([],set(data.source_id)) is None


def test_filtered_sample_preserves_selected_source_but_never_bypasses_cut():
    frame=sample()
    before, after = paired_samples(frame, filtered(frame,90), MAP, ID, limit=3)
    assert before[1]==5 and after[1]==2
    assert ID in before[0].source_id.values and ID not in after[0].source_id.values
    assert set(after[0].source_id) <= set(before[0].source_id)
    assert str(int(ID)+2) not in sample_points(frame, PM, str(int(ID)+2))[0].source_id.values
    assert ID in sample_points(frame, PM, ID, limit=2)[0].source_id.values


def test_common_color_magnitude_axes_and_missing_photometry():
    data=chart_data(sample(),chart_columns([CMD]))
    assert data["BP−RP"].tolist()==[1,0,1,2,2]
    x,y=axis_limits([data.iloc[:2],data.iloc[2:]],CMD)
    assert x[0]<0 and x[1]>2 and y[0]>9 and y[1]<5
    data=chart_data(data.drop(columns="phot_bp_mean_mag"),chart_columns([CMD]))
    assert sample_points(data,CMD)[1]==0


def test_histogram_denominators_and_ring_boundaries():
    data=sample()
    fig=histogram_figure([("A",data),("B",data.iloc[:2])],"pmra","pm",3,fraction=True)
    assert np.array_equal(fig.data[0].x,fig.data[1].x)
    assert sum(fig.data[0].y)==pytest.approx(1.) and sum(fig.data[1].y)==pytest.approx(1.)
    assert sum(fig.data[0].customdata[:,2])==4
    profile=pd.DataFrame(dict(inner_arcmin=[0,2],outer_arcmin=[2,4],area_arcmin2=[2,6]))
    assert list(ring_density(data,profile))==[1.,.5]


def test_comparison_uses_one_denominator_per_cluster_and_excludes_failed(tmp_path):
    data=sample()
    run=dict(id="1",cluster_id="a",primary_name="M 1",state="analysed_unvalidated",
             folder=str(tmp_path),algorithm="A",created_at="2026",config_json='{"region":{"radius_deg":1}}')
    report={"parameters":{"pmra":{"value":1.5,"lower":1.4,"upper":1.6}}}
    row=summary_row(run,report,"M 1",data,90)
    assert row["Прошли отбор"]==2 and row["Без оценки"]==1 and row["Доля среди оценённых, %"]==50
    empty=summary_row(run,report,"M 2",data.assign(p_member=np.nan),90)
    assert empty["Доля среди оценённых, %"] is None
    table=comparison_table([row,empty])
    assert "1,4000" in table.loc[table["Параметр"]=="Движение к востоку, mas/год","M 1"].item()
    assert completed_runs([run])=={}
    for name in ["normalized.parquet","membership.parquet"]:
        data.to_parquet(tmp_path/name)
    (tmp_path/"report.json").write_text(json.dumps(report))
    assert len(completed_runs([run,dict(run,id="2")])["a"])==2
    (tmp_path/"quality_review.json").write_text('{"status":"failed_scientific_check"}')
    assert completed_runs([run])=={}


def test_actual_tree_features_and_disagreement_without_radial_velocity():
    refs={k:{"value":v} for k,v in zip(["pmra","pmdec","distance","half_light_radius"],[1,1,2,3])}
    star=dict(pmra=1.,pmdec=1.,parallax=.5,radius_deg=.1,pmra_error=.1,pmdec_error=.1,
              parallax_error=.01,radial_velocity=120.,radial_velocity_error=2.)
    assert tree_offsets(star,refs)==(2,0,0)
    member=dict(p_member=.85,p_catboost=.9,p_random_forest=.8,p_astrometry=None,models_scored=2,
                features_json='["pmra","pmdec","parallax","radial_velocity"]')
    kin={"pmra":dict(status="conditional_fit",mean=.9,intrinsic_dispersion=.2)}
    lines,rows,_=explain(star,member,{"references":refs},{"kinematics":kin})
    assert any("10,00 п. п." in line for line in lines)
    assert rows[0]["spread"]==pytest.approx(.1/np.hypot(.1,.2)) and rows[0]["used"]
    assert rows[-1]["used"] is False
    _,rows,_=explain(star,dict(member,p_astrometry=.85,models_scored=3),{},{})
    assert rows[-1]["used"] is True


def test_missing_scores_and_legacy_snapshots_are_not_new_predictions():
    lines,_,warnings=explain({},dict(p_member=None,limitations_json='["invalid_covariance"]'),{}, {})
    assert warnings and any("Без оценки" in text for text in lines)
    _,rows,_=explain({},dict(p_member=.5),{}, {})
    assert all(r["used"] is None and r["spread"] is None for r in rows)
