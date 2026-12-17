from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from scipy.optimize import minimize,brentq
from scipy.special import logsumexp

from .cluster_identity import ALGORITHM,select_references,summary
from .membership import MembershipConfig,determine
from .fast_models import BUNDLE
from .storage import replace_file, atomic_json,utc_now,digest_file


def serializable(value):
    if isinstance(value,dict):return {k:serializable(v) for k,v in value.items()}
    if isinstance(value,(list,tuple,np.ndarray)):return [serializable(v) for v in value]
    if isinstance(value,(bool,np.bool_)):return bool(value)
    if isinstance(value,(int,np.integer)):
        number=int(value)
        return str(number) if abs(number)>2**53 else number
    if isinstance(value,(float,np.floating)):return float(value) if np.isfinite(value) else None
    if isinstance(value,bytes):return value.decode("utf-8",errors="backslashreplace")
    return value


def weighted_scalar(values,errors,p):
    """Error-convolved Gaussian population MLE, conditional on membership."""
    values=np.asarray(values,float);errors=np.asarray(errors,float);p=np.asarray(p,float)
    valid=np.isfinite(values)&np.isfinite(errors)&(errors>0)&np.isfinite(p)&(p>0)
    v,e,w=values[valid],errors[valid],p[valid]
    if len(v)<10 or w.sum()<5:return {"status":"insufficient_data","count":len(v)}
    mu=np.sum(w*v)/w.sum()
    scale=max(np.sqrt(np.sum(w*(v-mu)**2)/w.sum()),np.median(e),1e-4)
    def objective(theta):
        variance=e*e+np.exp(2*theta[1])
        return .5*np.sum(w*(np.log(variance)+(v-theta[0])**2/variance))
    fit=minimize(objective,[mu,np.log(scale)],method="L-BFGS-B",
                 bounds=[(None,None),(np.log(1e-6),np.log(max(scale*100,1e3)))])
    if not fit.success or not np.all(np.isfinite(fit.x)):
        return {"status":"fit_not_converged","count":len(v)}
    mean,sigma=fit.x[0],np.exp(fit.x[1])
    formal=np.sqrt(1/np.sum(w/(e*e+sigma*sigma)))
    # Profile-likelihood dispersion interval; does not include membership,
    # spatial covariance, unresolved binaries or population-model uncertainty.
    def profile(s):
        inv=w/(e*e+s*s);m=np.sum(inv*v)/inv.sum()
        return .5*np.sum(w*(np.log(e*e+s*s)+(v-m)**2/(e*e+s*s)))
    best=profile(sigma)
    target=lambda s:2*(profile(s)-best)-1
    lower=brentq(target,0,sigma) if target(0)>0 and sigma>1e-6 else 0.
    bound=max(scale,sigma*2,1e-3)
    while target(bound)<0:bound*=2
    upper=brentq(target,sigma,bound)
    return {"status":"conditional_fit","count":len(v),
            "effective_members":float(w.sum()),"mean":float(mean),"mean_formal_error":float(formal),
            "intrinsic_dispersion":float(sigma),"dispersion_lower":float(lower),
            "dispersion_upper":float(upper),
            "limitations":["Intervals conditional on fitted membership and Gaussian population.",
                "Unresolved binaries and spatially correlated Gaia systematics are not included."]}


def rotation_plane(data,p):
    v=np.asarray(data.radial_velocity,float);e=np.asarray(data.radial_velocity_error,float)
    valid=np.isfinite(v)&np.isfinite(e)&(e>0)&np.isfinite(p)&(p>=.5)
    valid &= np.isfinite(np.asarray(data.x_deg,float)) & np.isfinite(np.asarray(data.y_deg,float))
    if valid.sum()<30:return {"status":"insufficient_RVs","count":int(valid.sum())}
    x=np.c_[np.ones(valid.sum()),data.x_deg[valid],data.y_deg[valid]]
    scalar=weighted_scalar(v[valid],e[valid],p[valid])
    if "intrinsic_dispersion" not in scalar:return scalar
    w=p[valid]/(e[valid]**2+scalar["intrinsic_dispersion"]**2)
    information=x.T@(w[:,None]*x)
    if np.linalg.cond(information)>1e10:return {"status":"ill_conditioned_geometry"}
    cov=np.linalg.inv(information);beta=cov@(x.T@(w*v[valid]))
    return {"status":"apparent_RV_gradient","count":int(valid.sum()),"coefficients":beta,
            "coefficient_covariance":cov,"units":["km/s","km/s/deg","km/s/deg"],
            "limitations":["Apparent plane gradient is not an intrinsic rotation measurement.",
              "Perspective motion, field gradients and binary RVs require independent treatment."]}


