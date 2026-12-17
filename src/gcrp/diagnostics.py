from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
from pathlib import Path

import pandas as pd

from .density import comparison_diagnostics
from .membership import MembershipConfig
from .storage import atomic_json,digest_file,utc_now


def compare_run(research,run_id,**overrides):
    run=research.get(run_id);folder=Path(run["folder"])
    model_path=folder/"model.json"
    if not model_path.exists():raise ValueError("Finish the primary analysis first")
    model=json.loads(model_path.read_text());config=MembershipConfig(**{**model["config"],**overrides})
    signature={"run_id":run_id,"normalized_sha256":digest_file(folder/"normalized.parquet"),
        "model_sha256":digest_file(model_path),"config":asdict(config),
        "diagnostic_source_sha256":digest_file(Path(__file__).with_name("density.py"))}
    key=hashlib.sha256(json.dumps(signature,sort_keys=True).encode()).hexdigest()[:20]
    root=folder/"diagnostics"/key;root.mkdir(parents=True,exist_ok=True)
    path=root/"manifest.json"
    if path.exists():
        previous=json.loads(path.read_text())
        if previous.get("status")=="complete":
            if digest_file(Path(previous["predictions_path"]))!=previous["predictions_sha256"]:raise ValueError("Diagnostic predictions modified")
            return previous
    atomic_json(path,{**signature,"created_at":utc_now(),"status":"running"})
    data=pd.read_parquet(folder/"normalized.parquet")
    values,metadata=comparison_diagnostics(data,model,config)
    predictions=pd.DataFrame({"source_id":data.source_id,**values})
    output=root/"predictions.parquet";predictions.to_parquet(output,index=False)
    report={**signature,"completed_at":utc_now(),"status":"complete","diagnostics":metadata,
        "predictions_path":str(output),"predictions_sha256":digest_file(output),
        "limitations":["Primary membership and its original comparisons remain immutable.",
            "These ordinary GMM scores and HDBSCAN labels do not establish calibrated probabilities."]}
    atomic_json(path,report);return report
