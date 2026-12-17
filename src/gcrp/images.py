from __future__ import annotations

import json
from pathlib import Path

from .datalink import download_for_job
from .geometry import cone_polygon_intersects
from .ingest import count
from .normalize import manifest_rows
from .storage import atomic_json,digest_file,utc_now


def summary_snapshot(archive):
    """Cache complete compact image metadata once, not all image pixels."""
    table="crowded_field_image_summary"
    path=archive.store.root/"image_summary"/(archive.settings.cache_namespace or "shared")/"manifest.json"
    if path.exists():
        result=json.loads(path.read_text())
        if result["status"]=="complete":
            for p in result["pages"]:
                if digest_file(Path(p["path"]))!=p["sha256"]:raise ValueError("Image metadata shard modified")
            return result
    else:
        n=count(archive,table,"1=1")
        result={"table":table,"status":"downloading","expected_rows":n,"pages":[],"created_at":utc_now()}
        atomic_json(path,result)
    last=result["pages"][-1]["last_image_id"] if result["pages"] else -1
    received=sum(p["rows"] for p in result["pages"])
    while received<result["expected_rows"]:
        remaining=result["expected_rows"]-received;n=min(remaining,archive.settings.shard_rows)
        projection="*" if remaining<=n else f"TOP {n} *"
        query=f"SELECT {projection} FROM gaiadr4.{table} WHERE image_id>{last}"
        if remaining>n:query+=" ORDER BY image_id"
        data=archive.query(query,maxrec=n+1,format="parquet",expected_rows=n)
        ids=[int(v) for v in data["image_id"]]
        if min(ids)<=last or len(set(ids))!=len(ids):raise ValueError("Image IDs not unique")
        file=Path(data.meta["gcrp_raw_path"])
        result["pages"].append({"path":str(file),"sha256":digest_file(file),"rows":n,
             "last_image_id":max(ids),"job_url":data.meta["gcrp_remote_job_url"]})
        last=max(ids);received+=n;atomic_json(path,result)
    if count(archive,table,"1=1",refresh=True)!=received:raise ValueError("Image metadata count changed")
    result.update(status="complete",rows=received,completed_at=utc_now());atomic_json(path,result)
    return result


def collect_images(archive,region):
    metadata=summary_snapshot(archive)
    selected=[];deliveries=[]
    for page in metadata["pages"]:
        matched=[]
        for row in manifest_rows({"pages":[page]}):
            if cone_polygon_intersects(row["image_boundaries_ra"],row["image_boundaries_dec"],region.ra,region.dec,region.radius_deg):
                row["image_id"]=str(row["image_id"]);selected.append(row);matched.append(int(row["image_id"]))
        for start in range(0,len(matched),100):
            deliveries.append(download_for_job(archive,page["job_url"],matched[start:start+100]))
    return {"status":"complete_for_image_metadata_snapshot","selection":selected,"deliveries":deliveries,
            "metadata_rows":metadata["rows"],"selection_method":"cone/piecewise great-circle footprint intersection",
            "limitations":["Pixels only for overlapping archive footprints; completeness of the crowded-field survey is not inferred."]}
