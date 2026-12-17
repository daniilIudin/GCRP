from __future__ import annotations

from dataclasses import dataclass,asdict
import json
from time import perf_counter
from . import fast_models

import numpy as np
from scipy.special import logsumexp
from scipy.optimize import minimize_scalar,minimize
from sklearn.mixture import GaussianMixture
from functools import lru_cache


from .cluster_identity import ALGORITHM, FEATURES, SCALES, core_start, prior_widths, review_identity


MAX_FIELD_LOGPDF_CACHE_BYTES = 64 * 1024**2


@dataclass
class MembershipConfig:
    field_components: int = 3
    max_iter: int = 200
    tolerance: float = 1e-5
    random_seed: int = 42
    min_fit_stars: int = 100
    high: float = 0.9
    probable: float = 0.5
    field: float = 0.1
    tail_fraction: float = 0.05
    parallax_systematic_mas: float = 0.0
    pm_systematic_masyr: float = 0.0
    use_rv: bool = True
    use_cmd: bool = False
    cmd_log_bayes_cap: float = 2.0
    fit_batch: int = 10000
    control_inner_deg: float | None = None
    min_control_stars: int = 200
    pm_prior_masyr: float = .25
    parallax_prior_mas: float = .10
    rv_prior_kms: float = 10.
    log_radius_prior: float = 1.
    initial_dispersion_kms: float = 6.
    max_reference_offset: float = 5.
    max_velocity_dispersion_kms: float = 50.
    warn_parallax_dispersion_mas: float = .1
    max_parallax_dispersion_mas: float = .30
    max_scale_ratio: float = 1.
    minimum_member_weight: float = 10.
    minimum_rv_weight: float = 5.
    local_field_radius_masyr: float = .6
    local_field_min_fraction: float = .01
    local_field_min_count: int = 30
    min_start_overlap: float = .5
    core_seed_limit: int = 4096
    hdbscan_min_samples: int = 20
    hdbscan_min_cluster_size: int | None = None
    tree_max_median_radius_fraction: float = .70
    models: tuple[str,...] = ("xd",)

    def __post_init__(self):
        if (not isinstance(self.models,(list,tuple)) or not self.models or
                any(not isinstance(k,str) or k not in fast_models.NAMES for k in self.models)
                or len(set(self.models))!=len(self.models)):
            raise ValueError("Выберите хотя бы одну доступную модель без повторов.")
        self.models=tuple(k for k in fast_models.NAMES if k in self.models)
        if not 0 < self.tree_max_median_radius_fraction <= 1:
            raise ValueError("Invalid tree concentration limit")
        if not 0 <= self.field < self.probable < self.high <= 1 or not 0 <= self.tail_fraction < 1:
            raise ValueError("Invalid membership thresholds")
        if not 0 <= self.min_start_overlap <= 1 or not 0 <= self.local_field_min_fraction <= 1:
            raise ValueError("Invalid field or agreement threshold")
        for key in ("pm_prior_masyr","rv_prior_kms","parallax_prior_mas","log_radius_prior",
                    "max_iter","fit_batch","field_components","core_seed_limit","local_field_radius_masyr",
                    "min_fit_stars","min_control_stars","local_field_min_count","initial_dispersion_kms",
                    "minimum_member_weight","max_scale_ratio","max_velocity_dispersion_kms",
                    "max_reference_offset","max_parallax_dispersion_mas"):
            if not np.isfinite(getattr(self,key)) or getattr(self,key)<=0:
                raise ValueError("Invalid membership setting: "+key)


def observation_groups(observed):
    # There are at most 16 different measurement patterns in the XD model.
    codes=observed.astype(np.uint8) @ (1 << np.arange(observed.shape[1]))
    for code in np.unique(codes):
        rows=np.flatnonzero(codes==code)
        yield rows,np.flatnonzero(observed[rows[0]])


