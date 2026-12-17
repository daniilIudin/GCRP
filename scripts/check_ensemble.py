"""Read-only validation of saved GCRP membership tables, without any Gaia requests."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd

from gcrp.cluster_identity import select_references
from gcrp.fast_models import COLUMNS
from gcrp.membership import MembershipConfig, determine
from gcrp.storage import digest_file
from gcrp.validation import evaluate


def check(folder,reference=None,repeat_trees=False):
    config=json.loads((folder/"config.json").read_text(encoding="utf-8"))
    model=MembershipConfig(**config["model"])
    columns=[COLUMNS[k] for k in model.models]
    path=folder/"membership.parquet"
    frame=pd.read_parquet(path,columns=["source_id","models_scored","p_member",*columns])
    if frame.source_id.duplicated().any():
        raise ValueError("Duplicate source IDs")
    scores=frame[columns]
    np.testing.assert_allclose(frame.p_member,scores.mean(axis=1),rtol=1e-13,equal_nan=True)
    np.testing.assert_array_equal(frame.models_scored,scores.count(axis=1))
    if ((scores<0)|(scores>1)).any().any():
        raise ValueError("Invalid probability")
    result={"membership_sha256":digest_file(path),"checked_rows":len(frame),"models":model.models}
    if reference:
        ref=pd.read_parquet(reference)
        result["reference_sha256"]=digest_file(reference)
        result["test"]={}
        for label in [*columns,"p_member"]:
            predicted=frame[["source_id",label]].rename(columns={label:"p_member"})
            stats,_=evaluate(predicted,ref,threshold=model.high)
            result["test"][label]=stats
    if repeat_trees:
        trees=[k for k in model.models if k!="xd"]
        if not trees:
            raise ValueError("No tree estimates in the saved run")
        data=pd.read_parquet(folder/"normalized.parquet")
        np.testing.assert_array_equal(frame.source_id,data.source_id)
        snapshot=json.loads((folder/"catalogue_snapshot.json").read_text(encoding="utf-8"))
        refs=select_references(snapshot["literature"])
        model=MembershipConfig(**{**config["model"],"models":trees})
        t=time.perf_counter()
        output=determine(data,config["region"],model,references=refs)
        result["repeat_tree_seconds"]=time.perf_counter()-t
        for key in trees:
            col=COLUMNS[key]
            np.testing.assert_allclose(frame[col],output[col],atol=1e-12,rtol=0,equal_nan=True)
    return result


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder",type=Path)
    cli.add_argument("--reference",type=Path,help="Matched one-to-one reference Parquet with test split")
    cli.add_argument("--repeat-trees",action="store_true")
    args=cli.parse_args()
    print(json.dumps(check(args.folder,args.reference,args.repeat_trees),indent=2,allow_nan=False))
