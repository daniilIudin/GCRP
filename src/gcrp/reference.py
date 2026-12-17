from __future__ import annotations

import io
import hashlib
import json
from pathlib import Path
import zipfile

import numpy as np
import pandas as pd
from astropy.coordinates import SkyCoord,search_around_sky
import astropy.units as u

from .storage import atomic_json,digest_file,utc_now
from .validation import split_spatial


VB_COLUMNS=("source_id","ra","dec","x","y","parallax_corrected","pmra","pmdec",
            "parallax_error","pmra_error","pmdec_error","pmra_pmdec_corr",
            "G","BP_RP","density","qflag","reference_probability")


def prepare_vb_reference(research,run_id,zip_path,member_name,radius_arcsec=.2):
    """One-to-one positional match after epoch propagation, never ID equality.

    The original EDR3 ID and probability are retained. Crowded ambiguous
    neighbours do not silently become a supposedly independent truth label.
    """
    run=research.get(run_id);folder=Path(run["folder"])
    with zipfile.ZipFile(zip_path) as archive:
        if member_name not in archive.namelist() or not member_name.startswith("catalogues/"):
            raise ValueError("Select an actual published cluster member catalogue")
        raw=archive.read(member_name)
    match_config={"matcher":"spherical_epoch_position_one_to_one_v1","radius_arcsec":radius_arcsec,
        "published_sha256":hashlib.sha256(raw).hexdigest(),"normalized_sha256":digest_file(folder/"normalized.parquet")}
    key=hashlib.sha256(json.dumps(match_config,sort_keys=True).encode()).hexdigest()[:20]
    target=folder/"references"/"vb2021-v2"/key
    if (target/"manifest.json").exists():
        return target/"matched_reference.parquet",json.loads((target/"manifest.json").read_text())
    reference=pd.read_csv(io.BytesIO(raw),sep=r"\s+",comment="#",header=None,names=VB_COLUMNS,dtype={"source_id":str})
    reference.rename(columns={"source_id":"edr3_source_id"},inplace=True)
    gaia=pd.read_parquet(folder/"normalized.parquet")
    epoch=float(np.nanmedian(gaia.ref_epoch))
    if not np.isfinite(epoch):raise ValueError("Gaia reference epoch is absent")
    dt=epoch-2016.
    coord=SkyCoord(reference.ra.to_numpy()*u.deg,reference.dec.to_numpy()*u.deg)
    propagated=coord.spherical_offsets_by(reference.pmra.to_numpy()*dt*u.mas,
                                         reference.pmdec.to_numpy()*dt*u.mas)
    current=SkyCoord(gaia.ra.to_numpy()*u.deg,gaia.dec.to_numpy()*u.deg)
    ref_ix,gaia_ix,sep,_=search_around_sky(propagated,current,radius_arcsec*u.arcsec)
    candidates=pd.DataFrame({"reference_index":ref_ix,"gaia_index":gaia_ix,"separation_arcsec":sep.arcsec})
    unique=(~candidates.reference_index.duplicated(keep=False))&(~candidates.gaia_index.duplicated(keep=False))
    matched=candidates[unique].copy()
    rows=reference.iloc[matched.reference_index].reset_index(drop=True)
    rows["source_id"]=gaia.source_id.iloc[matched.gaia_index].to_numpy()
    rows["match_separation_arcsec"]=matched.separation_arcsec.to_numpy()
    rows["match_epoch"]=epoch
    rows=split_spatial(rows)
    target.mkdir(parents=True,exist_ok=True)
    (target/"published.txt").write_bytes(raw)
    candidates.to_parquet(target/"all_positional_candidates.parquet",index=False)
    rows.to_parquet(target/"matched_reference.parquet",index=False)
    metadata={"created_at":utc_now(),"doi":"10.5281/zenodo.4891252","published_member":member_name,"matching":match_config,
        "zip_sha256":digest_file(Path(zip_path)),"published_rows":len(reference),"gaia_rows":len(gaia),
        "one_to_one_matches":len(rows),"ambiguous_pairs":len(candidates)-len(rows),
        "matching_radius_arcsec":radius_arcsec,"reference_epoch":2016.,"comparison_epoch":epoch,
        "independence":"shared_Gaia_observations_target_area_excluded_from_tree_training",
        "limitations":["EDR3 and DR4 have shared Gaia observations and systematic errors; this is a catalogue comparison.",
            "Unmatched objects are not labelled field stars; detections and astrometric selection differ.",
            "Spherical tangent offsets propagate published proper motions; acceleration/perspective effects ignored.",
            "Tree models, if selected, use VB2021 probabilities in other fields. The target area is excluded."]}
    atomic_json(target/"manifest.json",metadata)
    return target/"matched_reference.parquet",metadata


VB_URL = "https://zenodo.org/records/4891252/files/clusters.zip?download=1"
VB_SHA256 = "9eafa2e10afc031790cfe36ed8545aa6336cc87c317fab167e9cea9dacbd0748"
VB_BYTES = 118940646


def vb_archive(root):
    return Path(root)/"raw"/"validation"/"vb2021-v2"/"clusters.zip"


def verified_catalogue(root):
    """Fetch the public catalogue on demand, without Gaia credentials."""
    from .public_download import download_public
    path=vb_archive(root)
    if path.is_file():
        if digest_file(path)!=VB_SHA256:
            raise ValueError("Контрольная сумма локального clusters.zip не совпала. Файл оставлен без изменений.")
        return path
    download_public(VB_URL,path,expected_sha256=VB_SHA256,expected_size=VB_BYTES)
    atomic_json(path.with_name("manifest.json"),{"doi":"10.5281/zenodo.4891252","url":VB_URL,
                "retrieved_at":utc_now(),"sha256":VB_SHA256})
    return path


def catalogue_match(names, cluster):
    from .catalogue import normalized_name
    aliases={normalized_name(n) for n in [cluster["primary_name"],*cluster.get("aliases",[])] if isinstance(n,str)}
    choices=[]
    for name in names:
        if not name.startswith("catalogues/") or not name.endswith(".txt"):
            continue
        words=Path(name).stem.split("_")
        # Match complete name segments (NGC_104, never NGC_10).
        candidates={normalized_name(" ".join(words[:i])) for i in range(1,len(words)+1)}
        if (aliases & candidates)-{""}:
            choices.append(name)
    if len(choices)!=1:
        raise ValueError("Нет однозначного совпадения названий в каталоге. Сопоставление пропущено.")
    return choices[0]


def compare_vb_catalogue(research, run_id):
    from .validation import validate_run
    folder=Path(research.get(run_id)["folder"])
    snapshot=json.loads((folder/"catalogue_snapshot.json").read_text(encoding="utf-8"))
    path=verified_catalogue(research.store.root)
    with zipfile.ZipFile(path) as archive:
        name=catalogue_match(archive.namelist(),snapshot)
    reference,metadata=prepare_vb_reference(research,run_id,path,name)
    if not metadata["one_to_one_matches"]:
        raise ValueError("Нет однозначных совпадений по координатам. Метрики не рассчитаны.")
    return validate_run(research,run_id,reference,metadata["independence"])
