import numpy as np
import pandas as pd
import pytest
from astropy.io import fits
from astropy.wcs import WCS
from astropy.utils.exceptions import AstropyUserWarning

from gcrp import sky
from gcrp.custom_chart import DEFAULT, KINDS, prepare, make_figure, chart_html, presets
from gcrp.explore import sources, PLOT_LIMIT
from gcrp.storage import Store, atomic_json, digest_file
from gcrp.study_quality import diagnostics, summary, quality_figures


@pytest.fixture
def example(tmp_path):
    ids=[2**60+i for i in range(4)]
    pd.DataFrame(dict(source_id=ids,phot_g_mean_mag=[17.,18.,15.,13.],
        phot_bp_mean_mag=[19.,20.,np.nan,14.],phot_rp_mean_mag=[18.,18.,13.,12.],
        pmra=[3.,0.,5.,np.nan],pmdec=[4.,5.,1.,0.],radius_deg=[0.,.1,.25,1.],
        parallax=[1.,-2.,np.nan,0.])).to_parquet(tmp_path/"normalized.parquet")
    pd.DataFrame(dict(source_id=ids[:3][::-1],p_member=[1.,.899,.9],
        p_catboost=[1.,.7,.8],p_random_forest=[np.nan,.4,.79])).to_parquet(tmp_path/"membership.parquet")
    return sources(tmp_path,"membership.parquet",["phot_g_mean_mag","phot_bp_mean_mag","phot_rp_mean_mag",
                  "pmra","pmdec","radius_deg","parallax"],["p_member"])


def test_custom_cut_id_and_color(example):
    spec=dict(DEFAULT,cutoff=90)
    values,n=prepare(example,spec)
    assert n==2 and len(values)==1 and values["BP−RP"].iat[0]==1
    fig,_=make_figure(values,spec)
    assert fig.layout.yaxis.autorange=="reversed"
    assert fig.data[0].customdata[0][0]==str(2**60) and fig.data[0].marker.color[0]==90
    assert len(prepare(example,dict(DEFAULT,color=None))[0])==3
    speed,_=prepare(example,dict(DEFAULT,x="radius_deg",y="pm_total",color=None))
    assert list(speed["pm_total"][:2])==[5.,5.]


def test_export_offline_and_presets(example,tmp_path):
    spec=dict(DEFAULT,x="radius_deg",y="parallax",color=None,flip=False)
    values,_=prepare(example,spec)
    fig,_=make_figure(values,spec)
    html=chart_html(fig,"<id>",spec,"50%")
    assert "Параллакс" in html and "Радиус" in html and "<id>" not in html
    assert "plotly.js" in html and '<script src="https:' not in html
    assert presets(Store(tmp_path),"График",spec)["График"]==spec
    assert presets(Store(tmp_path))=={"График":spec}
    assert not presets(Store(tmp_path),"График")


def test_full_binning_vs_sampling_with_selected_source():
    n=PLOT_LIMIT+130
    data=pd.DataFrame(dict(source_id=[str(2**60+i) for i in range(n)],ra=np.arange(n),dec=np.arange(n)%8))
    spec=dict(DEFAULT,x="ra",y="dec",flip=False,color=None)
    _,display=make_figure(data,spec)
    selected=next(iter(set(data.source_id)-set(display.source_id)))
    _,display=make_figure(data,spec,selected)
    assert len(display)==PLOT_LIMIT and selected in set(display.source_id)
    hist,_=make_figure(data,dict(spec,kind=KINDS[1]))
    density,_=make_figure(data,dict(spec,kind=KINDS[2]))
    assert sum(hist.data[0].y)==np.nansum(density.data[0].z)==n


def test_quality_missing_models_boundaries_and_failed_review(example,tmp_path):
    d=diagnostics(tmp_path)
    assert d["total"]==4 and d["scored"]==3 and d["multiple"]==2
    assert d["gap30"]==1 and d["counts"][90]==2 and d["counts"][100]==1
    assert sum(r["count"] for r in d["rings"])==4
    assert d["coverage"]["Параллакс"]==3 and d["coverage"]["Лучевая скорость"]==0
    assert len(quality_figures(d))==4
    atomic_json(tmp_path/"datasets.json",{"positional":{"gaia_source":{"rows":4,"expected_rows":5}}})
    assert "расходится" in " ".join(summary(d,tmp_path))
    hidden=diagnostics(tmp_path,True)
    assert hidden["scored"]==hidden["multiple"]==0 and list(quality_figures(hidden))==["Измерения по радиусу"]


def test_astrometry_and_cache_integrity(tmp_path):
    spec=sky.parameters(0,0,.6)
    path=sky.location(tmp_path,spec)
    path.parent.mkdir()
    w=WCS(naxis=2)
    w.wcs.crpix=[(sky.SIZE+1)/2]*2
    w.wcs.crval=[0.,0.]
    w.wcs.cdelt=np.array([-.6,.6])/sky.SIZE
    w.wcs.ctype=["RA---TAN","DEC--TAN"]
    fits.writeto(path,np.zeros((sky.SIZE,sky.SIZE),np.int16),w.to_header())
    atomic_json(path.with_suffix(".json"),dict(params=spec,sha256=digest_file(path)))
    _,real=sky.read_cache(tmp_path,spec)
    data=pd.DataFrame(dict(ra=[0.,359.9,2.],dec=[0.,0.,0.],pmra=[4.,0.,0.],
                   pmdec=[0.,2.,0.],phot_g_mean_mag=[14.,15.,12.]))
    pts=sky.project(data,real)
    assert len(pts)==2 and pts.x.iloc[1]>pts.x.iloc[0]
    x,y,reference,count=sky.motions(pts,real)
    assert count==2 and x[1]<x[0] and y[7]>y[6]
    with pytest.raises(ValueError,match="центр"):
        sky.read_fits(path,{**spec,"ra":1.})
    path.write_bytes(path.read_bytes()[:-2880])
    with pytest.raises(ValueError,match="проверку"):
        sky.read_cache(tmp_path,spec)
    with pytest.warns(AstropyUserWarning,match="truncated"), pytest.raises(ValueError,match="обрезан"):
        sky.read_fits(path,spec)