def covariance(data,features):
    n=len(data);d=len(features)
    y=np.stack([np.asarray(data[f],dtype=float) for f in features],axis=1)
    e=np.stack([np.asarray(data.get(f+"_error",np.full(n,np.nan)),dtype=float) for f in features],axis=1)
    observed=np.isfinite(y)&np.isfinite(e)&(e>0)
    c=np.zeros((n,d,d))
    for j in range(d):c[:,j,j]=np.where(observed[:,j],e[:,j]**2,0)
    invalid=np.zeros(n,dtype=bool);missing_corr=np.zeros(n,dtype=bool)
    for j,a in enumerate(features):
        for k in range(j+1,d):
            b=features[k]
            if "radial_velocity" in (a,b):continue
            corr=data.get(a+"_"+b+"_corr",data.get(b+"_"+a+"_corr",np.full(n,np.nan)))
            corr=np.asarray(corr,dtype=float)
            both=observed[:,j]&observed[:,k]
            invalid|=both&np.isfinite(corr)&(np.abs(corr)>1)
            missing_corr|=both&~np.isfinite(corr)
            # Missing correlations remain a documented diagonal approximation.
            c[:,j,k]=c[:,k,j]=np.where(both,np.nan_to_num(corr)*e[:,j]*e[:,k],0)
    for ix,dims in observation_groups(observed):
        if len(dims):
            eigen=np.linalg.eigvalsh(c[ix][:,dims][:,:,dims])
            invalid[ix]|=np.min(eigen,axis=1)<-1e-10
    observed[invalid]=False
    return y,c,observed,invalid,missing_corr


def component_moments(y,c,observed,mean,intrinsic,*,latent_moments=True):
    """log likelihood and conditional latent moments for one XD component.

    Missing dimensions are marginalized through their projection; no imputed
    value enters a likelihood or the EM sufficient statistics.
    """
    n,d=y.shape
    logp=np.zeros(n)
    b=np.tile(mean,(n,1)) if latent_moments else None
    B=np.tile(intrinsic,(n,1,1)) if latent_moments else None
    for ix,dims in observation_groups(observed):
        if not len(dims):continue
        noise=c[ix][:,dims][:,:,dims]
        total=intrinsic[np.ix_(dims,dims)][None,:,:]+noise
        inv=np.linalg.inv(total)
        delta=y[ix][:,dims]-mean[dims]
        sign,logdet=np.linalg.slogdet(total)
        if np.any(sign<=0):raise ValueError("Non-positive likelihood covariance")
        logp[ix]=-.5*(len(dims)*np.log(2*np.pi)+logdet+np.einsum("ni,nij,nj->n",delta,inv,delta))
        if latent_moments:
            gain=np.einsum("di,nij->ndj",intrinsic[:,dims],inv)
            b[ix]=mean+np.einsum("ndi,ni->nd",gain,delta)
            B[ix]=intrinsic-np.einsum("ndi,ij->ndj",gain,intrinsic[dims,:])
    return logp,b,B


def positive(matrix,floor=1e-6):
    values,vectors=np.linalg.eigh((matrix+matrix.T)/2)
    return (vectors*np.maximum(values,floor))@vectors.T


def fit_background(y,c,observed,K,seed,iterations=50,*,local_mask=None):
    median=np.array([np.median(y[mask,j]) if mask.any() else 0. for j,mask in enumerate(observed.T)])
    filled=np.where(observed,y,median)
    d=y.shape[1];init=GaussianMixture(K,n_init=2,random_state=seed,reg_covar=1e-3)
    init.fit(filled[:,:3]);q=init.predict_proba(filled[:,:3])
    means=np.tile(median,(K,1));means[:,:3]=init.means_
    covs=np.tile(np.eye(d),(K,1,1));covs[:,:3,:3]=init.covariances_
    weights=init.weights_
    if d>3:
        valid=observed[:,3]
        for k in range(K):
            w=q[valid,k]
            if w.sum()>2:
                means[k,3]=np.sum(w*y[valid,3])/w.sum()
                covs[k,3,3]=max(np.sum(w*(y[valid,3]-means[k,3])**2)/w.sum(),1.)
    for k in range(K):covs[k]=positive(covs[k]-np.median(c,axis=0),1e-3)
    if local_mask is not None:
        # A neighbouring population may share the bulk motion even far from
        # the cluster. Fit it to the control annulus before classifying stars.
        mu=median.copy()
        for j in range(d):
            subset=local_mask & observed[:,j]
            if subset.sum()>=3:mu[j]=np.median(y[subset,j])
        means=np.vstack([means,mu])
        covs=np.concatenate([covs,np.diag(np.array([.3,.3,.10,3.])[:d]**2)[None]])
        fraction=min(local_mask.mean(),.5)
        weights=np.r_[weights*(1-fraction),fraction]
        K+=1
    for iteration in range(iterations):
        lp=[];moments=[]
        for k in range(K):
            logp,b,B=component_moments(y,c,observed,means[k],covs[k]);lp.append(logp+np.log(weights[k]));moments.append((b,B))
        lp=np.stack(lp,axis=1);q=np.exp(lp-logsumexp(lp,axis=1)[:,None]);nk=q.sum(axis=0)+1e-12
        for k,(b,B) in enumerate(moments):
            means[k]=np.einsum("n,ni->i",q[:,k],b)/nk[k]
            covs[k]=positive((np.einsum("n,nij->ij",q[:,k],B)+np.einsum("n,ni,nj->ij",q[:,k],b,b))/nk[k]-np.outer(means[k],means[k]),1e-3)
        weights=nk/nk.sum()
    return means,covs,weights


