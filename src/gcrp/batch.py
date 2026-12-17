from __future__ import annotations

from pathlib import Path
import uuid

from .geometry import default_region
from .jobs import Queue
from .storage import atomic_json,utc_now


def plan_batch(research,host=None,include_candidates=False,enqueue=False):
    """Plan the complete selected catalogue, without an arbitrary item cap."""
    queue=Queue(research);runs=[];skipped=[];offset=0
    while True:
        objects=research.catalogue.search(host=host,limit=500,offset=offset)
        if not objects:break
        for item in objects:
            if item["status"]=="candidate" and not include_candidates:continue
            cluster=research.catalogue.get(item["id"])
            try:region=default_region(cluster)
            except ValueError:
                skipped.append({"cluster_id":cluster["id"],"reason":"missing_coordinates"});continue
            run=research.create(cluster["id"],region)
            if enqueue:queue.enqueue(run["id"])
            runs.append({"cluster_id":cluster["id"],"name":cluster["primary_name"],"run_id":run["id"]})
        offset+=len(objects)
    report={"batch_id":str(uuid.uuid4()),"created_at":utc_now(),"host":host,
            "include_candidates":include_candidates,"enqueued":enqueue,"runs":runs,"skipped":skipped,
            "limitations":["A plan is not downloaded data or completed scientific analysis.",
                "Membership outside the validated Galactic sample remains exploratory."]}
    path=research.store.root/"batches"/(report["batch_id"]+".json");atomic_json(path,report)
    return {"batch_id":report["batch_id"],"planned":len(runs),"skipped":len(skipped),"enqueued":enqueue,"manifest":str(path)}