def radial_profile(data,p,R,bins=20):
    edges=R*np.sqrt(np.linspace(0,1,bins+1))
    rows=[];r=np.asarray(data.radius_deg,float);p=np.nan_to_num(p)
    for i,(lo,hi) in enumerate(zip(edges[:-1],edges[1:])):
        mask=(r>=lo)&((r<=hi) if i==bins-1 else (r<hi))
        n=int(mask.sum());area=np.pi*(hi*hi-lo*lo)*3600
        rows.append({"inner_arcmin":lo*60,"outer_arcmin":hi*60,"area_arcmin2":area,
                     "gaia_detected":n,"weighted_members":float(p[mask].sum()),
                     "density_detected":n/area,"density_members":float(p[mask].sum()/area),
                     "member_count_conditional_error":float(np.sqrt(np.sum(p[mask]*(1-p[mask])))),
                     "pm_fraction":float(np.mean(np.isfinite(data.pmra[mask])&np.isfinite(data.pmdec[mask]))) if n else None,
                     "bp_rp_fraction":float(np.mean(np.isfinite(data.phot_bp_mean_mag[mask])&np.isfinite(data.phot_rp_mean_mag[mask]))) if n else None,
                     "ruwe_over_1_4_fraction":float(np.mean(data.ruwe[mask]>1.4)) if n else None,
                     "crowded_pipeline_fraction":float(np.mean(data.astrometric_table[mask]=="crowded_field_source")) if n else None})
    return rows


def literature_comparison(cluster,parameters):
    rows=[]
    for lit in cluster["literature"]:
        derived=parameters.get(lit["parameter"])
        value=derived.get("value") if derived else None
        rows.append({"parameter":lit["parameter"],"computed":value,"literature":lit["value"],
                     "difference":value-lit["value"] if value is not None and lit["value"] is not None else None,
                     "unit":lit["unit"],"bibcode":lit["bibcode"],"catalogue_source":lit["source_id"],
                     "literature_uncertainty":lit["uncertainty"],"original_json":lit["original_json"],
                     "possible_causes":"selection, calibration, reference epoch, method, crowding; no superiority inferred" if value is not None else None})
    return rows