def spatial_log(radius,x,y,scale,R,tail,gradient):
    fraction=R*R/(R*R+scale*scale)
    uniform=1/(np.pi*R*R)
    cluster=(1-tail)/(np.pi*scale*scale*fraction)*(1+(radius/scale)**2)**-2+tail*uniform
    field=uniform*np.maximum(1+gradient[0]*x/R+gradient[1]*y/R,1e-6)
    return np.log(cluster),np.log(field)


def fit_xd(y,c,observed,r,x,ypos,R,config,seed_mean=None,*,references=None):
    """Fit two starts against the same field and the same weak centre prior."""
    n,d=y.shape
    K=config.field_components+1
    scales=SCALES[:d]
    refs=dict(references or {})
    if seed_mean is not None:
        for name, value in zip(FEATURES, np.asarray(seed_mean)[:d]*scales):
            if np.isfinite(value):
                refs.setdefault(name, {"value":float(value)})
    target=np.array([refs.get(f,{}).get("value",np.nan) for f in FEATURES[:d]])/scales
    known=np.isfinite(target)
    widths=prior_widths(refs,config)[:d]/scales
    precision=np.where(known,1/widths**2,0.)
    target=np.nan_to_num(target)
    rh=refs.get("half_light_radius",{}).get("value",0.)/60
    spatial=np.clip(rh or R/10,R/1000,R)
    distance=refs.get("distance",{}).get("value")
    velocity=refs.get("central_velocity_dispersion",{}).get("value",config.initial_dispersion_kms)
    pm=np.clip(velocity/(4.74047*distance),.03,1.) if distance else .2
    initial_sigma=np.array([pm,pm,.03,max(velocity,1.)])[:d]/scales
    core=core_start(y,observed,r,R,spatial,config)
    anchors=np.where(known,target,core)
    # Sparse RVs in the inner region can be entirely absent.
    if d==4 and known[3]:
        core[3]=target[3]
    control=r>=config.control_inner_deg if config.control_inner_deg is not None else np.zeros(n,dtype=bool)
    fixed_background=int(control.sum())>=max(config.min_control_stars,K-1)
    local_count=0
    if fixed_background:
        near=(np.linalg.norm(y[control,:2]-anchors[:2],axis=1)<config.local_field_radius_masyr)
        precise=np.maximum(c[control,0,0],c[control,1,1])<(config.local_field_radius_masyr/2)**2
        local=near & precise
        local_count=int(local.sum())
        if local_count < max(config.local_field_min_count,config.local_field_min_fraction*len(local)):
            local=None
        background=fit_background(y[control],c[control],observed[control],K-1,config.random_seed,local_mask=local)
        K=1+len(background[0])
    else:
        # Without a control annulus the field is re-estimated jointly in EM.
        initial_means,initial_covs,initial_weights=fit_background(y,c,observed,K,config.random_seed,iterations=0)
        # Reserve the nearest kinematic component for the target. Otherwise a
        # cluster-dominated cone seeds the field with the cluster itself.
        nearest=np.argmin(np.linalg.norm(initial_means[:,:2]-anchors[:2],axis=1))
        keep=np.arange(K)!=nearest
        weights=initial_weights[keep]
        background=initial_means[keep],initial_covs[keep],weights/weights.sum()
    fitted_components=1 if fixed_background else K
    field_logpdf=None
    if fixed_background and (K-1)*n*8<=MAX_FIELD_LOGPDF_CACHE_BYTES:
        field_logpdf=np.empty((K-1,n),dtype=np.float64)
        for start in range(0,n,config.fit_batch):
            sl=slice(start,min(n,start+config.fit_batch))
            for k in range(K-1):
                field_logpdf[k,sl]=component_moments(y[sl],c[sl],observed[sl],
                    background[0][k],background[1][k],latent_moments=False)[0]

    def penalty(mu,a):
        location=.5*np.sum(precision*(mu-target)**2)
        size=.5*(np.log(a/rh)/config.log_radius_prior)**2 if rh else 0.
        return location+size

    def attempt(label, initial, spread, scale):
        means=np.vstack([initial,background[0]])
        covs=np.concatenate([np.diag(spread**2)[None],background[1]])
        fraction=np.clip(2*np.mean(r<scale),.005,.8)
        weights=np.r_[fraction,background[2]*(1-fraction)]
        gradient=np.zeros(2)
        history=[]
        objectives=[]
        converged=False
        p=np.empty(n)
        for iteration in range(config.max_iter):
            logc,logf=spatial_log(r,x,ypos,scale,R,config.tail_fraction,gradient)
            nk=np.zeros(K);first=np.zeros((K,d));second=np.zeros((K,d,d))
            total_ll=0.
            for start in range(0,n,config.fit_batch):
                sl=slice(start,min(n,start+config.fit_batch))
                logp=np.empty((sl.stop-sl.start,K));moments=[]
                for k in range(K):
                    if k<fitted_components:
                        lp,b,B=component_moments(y[sl],c[sl],observed[sl],means[k],covs[k])
                        moments.append((b,B))
                    elif field_logpdf is not None:
                        lp=field_logpdf[k-1,sl]
                    else:
                        lp=component_moments(y[sl],c[sl],observed[sl],means[k],covs[k],latent_moments=False)[0]
                    logp[:,k]=lp+np.log(max(weights[k],1e-12))+(logc[sl] if k==0 else logf[sl])
                normal=logsumexp(logp,axis=1);total_ll+=normal.sum()
                q=np.exp(logp-normal[:,None]);p[sl]=q[:,0]
                nk+=q.sum(axis=0)
                for k,(b,B) in enumerate(moments):
                    w=q[:,k]
                    first[k]+=np.einsum("n,nd->d",w,b)
                    second[k]+=np.einsum("n,nij->ij",w,B)+np.einsum("n,ni,nj->ij",w,b,b)
            history.append(float(total_ll))
            objectives.append(float(total_ll-penalty(means[0],scale)))
            if len(history)>1 and abs(objectives[-1]-objectives[-2]) < config.tolerance*(1+abs(objectives[-2])):
                converged=True
                break
            # Keep parameters and posterior from the same E-step at the limit.
            if iteration+1==config.max_iter:
                break
            for k in range(fitted_components):
                if nk[k]<1:continue
                moment=first[k]/nk[k]
                mu=moment
                if k==0:
                    # Conditional MAP update using the previous intrinsic
                    # precision. Unreferenced dimensions have zero prior weight.
                    inv=np.linalg.inv(covs[k])
                    mu=np.linalg.solve(nk[k]*inv+np.diag(precision),inv@first[k]+precision*target)
                means[k]=mu
                covs[k]=positive(second[k]/nk[k]-np.outer(moment,moment)+np.outer(moment-mu,moment-mu),1e-5)
            weights=np.maximum(nk,1e-8)/n;weights/=weights.sum()
            opt=minimize_scalar(lambda a:-np.sum(p*spatial_log(r,x,ypos,a,R,config.tail_fraction,gradient)[0])
                                +penalty(means[0],a),bounds=(R/1000,2*R),method="bounded")
            scale=float(opt.x)
            field_weight=1-p
            optg=minimize(lambda g:-np.sum(field_weight*np.log(np.maximum(1+g[0]*x/R+g[1]*ypos/R,1e-9))),
                          gradient,method="SLSQP",bounds=[(-.9,.9),(-.9,.9)],
                          constraints=[{"type":"ineq","fun":lambda g:.9-np.linalg.norm(g)}])
            if optg.success:gradient=optg.x
        review=review_identity(means[0]*scales,covs[0]*np.outer(scales,scales),scale,R,refs,config,
                               effective=float(p.sum()),selected=int((p>=config.probable).sum()),
                               converged=converged,rv_support=float(p[observed[:,3]].sum()) if d>3 else None)
        return {"probability":p,"means":means,"intrinsic_covariance":covs,
                "weights":weights,"scale_deg":scale,"field_gradient":gradient,"log_likelihood":history,
                "iterations":len(history),"converged":converged,"complete_cases":int(observed.all(axis=1).sum()),
                "background_control_count":int(control.sum()),"background_fixed_from_control":fixed_background,
                "start":label,"initial_center":initial*scales,"objective":objectives[-1],"identity_check":review}

    fits=[attempt("literature" if known.any() else "compact_core",anchors,initial_sigma,spatial),
          attempt("central_motion_peak",core,initial_sigma*2,min(2*spatial,R/2))]
    viable=[fit for fit in fits if not fit["identity_check"]["errors"]]
    winner=max(viable or fits,key=lambda item:item["objective"])
    diagnostics=[{key:fit[key] for key in ("start","initial_center","objective","iterations","converged")}
                 | {"check":dict(fit["identity_check"])} for fit in fits]
    overlap=None
    if len(viable)==2:
        a,b=[fit["probability"]>=config.probable for fit in viable]
        overlap=float(np.sum(a&b)/max(np.sum(a|b),1))
        if overlap<config.min_start_overlap:
            winner["identity_check"]={**winner["identity_check"],"status":"failed_scientific_check",
                                      "errors":["ambiguous_starts"]}
    if not fixed_background:
        winner["identity_check"]["warnings"]=[*winner["identity_check"]["warnings"],"no_control"]
    if len(viable)==1:
        winner["identity_check"]["warnings"]=[*winner["identity_check"]["warnings"],"single_start"]
    winner.update(local_control_count=local_count,extra_control_component=K>config.field_components+1,
                  starts=diagnostics,prior_widths=dict(zip(FEATURES,widths*scales)),references=refs)
    winner["identity_check"].update(start_overlap=overlap,selected_start=winner["start"],references=refs)
    return winner


