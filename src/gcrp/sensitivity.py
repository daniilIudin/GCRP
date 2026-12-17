from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .storage import atomic_json,digest_file,utc_now


DEFAULT_VARIANTS=({"field_components":2},{"field_components":4},{"random_seed":7})


def sensitivity(research,run_id,variants=DEFAULT_VARIANTS):
    """Versioned refits of identical measurements, without reference labels."""
    parent=research.get(run_id);folder=Path(parent["folder"])
    if not (folder/"membership.parquet").exists():raise ValueError("Analyse the parent sample first")
    specification={"parent_run_id":run_id,"variants":list(variants),
        "normalized_sha256":digest_file(folder/"normalized.parquet"),
        "parent_membership_sha256":digest_file(folder/"membership.parquet"),
        "analysis_source_sha256":digest_file(Path(__file__).with_name("membership.py"))}
    key=hashlib.sha256(json.dumps(specification,sort_keys=True).encode()).hexdigest()[:20]
    root=folder/"sensitivity"/key;root.mkdir(parents=True,exist_ok=True)
    path=root/"manifest.json"
    report=json.loads(path.read_text()) if path.exists() else {**specification,"created_at":utc_now(),"runs":[],"status":"in_progress"}
    if report["status"]=="complete":return report
    primary=pd.read_parquet(folder/"membership.parquet",columns=["source_id","p_member"])
    probabilities=[primary.p_member.to_numpy()]
    for i,change in enumerate(variants):
        if i<len(report["runs"]):run=research.get(report["runs"][i]["run_id"])
        else:
            config={**parent["config"]["model"],**change}
            run=research.clone_analysis(run_id,config)
            report["runs"].append({"run_id":run["id"],"changes":change});atomic_json(path,report)
        fit=research.analyse(run["id"])
        values=pd.read_parquet(Path(run["folder"])/"membership.parquet",columns=["source_id","p_member"])
        aligned=primary[["source_id"]].merge(values,on="source_id",validate="one_to_one")
        probability=aligned.p_member.to_numpy();probabilities.append(probability)
        good=np.isfinite(primary.p_member)&np.isfinite(probability)
        delta=np.abs(primary.p_member.to_numpy()[good]-probability[good])
        report["runs"][i].update(runtime_seconds=fit["runtime_seconds"],common_scored=int(good.sum()),
            median_absolute_P_change=float(np.median(delta)) if len(delta) else None,
            percentile95_absolute_P_change=float(np.quantile(delta,.95)) if len(delta) else None,
            high_probability_selection_changed=int(np.sum((primary.p_member.to_numpy()[good]>=.9)!=(probability[good]>=.9))))
        atomic_json(path,report)
        print(json.dumps(report["runs"][i]),flush=True)
    matrix=np.stack(probabilities,axis=1);valid=np.isfinite(matrix);count=valid.sum(axis=1)
    average=np.divide(np.nansum(matrix,axis=1),count,out=np.full(len(matrix),np.nan),where=count>0)
    minimum=np.where(count>0,np.min(np.where(valid,matrix,np.inf),axis=1),np.nan)
    maximum=np.where(count>0,np.max(np.where(valid,matrix,-np.inf),axis=1),np.nan)
    stability=pd.DataFrame({"source_id":primary.source_id,"models_scored":count,
        "p_min":minimum,"p_max":maximum,"p_mean":average,"p_range":maximum-minimum})
    stability.to_parquet(root/"source_stability.parquet",index=False)
    report.update(status="complete",completed_at=utc_now(),source_stability_path=str(root/"source_stability.parquet"),
        limitations=["Ranges describe these model choices only; they are not Bayesian credible intervals or a complete error budget.",
            "M3 is a development object. These diagnostics do not constitute a new blind validation.",
            "No individual external membership labels are used for these refits."])
    atomic_json(path,report);return report
