from __future__ import annotations

import json
import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
from astropy.coordinates import SkyCoord,search_around_sky
import astropy.units as u

from .geometry import offsets
from .storage import atomic_json,digest_file,utc_now
from .validation import split_spatial,validate_run


def hugs_comparison(research,run_id,catalogue_path,radius_arcsec=.2,evaluation_role="development_audit"):
    run=research.get(run_id);folder=Path(run["folder"])
    # Column numbering follows the retained header of HUGS method-1 v1.
    original=pd.read_csv(catalogue_path,sep=r"\s+",comment="#",header=None,
            usecols=[20,21,26,27,32,33,34,35],dtype={35:str})
    original.columns=["F606W","F606W_rms","F814W","F814W_rms","membership_percent","ra","dec","hst_id"]
    if not original.membership_percent.between(-1,100).all():
        raise ValueError("HUGS membership percentage outside documented convention")
    original["reference_probability"]=original.membership_percent.where(original.membership_percent>=0)/100
    for name in ("F606W","F814W"):
        original[name]=original[name].where(original[name]>0)
    region=run["config"]["region"]
    x,y,r=offsets(original.ra.to_numpy(),original.dec.to_numpy(),region["ra"],region["dec"])
    original["radius_arcmin"]=r*60
    reference=split_spatial(original[r<=region["radius_deg"]].copy().reset_index(drop=True))
    gaia=pd.read_parquet(folder/"normalized.parquet")
    from .crossmatch import match_hugs
    cluster=json.loads((folder/"catalogue_snapshot.json").read_text())
    motion={p["parameter"]:p["value"] for p in cluster["literature"] if p["parameter"] in ("pmra","pmdec") and p["value"] is not None}
    matched,candidates,matching=match_hugs(reference,gaia,(motion.get("pmra",0.),motion.get("pmdec",0.)),radius_arcsec=radius_arcsec)
    reference["gaia_recovered"]=False
    reference.loc[matched.hst_index,"gaia_recovered"]=True
    labels=reference.iloc[matched.hst_index].copy().reset_index(drop=True)
    labels["source_id"]=gaia.source_id.iloc[matched.gaia_index].to_numpy()
    labels["match_separation_arcsec"]=matched.separation_arcsec.to_numpy()
    labels["counterpart_probability"]=matched.counterpart_probability.to_numpy()
    key=hashlib.sha256((digest_file(Path(catalogue_path))+digest_file(folder/"normalized.parquet")+json.dumps(matching,sort_keys=True)).encode()).hexdigest()[:16]
    root=folder/"references"/"hugs-v1"/key;root.mkdir(parents=True,exist_ok=True)
    labels.to_parquet(root/"matched_reference.parquet",index=False)
    reference.to_parquet(root/"recovery_sample.parquet",index=False)
    candidates.to_parquet(root/"all_candidates.parquet",index=False)
    # Recovery fraction of this actual HST catalogue, not a claim that HST is
    # complete or that its F606W magnitude is the Gaia G passband.
    bins=[]
    for lo,hi in zip(np.arange(12,27),np.arange(13,28)):
        for rlo,rhi in zip([0,.5,1,2],[.5,1,2,10]):
            sample=reference[(reference.F606W>=lo)&(reference.F606W<hi)&
                             (reference.radius_arcmin>=rlo)&(reference.radius_arcmin<rhi)]
            if not len(sample):continue
            n=len(sample);k=int(sample.gaia_recovered.sum());p=k/n
            denominator=1+1/n;centre=(p+.5/n)/denominator;half=np.sqrt(p*(1-p)/n+.25/n**2)/denominator
            bins.append({"F606W_lower":lo,"F606W_upper":hi,"radius_lower_arcmin":rlo,"radius_upper_arcmin":rhi,
                "hst_sources":n,"unique_Gaia_matches":k,"recovery_fraction":p,
                "wilson_68_lower":max(0,centre-half),"wilson_68_upper":min(1,centre+half)})
    pd.DataFrame(bins).to_csv(root/"recovery_by_radius_magnitude.csv",index=False)
    metrics=validate_run(research,run_id,root/"matched_reference.parquet",
            "HST_relative_PM_membership_independent_instrument_positions_tied_to_Gaia_DR1")
    metadata={"created_at":utc_now(),"doi":"10.17909/T9810F","source_path":str(catalogue_path),
        "evaluation_role":evaluation_role,
        "sha256":digest_file(Path(catalogue_path)),"HST_rows":len(original),"HST_rows_in_Gaia_footprint":len(reference),
        "unique_matches":len(matched),"ambiguous_pairs":len(candidates)-len(matched),
        "membership_labelled_matches":int(labels.reference_probability.notna().sum()),
        "matching_radius_arcsec":radius_arcsec,"position_epoch":2015.,"matching":matching,
        "limitations":["HST relative-PM labels are independent of Gaia PM fitting; its absolute position frame uses Gaia DR1.",
            "Reported recovery is conditional on this observed HST catalogue and footprint; HST completeness is not assumed.",
            "F606W is not Gaia G. No universal Gaia selection function or total population is inferred.",
            "Ambiguous, photometrically incompatible and low-reliability associations excluded; individual Gaia PM is not used for HST matching.",
            "Evaluation role: "+evaluation_role+"; any subsequent tuning must use a separate test sample."]}
    atomic_json(root/"manifest.json",metadata)
    return {"metadata":metadata,"membership_metrics":metrics,"recovery_bins":bins}
