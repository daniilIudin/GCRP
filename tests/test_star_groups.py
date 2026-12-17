from io import BytesIO
from zipfile import ZipFile
import json

import numpy as np
import pandas as pd
import pytest

from gcrp.geometry import Region
from gcrp.research import Research
from gcrp.storage import Store
from gcrp.star_groups import select_area, save_group, load_group, remove_group, list_groups, group_zip, group_summary
from gcrp.chart_math import trend, uncertainty, prepare_chart, bin_edges
from gcrp.custom_chart import SCORES, DEFAULT, KINDS, _combined, vector_figure, input_columns, prepare


def test_box_lasso_and_union_full_table():
    n=45000
    d=pd.DataFrame({"source_id":np.arange(2**60,2**60+n).astype(str),"a":np.arange(n),"b":np.zeros(n)})
    both=select_area(d,"a","b",[{"x":[39000,1000],"y":[1,-1]}],[{"x":[0,9,5],"y":[-1,-1,1]}])
    assert len(both)>38001 and str(2**60+5) in both and str(2**60+10) not in both
    assert str(2**60+39000) in both and str(2**60+1000) in both
    assert len(both)==len(set(both))


def test_concave_lasso_edges_and_missing():
    d=pd.DataFrame({"source_id":list("abcde"),"x":[1,3,1,3,np.nan],"y":[1,3,4,1,2]})
    shape=dict(x=[0,4,4,2,2,0],y=[0,0,2,2,4,4])
    assert set(select_area(d,"x","y",[],[shape]))==set("acd")
    assert not len(select_area(d,"x","y",[],[dict(x=[1],y=[1])]))


def test_group_durable_exact_scoped_and_export(tmp_path):
    store=Store(tmp_path)
    research=Research(store)
    with store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('a','M3','candidate',10,0)")
    run=research.create("a",Region(10,0,.25),products=[])["id"]
    ids=[str(2**60+i) for i in range(3)]
    assert not list_groups(store,run)
    save_group(store,run,"A",ids+ids,{"x":"ra","y":"dec"})
    with pytest.raises(ValueError):save_group(store,run,"A",ids,{})
    assert list_groups(Store(tmp_path),run)=={"A":3}
    assert not list_groups(store,"other")
    data=load_group(store,run,"A")
    assert list(data["ids"])==ids
    pd.DataFrame(dict(source_id=[int(v) for v in ids]+[1],ra=[1.,3.,2.,42.])).to_parquet(tmp_path/"normalized.parquet")
    pd.DataFrame(dict(source_id=[int(ids[0])],p_member=[.75])).to_parquet(tmp_path/"membership.parquet")
    with ZipFile(BytesIO(group_zip(tmp_path,run,data,"membership.parquet"))) as z:
        assert json.loads(z.read("metadata.json"))["sources"]==3
        assert z.read("normalized.csv").decode().splitlines()==["source_id,ra",ids[0]+",1.0",ids[1]+",3.0",ids[2]+",2.0"]
        assert z.read("membership.csv").decode().splitlines()==["source_id,p_member",ids[0]+",0.75"]
    remove_group(store,run,"A")
    assert not list_groups(store,run)
    with pytest.raises(ValueError):load_group(store,run,"A")
    assert research.get(run)["state"]=="planned"


def test_group_summary_excludes_only_missing_column():
    d=pd.DataFrame({"phot_g_mean_mag":[1,2,np.nan],"p_member":[.9,.8,.1],"parallax":[1,np.inf,-2]})
    result=group_summary(d).set_index("Измерение")
    assert result.loc["Членство, %","Медиана"]==80
    assert result.loc["Параллакс, mas","Есть"]==2
    assert result.loc["G, зв. вел.","Медиана"]==1.5


def test_derived_errors():
    d=pd.DataFrame(dict(pmra=[3.,3.,0.],pmdec=[4.,4.,0.],pmra_error=[1.,1.,1.],pmdec_error=[2.,2.,2.],
        pmra_pmdec_corr=[.5,np.nan,0.],ra_error=[3.6,3.6,1.],dec=[60,90,0],
        phot_bp_mean_mag_error=[.3,.3,.3],phot_rp_mean_mag_error=[.4,np.nan,-1]))
    assert np.allclose(uncertainty(d,"pm_total"),[np.sqrt(97)/5,np.nan,np.nan],equal_nan=True)
    assert uncertainty(d,"ra")[0]==pytest.approx(.000002)
    assert np.isnan(uncertainty(d,"ra")[1])
    assert np.allclose(uncertainty(d,"BP−RP"),[.5,np.nan,np.nan],equal_nan=True)
    assert uncertainty(d,"mh") is None


def test_multiple_inclusive_filters_log_and_missing():
    f=pd.DataFrame(dict(source_id=list("abcdef"),ra=[0.,.1,.4,.7,1.,2.],dec=[1.,5.,np.nan,2.,6.,8.],
                         p_member=[.8,.9,.95,.9,np.nan,.6],pmra=[3.,3.,0.,1.,2.,3.],pmdec=[4.,4.,6.,1.,2.,4.]))
    spec=dict(DEFAULT,x="ra",y="dec",log_x=True,color=None,filters=[
        dict(key="p_member",lo=80,hi=95),dict(key="pm_total",lo=5,hi=None)])
    values,stats=prepare_chart(f,spec,input_columns(spec),SCORES)
    assert list(values.source_id)==["b"] and values.p_member.iloc[0]==90
    assert stats==dict(total=6,missing=1,nonpositive=1,eligible=3)
    assert f.p_member.iloc[0]==.8


def test_fit_and_logarithmic_bins():
    rows=pd.DataFrame(dict(x=[1.,10.,100.,1000.],y=[1.,.1,.01,.001]))
    spec=dict(x="x",y="y",log_x=True,log_y=True)
    fit=trend(rows,spec)
    assert fit["slope"]==pytest.approx(-1) and fit["intercept"]==pytest.approx(0)
    assert fit["spearman"]==pytest.approx(-1) and fit["pearson"]==pytest.approx(-1)
    assert fit["line_y"]==pytest.approx([1.,.001])
    assert trend(rows.iloc[:2],spec) is None and trend(rows.assign(x=1),spec) is None
    assert np.allclose(bin_edges([rows.x],3,True),rows.x)


def test_overlay_separate_trends_and_shared_bins():
    data=pd.DataFrame(dict(source_id=list('abcd'),ra=[1.,2.,3.,4.],dec=[1.,2.,3.,4.],ra_error=[1.,2.,3.,4.]))
    spec=dict(DEFAULT,x="ra",y="dec",color=None,flip=False,errors=True,trend=True)
    view,_=prepare(data,spec)
    second=view.assign(dec=-view.dec,ra=view.ra+100)
    sheets=[("main",view),("other",second)]
    fig,_,fits,_=_combined(sheets,spec,None,[])
    assert [fit["slope"] for _,fit in fits]==[1,-1]
    assert fig.data[0].error_x.visible and fig.data[0].marker.color!=fig.data[2].marker.color
    assert all(t.type=="scatter" for t in vector_figure(fig).data)
    hist,_,_,_=_combined(sheets,dict(spec,kind=KINDS[1],y=None),None,[])
    assert np.array_equal(hist.data[0].x,hist.data[1].x)
    assert sum(hist.data[0].y)==sum(hist.data[1].y)==4
