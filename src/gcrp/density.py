from __future__ import annotations

import time

import hdbscan
import numpy as np
from sklearn.mixture import GaussianMixture

from .membership import covariance


def comparison_diagnostics(data,model,config):
    """Compare complete-astrometry baselines without a dense spanning-tree scan."""
    started=time.perf_counter()
    results={"p_gmm":np.full(len(data),np.nan),"hdbscan_label":np.full(len(data),-2,dtype=np.int64)}
    values,_,observed,_,_=covariance(data,["pmra","pmdec","parallax"])
    complete=np.flatnonzero(observed.all(axis=1))
    if len(complete)<config.min_fit_stars or "means" not in model:
        return results,{"status":"insufficient_complete_astrometry","complete_cases":len(complete)}
    sample=values[complete]
    gmm=GaussianMixture(config.field_components+1,random_state=config.random_seed,n_init=2).fit(sample)
    component=np.argmin(np.sum((gmm.means_-np.asarray(model["means"])[0,:3])**2,axis=1))
    results["p_gmm"][complete]=gmm.predict_proba(sample)[:,component]
    gmm_seconds=time.perf_counter()-started
    scale=np.maximum(np.std(sample,axis=0),1e-3)
    minimum=config.hdbscan_min_cluster_size or max(20,int(np.sqrt(len(complete))))
    clusterer=hdbscan.HDBSCAN(min_cluster_size=minimum,min_samples=config.hdbscan_min_samples,
        metric="euclidean",algorithm="boruvka_kdtree",core_dist_n_jobs=1,approx_min_span_tree=True,leaf_size=64)
    results["hdbscan_label"][complete]=clusterer.fit_predict(sample/scale)
    return results,{"status":"complete","complete_cases":len(complete),"gmm_seconds":gmm_seconds,
        "hdbscan_seconds":time.perf_counter()-started-gmm_seconds,"hdbscan_min_samples":config.hdbscan_min_samples,
        "hdbscan_min_cluster_size":minimum,"hdbscan_algorithm":"boruvka_kdtree","approx_min_span_tree":True,
        "scope":"All complete astrometric cases. Approximate tree construction; group labels are not posteriors."}
