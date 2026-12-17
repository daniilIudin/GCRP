from __future__ import annotations

import json
from pathlib import Path

from .archive import Archive
from .geometry import Region,default_region
from .ingest import download_region_table
from .normalize import normalize
from .reference import prepare_vb_reference
from .storage import atomic_json,utc_now
from .validation import validate_run


TARGETS=(("NGC 5272","catalogues/NGC_5272_M_3.txt","development_audit"),
         ("NGC 104","catalogues/NGC_104_47Tuc.txt","frozen_test"),
         ("NGC 5139","catalogues/NGC_5139_oCen.txt","frozen_test"),
         ("NGC 6205","catalogues/NGC_6205_M_13.txt","frozen_test"))


def real_smoke(research,settings,*,radius=None):
    """Reproducible real-data experiment, explicitly narrower than full ingest.

    Includes every gaia_source row in the footprint. The production ingestion
    still retrieves the additional positional and non-positional products.
    No result of this experiment certifies full scientific readiness.
    """
    folder=research.store.root/"experiments"/"real-smoke-v1"
    folder.mkdir(parents=True,exist_ok=True)
    path=folder/"progress.json"
    results=json.loads(path.read_text()) if path.exists() else {"created_at":utc_now(),"targets":{},
        "frozen_model":{"max_iter":150,"use_rv":False,"use_cmd":False},
        "radius_deg":radius,"status":"in_progress",
        "scope":"gaia_source-only integration experiment; no completeness or full-validation claim"}
    if results["radius_deg"]!=radius:raise ValueError("Experiment footprint cannot change on resumption")
    archive=Archive(settings,research.store)
    for name,reference,role in TARGETS:
        item=results["targets"].get(name,{})
        if item.get("state")=="complete":continue
        try:
            if "run_id" in item:run=research.get(item["run_id"])
            else:
                cluster=research.catalogue.resolve_exact(name)
                region=default_region(research.catalogue.get(cluster["id"]))
                if radius is not None:
                    region=Region(cluster["ra_deg"],cluster["dec_deg"],radius,"Explicit experiment footprint")
                run=research.create(cluster["id"],region,products=[],model=results["frozen_model"],
                                    positional=["gaia_source"],associations=False)
                item={"run_id":run["id"],"state":"downloading","evaluation_role":role}
                results["targets"][name]=item;atomic_json(path,results)
            region=Region(**run["config"]["region"])
            if not (Path(run["folder"])/"report.json").exists():research.state(run["id"],"downloading")
            manifest=download_region_table(archive,"gaia_source",region)
            datasets={"positional":{"gaia_source":manifest},"products":{},"delivery":{},
                "limitations":["Source-only experiment; additional DR4 tables are not part of this run.",
                    "Footprint includes a control annulus when literature radii permit; tidal structures are not validated."]}
            atomic_json(Path(run["folder"])/"datasets.json",datasets)
            if not (Path(run["folder"])/"normalized.parquet").exists():normalize(research,run,datasets)
            with research.store.connection() as db:
                db.execute("UPDATE clusters SET gaia_status=? WHERE id=?",("sources_available" if manifest["rows"] else "no_sources_in_footprint",run["cluster_id"]))
            report=research.analyse(run["id"])
            item.update(state="analysed",sources=report["sources"],runtime_seconds=report["runtime_seconds"])
            zip_path=research.store.root/"raw"/"validation"/"vb2021-v2"/"clusters.zip"
            if zip_path.exists():
                ref,metadata=prepare_vb_reference(research,run["id"],zip_path,reference)
                metrics=validate_run(research,run["id"],ref,metadata["independence"])
                metrics["evaluation_role"]=role
                atomic_json(Path(run["folder"])/"experiment_metrics.json",metrics)
                item["reference_comparison"]=metrics
            item["state"]="complete"
            if item.get("error_type"):
                item.setdefault("previous_interruptions",[]).append({"error_type":item.pop("error_type"),"recovered_at":utc_now()})
        except Exception as exc:
            item.update(state="interrupted",error_type=type(exc).__name__)
            if item.get("run_id"):research.state(item["run_id"],"interrupted",type(exc).__name__)
            results["targets"][name]=item
            atomic_json(path,results)
            # Retain other available targets even if one remote query fails.
            continue
        results["targets"][name]=item;atomic_json(path,results)
    results["status"]="source_only_experiment_complete" if all(results["targets"].get(n,{}).get("state")=="complete" for n,_,_ in TARGETS) else "incomplete"
    atomic_json(path,results)
    return results
