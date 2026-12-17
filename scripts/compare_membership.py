"""Offline regression on one real, frozen GCRP run. Never writes to the input."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pandas as pd

from gcrp.analysis import serializable
from gcrp.cluster_identity import select_references
from gcrp.membership import MembershipConfig, determine
from gcrp.reference import catalogue_match, prepare_vb_reference, VB_SHA256
from gcrp.storage import atomic_json, digest_file
from gcrp.validation import evaluate


def compare(run: Path, destination: Path, vb: Path, *, max_iter=None, hugs=None):
    import zipfile

    if destination.resolve().is_relative_to(run.resolve()):
        raise ValueError("Use an output directory outside the frozen research run")
    if digest_file(vb)!=VB_SHA256:
        raise ValueError("Expected Vasiliev–Baumgardt v2 clusters.zip")
    destination.mkdir(parents=True,exist_ok=False)
    def read(name):
        return json.loads((run/name).read_text(encoding="utf-8"))
    config=read("config.json")
    snapshot=read("catalogue_snapshot.json")
    model=MembershipConfig(**{**config["model"],**({"max_iter":max_iter} if max_iter else {})})
    normalized=run/"normalized.parquet"
    before=read("report.json").get("inputs",{}).get("normalized_sha256")
    checksum=digest_file(normalized)
    if before and before!=checksum:
        raise ValueError("The normalized input differs from the archived calculation")
    data=pd.read_parquet(normalized)
    predictions=determine(data,config["region"],model,comparisons=False,
                          references=select_references(snapshot["literature"]))
    current=pd.DataFrame({"source_id":data.source_id,"p_member":predictions["p_member"]})
    current.to_parquet(destination/"membership.parquet",index=False)
    previous=pd.read_parquet(run/"membership.parquet",columns=["source_id","p_member"])
    if not current.source_id.astype(str).equals(previous.source_id.astype(str)):
        raise ValueError("Input rows or their order changed")
    with zipfile.ZipFile(vb) as archive:
        member=catalogue_match(archive.namelist(),snapshot)
    shutil.copyfile(normalized,destination/"normalized.parquet")
    proxy=SimpleNamespace(get=lambda _:{"folder":str(destination)})
    reference,metadata=prepare_vb_reference(proxy,run.name,vb,member)
    entries=[(reference,metadata["independence"])]
    if hugs:
        entries.append((hugs,"HST_relative_PM"))
    report={"run":run.name,"cluster":snapshot["primary_name"],"sources":len(data),
            "previous_sha256":digest_file(run/"membership.parquet"),"normalized_sha256":checksum,
            "current_sha256":digest_file(destination/"membership.parquet"),
            "membership_model":predictions["model"],"catalogue":metadata,"checks":[]}
    for ref,name in entries:
        labels=pd.read_parquet(ref)
        check={"reference_sha256":digest_file(ref),"independence":name}
        for version,member_table in (("previous",previous),("current",current)):
            metrics,_=evaluate(member_table,labels,threshold=.9,independence=name)
            check[version]={**metrics,"high_in_full_cone":int((member_table.p_member>=.9).sum())}
        report["checks"].append(check)
    atomic_json(destination/"comparison.json",serializable(report))
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run",type=Path)
    parser.add_argument("destination",type=Path)
    parser.add_argument("vb",type=Path)
    parser.add_argument("--hugs",type=Path,help="Previously matched HST table from the same run")
    parser.add_argument("--max-iter",type=int)
    result=compare(**vars(parser.parse_args()))
    for item in result["checks"]:
        print(result["cluster"],item["independence"])
        for key in ("previous","current"):
            stats=item[key]
            print(key,stats["true_positive"],"/",stats["known_positive_including_unscored"],
                  "precision",stats["precision_among_labelled_sources"])