def categories(p,sufficient,config):
    result=np.full(len(p),"uncertain",dtype=object)
    result[p<=config.field]="high_probability_field"
    result[(p>config.field)&(p<config.probable)]="probable_field"
    result[p>=config.probable]="probable_member"
    result[p>=config.high]="high_probability_member"
    result[~sufficient]="insufficient_data"
    return result


def comparison_diagnostics(data,model,config):
    import time
    started=time.perf_counter();n=len(data)
    result={"p_gmm":np.full(n,np.nan),"hdbscan_label":np.full(n,-2,dtype=np.int64)}
    y,_,observed,_,_=covariance(data,["pmra","pmdec","parallax"])
    ci=np.flatnonzero(observed.all(axis=1))
    if len(ci)<config.min_fit_stars or "means" not in model:
        return result,{"status":"insufficient_complete_astrometry","complete_cases":len(ci)}
    values=y[ci]
    gmm=GaussianMixture(config.field_components+1,random_state=config.random_seed,n_init=2).fit(values)
    cluster=np.argmin(np.sum((gmm.means_-np.asarray(model["means"])[0,:3])**2,axis=1))
    result["p_gmm"][ci]=gmm.predict_proba(values)[:,cluster]
    gmm_seconds=time.perf_counter()-started
    standard=np.maximum(np.std(values,axis=0),1e-3)
    minimum=config.hdbscan_min_cluster_size or max(20,int(np.sqrt(len(ci))))
    # Density neighbourhood size is independent of the minimum group size.
    # Letting sklearn default min_samples to sqrt(N) stores O(N sqrt(N))
    # neighbours and exhausted memory on the million-source real experiment.
    from sklearn.cluster import HDBSCAN
    labels=HDBSCAN(min_cluster_size=minimum,min_samples=config.hdbscan_min_samples,
        n_jobs=1,copy=True).fit_predict(values/standard)
    result["hdbscan_label"][ci]=labels
    return result,{"status":"complete","complete_cases":len(ci),"gmm_seconds":gmm_seconds,
        "hdbscan_seconds":time.perf_counter()-started-gmm_seconds,
        "hdbscan_min_samples":config.hdbscan_min_samples,"hdbscan_min_cluster_size":minimum,
        "scope":"All complete astrometric cases; no row cap or subsampling. Labels are not posterior probabilities."}


