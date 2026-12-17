from __future__ import annotations

import hashlib
import json
from pathlib import Path
from threading import Lock

from astropy.table import Table

from .storage import Store

_UPLOAD_LOCK = Lock()


def source_id_upload(store:Store,ids):
    ids=sorted(set(int(v) for v in ids))
    if any(v<=0 or v>2**63-1 for v in ids):raise ValueError("Invalid Gaia int64 identifier")
    key=hashlib.sha256(json.dumps(ids).encode()).hexdigest()
    path=store.root/"requests"/"source_ids"/(key+".vot")
    with _UPLOAD_LOCK:
        if not path.exists():
            path.parent.mkdir(parents=True,exist_ok=True)
            partial=path.with_suffix(".vot.part")
            Table({"source_id":ids},dtype=["int64"]).write(partial,format="votable",overwrite=True)
            partial.replace(path)
    store.register(path,"source ID upload selection",None,len(ids),
                   {"purpose":"query input, not a Gaia observation"},provider="GCRP",release="query selection")
    return path
