from __future__ import annotations

import numpy as np
from scipy.special import logsumexp
from sklearn.cluster import KMeans

from .membership import component_moments,positive


def fit_weighted_density(y,c,weights,components=4,iterations=25,seed=42):
    """Heteroscedastic 2D Gaussian-mixture density with soft class weights."""
    selected=weights>.001
    if selected.sum()<components*10 or weights.sum()<30:return None
    init=KMeans(components,n_init=3,random_state=seed).fit(y[selected],sample_weight=weights[selected])
    means=init.cluster_centers_;base=np.cov(y.T,aweights=weights)+np.eye(2)*.02
    covs=np.tile(base,(components,1,1));mix=np.full(components,1/components)
    obs=np.ones_like(y,dtype=bool)
    for iteration in range(iterations):
        logp=[];moments=[]
        for k in range(components):
            lp,b,B=component_moments(y,c,obs,means[k],covs[k]);logp.append(lp+np.log(mix[k]));moments.append((b,B))
        logp=np.stack(logp,axis=1);q=np.exp(logp-logsumexp(logp,axis=1)[:,None])*weights[:,None]
        sums=q.sum(axis=0)+1e-12;mix=sums/sums.sum()
        for k,(b,B) in enumerate(moments):
            means[k]=np.einsum("n,ni->i",q[:,k],b)/sums[k]
            covariance=(np.einsum("n,nij->ij",q[:,k],B)+np.einsum("n,ni,nj->ij",q[:,k],b,b))/sums[k]-np.outer(means[k],means[k])
            covs[k]=positive(covariance,.0025)
    return means,covs,mix


def log_density(y,c,model):
    means,covs,mix=model;obs=np.ones_like(y,dtype=bool)
    return logsumexp(np.stack([component_moments(y,c,obs,m,v)[0]+np.log(w)
                for m,v,w in zip(means,covs,mix)],axis=1),axis=1)


def cmd_diagnostic(data,astrometric_probability,*,cap=2.,seed=42):
    """Two-fold prediction keeps each target out of its own CMD training set.

    This is an exploratory conditional-independence model. Its range of use is
    the observed Gaia selection, not a completeness-corrected luminosity function.
    """
    n=len(data);p=np.asarray(astrometric_probability)
    g=np.asarray(data.phot_g_mean_mag,float)
    color=np.asarray(data.phot_bp_mean_mag-data.phot_rp_mean_mag,float)
    eg=np.asarray(data.phot_g_mean_mag_error,float)
    ec=np.sqrt(np.asarray(data.phot_bp_mean_mag_error,float)**2+np.asarray(data.phot_rp_mean_mag_error,float)**2)
    valid=np.isfinite(g)&np.isfinite(color)&np.isfinite(eg)&np.isfinite(ec)&(eg>0)&(ec>0)&np.isfinite(p)
    output=np.full(n,np.nan)
    if valid.sum()<200:return output,{"status":"insufficient_CMD_sample"}
    ix=np.flatnonzero(valid);y=np.c_[color[valid],g[valid]/3]
    c=np.zeros((len(ix),2,2));c[:,0,0]=ec[valid]**2;c[:,1,1]=(eg[valid]/3)**2
    # Deterministic folds based on positions, rather than random adjacent stars.
    phi=np.arctan2(np.asarray(data.y_deg)[ix],np.asarray(data.x_deg)[ix])
    fold=(np.floor((phi+np.pi)/(np.pi/4)).astype(int)%2)
    fits=[]
    for target in (0,1):
        train=fold!=target;test=~train
        member=fit_weighted_density(y[train],c[train],p[ix][train],seed=seed)
        field=fit_weighted_density(y[train],c[train],1-p[ix][train],seed=seed+1)
        if member is None or field is None:continue
        log_bayes=np.clip(log_density(y[test],c[test],member)-log_density(y[test],c[test],field),-cap,cap)
        prior=np.clip(p[ix][test],1e-9,1-1e-9)
        odds=np.log(prior)-np.log1p(-prior)+log_bayes
        output[ix[test]]=1/(1+np.exp(-odds))
        fits.append({"test_fold":target,"training_count":int(train.sum()),"test_count":int(test.sum())})
    return output,{"status":"crossfit_CMD_diagnostic","folds":fits,"log_bayes_factor_cap":cap,
        "limitations":["CMD class weights come from astrometry; photometric selection and residual conditional correlations remain.",
          "Density is convolved with propagated random magnitude errors; calibration covariance is not known.",
          "This is not an isochrone fit or independent membership calibration."]}