def determine(data,region,config=None,seed_mean=None,*,comparisons=False,references=None):
    config=config or MembershipConfig()
    features=["pmra","pmdec","parallax"]
    n=len(data)
    rv=np.asarray(data.get("radial_velocity",np.full(n,np.nan)),float)
    rv_err=np.asarray(data.get("radial_velocity_error",np.full(n,np.nan)),float)
    if 'xd' in config.models and config.use_rv and (np.isfinite(rv)&np.isfinite(rv_err)&(rv_err>0)).sum()>=max(20,config.field_components*5):
        features.append("radial_velocity")
    y,c,obs,invalid,missing_corr=covariance(data,features)
    c[:,0,0]+=config.pm_systematic_masyr**2;c[:,1,1]+=config.pm_systematic_masyr**2
    c[:,2,2]+=config.parallax_systematic_mas**2
    enough=obs[:,:2].all(axis=1)
    # Sources without two measured proper motions are retained; their spatial
    # prior is not reported as an informative membership probability.
    ensemble={"selected":list(config.models),"rule":"arithmetic_mean_of_finite_selected_scores",
              "models":{},"counts":{"0":n}}
    feature_codes=obs.astype(np.uint8) @ (1 << np.arange(len(features)))
    labels=[json.dumps([f for j,f in enumerate(features) if bits & (1<<j)]) for bits in range(1<<len(features))]
    @lru_cache(maxsize=512)
    def unreliable(raw):
        return json.loads(raw).get("unreliable_astrometry")
    @lru_cache(maxsize=512)
    def limitations_json(values):
        return json.dumps(values)
    quality=np.asarray(data["quality_json"])
    ambiguous=np.asarray(data["association_ambiguous"])
    output={"p_member":np.full(n,np.nan),"models_scored":np.zeros(n,dtype=np.int16),
            **{fast_models.COLUMNS[key]:np.full(n,np.nan) for key in config.models},
            "features_json":[labels[k] for k in feature_codes],"limitations_json":[[] for _ in range(n)]}
    for i in range(n):
        if invalid[i]:output["limitations_json"][i].append("invalid_covariance")
        if missing_corr[i]:output["limitations_json"][i].append("missing_correlations_diagonal_approximation")
        if unreliable(quality[i]):
            output["limitations_json"][i].append("Gaia_unreliable_astrometry")
        if ambiguous[i]:output["limitations_json"][i].append("ambiguous_source_association")
    ix=np.flatnonzero(enough)
    if len(ix)<max(config.min_fit_stars,config.field_components+1 if "xd" in config.models else 1):
        output.update(category=np.full(n,"insufficient_data"),model={
            "status":"insufficient_fit_sample","ensemble":ensemble,"features":features,"config":asdict(config),"algorithm":ALGORITHM,
            "identity_check":{"status":"failed_scientific_check","errors":["insufficient_fit_sample"]}})
        output["limitations_json"]=[limitations_json((*v,"insufficient_fit_sample")) for v in output["limitations_json"]]
        return output
    fit={}
    details=ensemble["models"]
    predictions={}
    if "xd" in config.models:
        start=perf_counter()
        # Fit latent distributions in dimensionless units for numerical stability.
        scales=SCALES[:len(features)].copy()
        ys=y/scales;cs=c/scales[None,:,None]/scales[None,None,:]
        seed=None
        if seed_mean is not None:
            seed=np.array([seed_mean.get(f,np.nan) for f in features])/scales
            if not np.isfinite(seed).any():seed=None
        r=np.asarray(data["radius_deg"],float);x=np.asarray(data["x_deg"],float);yp=np.asarray(data["y_deg"],float)
        fit=fit_xd(ys[ix],cs[ix],obs[ix],r[ix],x[ix],yp[ix],region["radius_deg"],config,seed,references=references)
        xd=fit.pop("probability")
        errors=fit["identity_check"]["errors"]
        details["xd"]={"errors":errors,"seconds":perf_counter()-start}
        if not errors:
            predictions["xd"]=output["p_astrometry"]
            predictions["xd"][ix]=xd
            if comparisons:
                diagnostic,metadata=comparison_diagnostics(data,fit,config)
                output.update(diagnostic);fit["comparisons"]=metadata
        fit.update(feature_scales=scales,xd_method="two-start XD, Gaussian centre priors and spatial Plummer profile")
    trees=[k for k in config.models if k!="xd"]
    if trees:
        start=perf_counter()
        estimates,stats,info=fast_models.predict(data,region,references,obs[:,:3].all(axis=1),trees,config)
        predictions.update(estimates)
        details.update(stats)
        ensemble["trees"]={**info,"total_seconds":perf_counter()-start}
    total=np.zeros(n)
    count=output["models_scored"]
    for name in config.models:
        if name in predictions:
            p=predictions[name]
            valid=np.isfinite(p)
            output[fast_models.COLUMNS[name]]=p
            total[valid]+=p[valid]
            count[valid]+=1
        details[name]["scored"]=int(np.isfinite(output[fast_models.COLUMNS[name]]).sum())
    np.divide(total,count,out=output["p_member"],where=count>0)
    ensemble["counts"]={str(k):int(v) for k,v in zip(*np.unique(count,return_counts=True))}
    rejected=not predictions
    if "xd" not in predictions and trees:
        if "identity_check" in fit:
            fit["xd_check"]=fit["identity_check"]
        fit["identity_check"]={"status":"failed_scientific_check" if rejected else "plausible_unvalidated",
            "errors":sorted({e for d in details.values() for e in d["errors"]}) if rejected else [],
            "warnings":[] if rejected else ["tree_checks_only"],"references":references or {}}
    if not rejected and len(predictions)<len(config.models):
        fit["identity_check"]["warnings"].append("skipped_model")
    fit.update(features=features,config=asdict(config),ensemble=ensemble,
               status="failed_scientific_check" if rejected else "fitted_unvalidated",
               algorithm=ALGORITHM,method="arithmetic mean of available selected membership scores")
    output["model"]=fit
    if config.use_cmd and "xd" in predictions:
        from .photometry import cmd_diagnostic
        phot,phot_model=cmd_diagnostic(data,output["p_astrometry"],cap=config.cmd_log_bayes_cap,seed=config.random_seed)
        output["p_with_cmd"]=phot
        phot_model["contributes_to_p_member"]=False
        fit["photometric_model"]=phot_model
        for i in np.flatnonzero(np.isfinite(phot)):
            output["limitations_json"][i].append("CMD_conditional_independence_unvalidated")
    if fit.get("converged") is False:
        for i in ix:output["limitations_json"][i].append("EM_not_converged")
    for i in np.flatnonzero(count):
        output["limitations_json"][i].extend(["probability_not_externally_calibrated",*fit["identity_check"]["warnings"]])
    if trees:
        for i in np.flatnonzero(enough & ~obs[:,2]):
            output["limitations_json"][i].append("trees_require_measured_parallax")
    for i in np.flatnonzero((count>0)&(count<len(config.models))):
        output["limitations_json"][i].append("partial_model_coverage")
    output["category"]=categories(output["p_member"],enough if rejected else count>0,config)
    if rejected:
        for i in ix:output["limitations_json"][i].extend(["failed_scientific_check",*fit["identity_check"]["errors"]])
    output["limitations_json"]=[limitations_json(tuple(v)) for v in output["limitations_json"]]
    return output