def analyse(research,run):
    started=time.perf_counter();folder=Path(run["folder"])
    import hashlib,platform,importlib.metadata,zipfile
    config=MembershipConfig(**run["config"]["model"])
    files=sorted(Path(__file__).parent.glob("*.py"))
    if set(config.models)-{"xd"}:
        files.append(BUNDLE)
    implementation=hashlib.sha256()
    for source in files:
        implementation.update(source.name.encode());implementation.update(source.read_bytes())
    with zipfile.ZipFile(folder/"implementation-source.zip","w",compression=zipfile.ZIP_DEFLATED) as snapshot:
        for source in files:snapshot.write(source,"gcrp/"+source.name)
    atomic_json(folder/"implementation.json",{"source_sha256":implementation.hexdigest(),
        "python":platform.python_version(),"platform":platform.platform(),
        "packages":{name:importlib.metadata.version(name) for name in ("numpy","scipy","scikit-learn","pyarrow","astropy","hdbscan")}})
    data=pq.read_table(folder/"normalized.parquet").to_pandas()
    cluster=json.loads((folder/"catalogue_snapshot.json").read_text())
    literature=select_references(cluster["literature"])
    normalized_hash=digest_file(folder/"normalized.parquet")
    normalization=folder/"normalization.json"
    if normalization.exists():
        expected=json.loads(normalization.read_text(encoding="utf-8")).get("sha256")
        if expected and expected!=normalized_hash:
            raise ValueError("Normalized data changed since ingestion")
    primary_inputs={
        "normalized_sha256":normalized_hash,
        "membership_sha256":digest_file(Path(__file__).with_name("membership.py")),
        "fast_models_sha256":digest_file(Path(__file__).with_name("fast_models.py")),
        "trees_sha256":digest_file(BUNDLE) if BUNDLE in files else None,
        "cluster_identity_sha256":digest_file(Path(__file__).with_name("cluster_identity.py")),
        "photometry_sha256":digest_file(Path(__file__).with_name("photometry.py")),
        "model":asdict(config),"region":run["config"]["region"],"literature_seed":literature,
    }
    primary_key=hashlib.sha256(json.dumps(primary_inputs,sort_keys=True).encode()).hexdigest()
    primary_path=folder/"primary_membership.parquet";checkpoint=folder/"primary_checkpoint.json"
    cached=False;primary_started=time.perf_counter()
    if checkpoint.exists():
        saved=json.loads(checkpoint.read_text())
        cached=saved["key"]==primary_key and primary_path.exists()
        if cached:
            if digest_file(primary_path)!=saved["membership_sha256"] or digest_file(folder/"primary_model.json")!=saved["model_sha256"]:
                raise ValueError("Primary membership checkpoint was modified")
            membership=pd.read_parquet(primary_path);model=json.loads((folder/"primary_model.json").read_text())
    if not cached:
        atomic_json(folder/"analysis_progress.json",{"stage":"primary_membership","started_at":utc_now(),"sources":len(data)})
        result=determine(data,run["config"]["region"],config,references=literature,comparisons=False)
        model=result.pop("model")
        membership=pd.DataFrame({"source_id":data.source_id,**result})
        partial=primary_path.with_suffix(".parquet.part")
        pq.write_table(pa.Table.from_pandas(membership,preserve_index=False),partial,compression="zstd");replace_file(partial, primary_path)
        atomic_json(folder/"primary_model.json",serializable(model))
        saved={"key":primary_key,"created_at":utc_now(),"membership_sha256":digest_file(primary_path),
            "model_sha256":digest_file(folder/"primary_model.json"),"primary_runtime_seconds":time.perf_counter()-primary_started}
        atomic_json(checkpoint,saved)
    ready_at=utc_now()
    atomic_json(folder/"analysis_progress.json",{"stage":"comparison_methods","sources":len(data),
        "primary_checkpoint_ready":True,"updated_at":ready_at})
    primary_ready_seconds=time.perf_counter()-started
    review=model["identity_check"]
    rejected=review["status"]=="failed_scientific_check"
    comparison_metadata={"status":"optional_diagnostics_not_requested"}
    atomic_json(folder/"analysis_progress.json",{"stage":"summary","sources":len(data),
        "primary_checkpoint_ready":True,"updated_at":utc_now()})
    model["comparisons"]=comparison_metadata
    membership["algorithm"]=ALGORITHM;membership["run_id"]=run["id"]
    path=folder/"membership.parquet"
    partial=path.with_suffix(".parquet.part")
    pq.write_table(pa.Table.from_pandas(membership,preserve_index=False),partial,compression="zstd");replace_file(partial, path)
    atomic_json(folder/"model.json",serializable(model))
    p=np.asarray(membership.p_member,float)
    parameters={};scalar={}
    for feature,unit in (("pmra","mas/yr"),("pmdec","mas/yr"),("parallax","mas"),("radial_velocity","km/s")):
        fit=weighted_scalar(data[feature],data[feature+"_error"],p);scalar[feature]=fit
        if "mean" in fit:
            parameters[feature]={"value":fit["mean"],"lower":fit["mean"]-fit["mean_formal_error"],
                "upper":fit["mean"]+fit["mean_formal_error"],"unit":unit,"origin":"model_estimate",
                "method":"error-convolved conditional Gaussian MLE","limitations":fit["limitations"]}
    observed=float(np.nansum(p));conditional_error=float(np.sqrt(np.nansum(p*(1-p))))
    if np.isfinite(p).any():
        parameters["observed_member_expectation"]={"value":observed,"lower":max(0,observed-conditional_error),
            "upper":observed+conditional_error,"unit":"detected sources","origin":"model_estimate",
            "method":"sum of membership estimates","limitations":["Conditional label uncertainty only; not the total cluster population."]}
    profile=radial_profile(data,p,run["config"]["region"]["radius_deg"])
    if rejected:
        for row in profile:
            for field in ("weighted_members","density_members","member_count_conditional_error"):
                row[field]=None
    pd.DataFrame(profile).to_csv(folder/"radial_profile.csv",index=False)
    comparison=literature_comparison(cluster,parameters)
    pd.DataFrame(comparison).to_csv(folder/"literature_comparison.csv",index=False)
    color=data.phot_bp_mean_mag-data.phot_rp_mean_mag
    photometry={"sources_with_CMD":int((np.isfinite(color)&np.isfinite(data.phot_g_mean_mag)).sum()),
        "sources_missing_BP_or_RP":int((~np.isfinite(color)).sum()),
        "limitations":["Observed CMD is not dereddened; absolute HR diagram requires a distance and extinction model.",
           "No automatic evolutionary-branch, blue-straggler or multiple-population discovery is asserted."]}
    report={"run_id":run["id"],"created_at":utc_now(),"status":"failed_scientific_check" if rejected else "analysed_unvalidated",
        "membership_sha256":digest_file(path),
        "sources":len(data),"algorithm":ALGORITHM,"identity_check":review,
        "ensemble":model["ensemble"],"membership_counts":membership.category.value_counts().to_dict(),"parameters":parameters,
        "kinematics":scalar,"apparent_rotation":rotation_plane(data,p),"photometry":photometry,
        "model_status":model["status"],"model_converged":model.get("converged"),"model_iterations":model.get("iterations"),
        "comparison_methods":comparison_metadata,"primary_checkpoint_reused":cached,
        "runtime_seconds":time.perf_counter()-started+(saved["primary_runtime_seconds"] if cached else 0),
        "primary_runtime_seconds":saved["primary_runtime_seconds"],
        "primary_available_at":ready_at,"primary_available_seconds":primary_ready_seconds,
        "inputs":{"normalized_sha256":normalized_hash,"config":run["config"]},
        "not_estimated":{
          "distance_from_Gaia":"DR4 zero-point and spatial covariance calibration not validated; literature distances retained separately.",
          "age":"Requires a versioned isochrone grid, extinction, selection and photometric calibration.",
          "dynamical_mass":"Requires a dynamical model, distance, binary treatment and completeness calibration.",
          "cluster_metallicity":"Gaia per-star AP retained; no calibrated cluster abundance likelihood yet.",
          "population_completeness":"Requires independent deeper imaging/artificial-star completeness tests.",
          "tidal_tails":"Observed outskirts retained; Galactic-field modelling and orbit validation required."},
        "limitations":["Exploratory estimates lack external calibration. Tree models learn published estimates in other fields and may share systematic errors.",
            "Conditional uncertainties exclude model selection and unknown DR4 spatial systematics.",
            "No statement of full scientific validation is made."]}
    datasets=json.loads((folder/"datasets.json").read_text())
    from .ingest import POSITIONAL
    report["ingestion_scope"]={"positional_tables":list(datasets["positional"]),
        "positional_tables_not_yet_included":sorted(set(POSITIONAL)-set(datasets["positional"])),
        "TAP_products":list(datasets["products"]),"delivery_products":list(datasets["delivery"])}
    report["limitations"].append(summary(review))
    report["limitations"].extend(datasets.get("limitations",[]))
    report["ingestion_issues"]=datasets.get("issues",[])
    if any(m["status"]!="complete" for group in ("positional","products") for m in datasets[group].values()):
        report["limitations"].append("Some source/product families were not retrieved; the retained sample and source associations are incomplete.")
    with research.store.connection() as db:
        db.execute("UPDATE research_runs SET algorithm=? WHERE id=?",(ALGORITHM,run["id"]))
        db.execute("DELETE FROM cluster_parameters WHERE run_id=?",(run["id"],))
        for name,param in parameters.items():
            db.execute("INSERT INTO cluster_parameters VALUES (?,?,?,?,?,?,?,?,?)",
                (run["id"],name,param["value"],param["lower"],param["upper"],param["unit"],
                 param["method"],param["origin"],json.dumps(param["limitations"])))
    atomic_json(folder/"report.json",serializable(report))
    atomic_json(folder/"analysis_progress.json",{"stage":"complete","completed_at":utc_now(),"sources":len(data)})
    return serializable(report)
