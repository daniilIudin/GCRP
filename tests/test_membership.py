import json
import numpy as np
import pandas as pd
from scipy.stats import multivariate_normal

import gcrp.membership as membership
from gcrp.membership import component_moments,covariance,MembershipConfig,determine
from gcrp.analysis import weighted_scalar


def test_marginal_likelihood_and_conditional_moments():
    y=np.array([[1.,np.nan],[1.,2.]])
    c=np.array([np.diag([.25,0]),[[.25,.1],[.1,.5]]])
    observed=np.isfinite(y);mu=np.array([0.,0.]);s=np.array([[1.,.3],[.3,2.]])
    logp,b,B=component_moments(y,c,observed,mu,s)
    assert np.isclose(logp[0],-.5*(np.log(2*np.pi*1.25)+1/1.25))
    assert np.isclose(logp[1],multivariate_normal.logpdf(y[1],mu,s+c[1]))
    np.testing.assert_allclose(b[0],[.8,.24])
    np.testing.assert_allclose(B[0],s-np.outer(s[:,0],s[0,:])/1.25)
    likelihood_only,b,B=component_moments(y,c,observed,mu,s,latent_moments=False)
    np.testing.assert_array_equal(likelihood_only,logp)
    assert b is None and B is None


def test_covariance_rejects_non_psd_and_retains_missing():
    d=pd.DataFrame(dict(pmra=[1.,1.],pmdec=[2.,np.nan],parallax=[.1,.1],
        pmra_error=[.1,.1],pmdec_error=[.1,np.nan],parallax_error=[.1,.1],
        pmra_pmdec_corr=[.9,0],parallax_pmra_corr=[.9,0],parallax_pmdec_corr=[-.9,0]))
    y,c,obs,invalid,missing=covariance(d,['pmra','pmdec','parallax'])
    assert invalid.tolist()==[True,False]
    assert not obs[0].any() and obs[1].tolist()==[True,False,True]


def test_error_deconvolution_does_not_call_noise_intrinsic():
    rng=np.random.default_rng(37)
    errors=np.full(3000,2.)
    values=rng.normal(7,np.sqrt(2**2+.5**2),len(errors))
    fit=weighted_scalar(values,errors,np.ones(len(errors)))
    assert abs(fit['mean']-7)<.15
    assert fit['intrinsic_dispersion']<1
    assert fit['dispersion_lower']<=fit['intrinsic_dispersion']<=fit['dispersion_upper']
    assert fit['dispersion_upper']>fit['dispersion_lower']


def test_missing_stars_retained_and_nonmembers_recovered():
    rng=np.random.default_rng(42);n=800
    member=np.arange(n)<300
    y=np.c_[rng.normal(2,3,n),rng.normal(1,3,n),rng.normal(.3,.5,n)]
    y[member]=rng.normal([-.1,-3.,.1],[.1,.1,.03],(member.sum(),3))
    r=np.sqrt(rng.uniform(0,1,n));r[member]*=.15
    angle=rng.uniform(0,2*np.pi,n)
    d=pd.DataFrame(y,columns=['pmra','pmdec','parallax'])
    for key in ['pmra','pmdec','parallax']:d[key+'_error']=.05
    for key in ['pmra_pmdec_corr','parallax_pmra_corr','parallax_pmdec_corr']:d[key]=0.
    d['radius_deg']=r;d['x_deg']=r*np.cos(angle);d['y_deg']=r*np.sin(angle)
    d['radial_velocity']=np.nan;d['radial_velocity_error']=np.nan
    d['quality_json']='{}';d['association_ambiguous']=False
    d.loc[0,'parallax']=np.nan;d.loc[1,'pmra']=np.nan
    result=determine(d,{'radius_deg':1.},MembershipConfig(),{'pmra':-.1,'pmdec':-3})
    assert len(result['p_member'])==n
    assert np.isnan(result['p_member'][1]) and result['category'][1]=='insufficient_data'
    assert np.isfinite(result['p_member'][0])
    assert np.nanmedian(result['p_member'][member])>.9
    assert np.nanmedian(result['p_member'][~member])<.1
    assert all(0<=p<=1 for p in result['p_member'] if np.isfinite(p))


def test_fixed_field_cache_reuses_exact_marginal_likelihood(monkeypatch):
    rng=np.random.default_rng(42)
    n=120
    y=rng.normal(size=(n,3))
    y[:30]*=.1
    observed=np.ones((n,3),dtype=bool)
    observed[::3,2]=False
    y[~observed]=np.nan
    noise=np.broadcast_to(np.diag([.01,.02,.03]),(n,3,3))
    radius=np.linspace(.01,1,n)
    angle=rng.uniform(0,2*np.pi,n)
    x,ypos=radius*np.cos(angle),radius*np.sin(angle)
    config=MembershipConfig(field_components=2,max_iter=4,tolerance=0.,fit_batch=45,
                            control_inner_deg=.5,min_control_stars=30)
    component=membership.component_moments
    logpdf_calls=0

    def record_component(*args,latent_moments=True):
        nonlocal logpdf_calls
        if not latent_moments:
            logpdf_calls+=1
        return component(*args,latent_moments=latent_moments)

    monkeypatch.setattr(membership,"component_moments",record_component)
    cached=membership.fit_xd(y,noise,observed,radius,x,ypos,1.,config,np.zeros(3))
    assert cached["background_fixed_from_control"]
    assert logpdf_calls==2*3
    monkeypatch.setattr(membership,"MAX_FIELD_LOGPDF_CACHE_BYTES",0)
    logpdf_calls=0
    uncached=membership.fit_xd(y,noise,observed,radius,x,ypos,1.,config,np.zeros(3))
    assert len(cached["starts"])==2
    assert logpdf_calls==2*3*config.max_iter*len(cached["starts"])
    from gcrp.analysis import serializable
    assert serializable(cached)==serializable(uncached)


def test_failed_optimizer_does_not_publish_mean_or_gradient(monkeypatch):
    from types import SimpleNamespace
    from gcrp.analysis import rotation_plane
    monkeypatch.setattr("gcrp.analysis.minimize",lambda *a,**k:SimpleNamespace(success=False))
    data=pd.DataFrame({"radial_velocity":np.arange(40.),"radial_velocity_error":1.,
                       "x_deg":np.linspace(0,1,40),"y_deg":np.sin(np.arange(40.))})
    fit=weighted_scalar(data.radial_velocity,data.radial_velocity_error,np.ones(40))
    assert fit["status"]=="fit_not_converged" and "mean" not in fit
    assert rotation_plane(data,np.ones(40))["status"]=="fit_not_converged"
