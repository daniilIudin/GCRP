from __future__ import annotations

import hashlib
import gzip
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin

import pyarrow.parquet as pq
import requests

from .archive import Archive, ArchiveError, Cancelled, local_name
from .discovery import DELIVERY_PRODUCTS
from .storage import digest_file, utc_now


def recover_delivery_job(archive, task, tap_job_url, product):
    """Recover a submission using the returned UWS identity evidence.

    Older AIP jobs omit RUNID and product in their documents. Recover those
    only if exactly one local submission used the input TAP job and exactly
    one server job with the same input was created during that submission.
    """
    detail = json.loads(task["detail_json"])
    collection = archive.settings.delivery_url.rstrip("/")
    start = datetime.fromisoformat(detail.get("submitted_at", task["created_at"]))
    tap_id = tap_job_url.rstrip("/").rsplit("/", 1)[-1]
    with archive.store.connection() as db:
        submissions = list(db.execute(
            "SELECT id, remote_url, detail_json FROM tasks WHERE kind='data_delivery' AND state!='planned'"
        ))
    exclusive_input = sum(json.loads(item["detail_json"]).get("input_job") == tap_job_url for item in submissions) == 1
    other_urls = {item["remote_url"] for item in submissions if item["id"] != task["id"]}
    root = ET.fromstring(archive.request("GET", collection).content)
    tagged = set()
    untagged = set()
    for ref in root.iter():
        if local_name(ref.tag) != "jobref":
            continue
        href = ref.get("{http://www.w3.org/1999/xlink}href") or ref.get("href")
        if not href:
            continue
        url = urljoin(collection + "/", href)
        if url in other_urls or not url.startswith(collection + "/") or not re.fullmatch(
            r"[A-Za-z0-9_-]+", url.removeprefix(collection + "/")
        ):
            continue
        listing = {local_name(entry.tag): entry.text for entry in ref}
        if listing.get("runId") and listing["runId"] != detail.get("run_id"):
            continue
        if not listing.get("runId"):
            date = listing.get("creationTime")
            if not date:
                continue
            created = datetime.fromisoformat(date.replace("Z", "+00:00"))
            if not start - timedelta(seconds=5) <= created <= start + timedelta(minutes=5):
                continue
        document = ET.fromstring(archive.request("GET", url).content)
        parameters = {entry.get("id", "").casefold(): entry.text for entry in document.iter()
                      if local_name(entry.tag) == "parameter"}
        if parameters.get("job_id") != tap_id:
            continue
        named_product = parameters.get("table_name")
        if named_product and named_product.removeprefix("gaiadr4.") != product:
            continue
        run_id = next((entry.text for entry in document.iter() if local_name(entry.tag) == "runId"), None)
        if run_id and run_id != detail.get("run_id"):
            continue
        if run_id or named_product:
            tagged.add(url)
        elif exclusive_input:
            untagged.add(url)
    candidates = tagged or untagged
    if len(candidates) != 1:
        raise ArchiveError("Could not uniquely recover the uncertain delivery; no new submission was made")
    job_url = next(iter(candidates))
    detail["recovery"] = {
        "method": "explicit_uws_identity" if tagged else "unique_input_tap_job_and_submission_time",
        "recovered_at": utc_now(),
    }
    archive.store.update_task(task["id"], "recovered", remote_url=job_url, detail_json=json.dumps(detail))
    return job_url


def data_delivery(archive: Archive, tap_job_url: str, product: str,
                  source_count: int) -> dict:
    """Download an entire source-scoped delivery, retaining its original format.

    Epoch row count is not source count. Do not impose a TAP MAXREC on an epoch
    delivery. Availability and epoch completeness are assessed independently.
    """
    archive.check_active()
    if product not in DELIVERY_PRODUCTS:
        raise ValueError("Product has no documented AIP delivery route")
    if not 0 < source_count <= archive.settings.delivery_batch:
        raise ValueError("Delivery requires 1..1000 source IDs per batch")
    if not tap_job_url.startswith(archive.settings.tap_url + "/async/"):
        raise ValueError("AIP delivery requires a retained AIP TAP job")
    key = hashlib.sha256((tap_job_url + "\n" + product).encode()).hexdigest()
    path = archive.store.root / "raw" / "delivery" / product / (key + ".product")
    task = archive.store.task("data_delivery", key, {"input_job": tap_job_url,
                             "product": product, "source_count": source_count})
    detail = json.loads(task["detail_json"])
    if task["state"] == "complete" and path.exists():
        dataset_id = archive.store.register(path, "gaiadr4." + product, None)
        return {"path": str(path), **product_metadata(path), "cached": True,
                "dataset_id": dataset_id, "source_count": source_count, "delivery_job": task["remote_url"],
                "recovery": detail.get("recovery")}
    job_url = task["remote_url"]
    if not job_url and task["state"] in ("submitting", "submission_uncertain"):
        job_url = recover_delivery_job(archive, task, tap_job_url, product)
        with archive.store.connection() as db:
            detail = json.loads(db.execute("SELECT detail_json FROM tasks WHERE id=?", (task["id"],)).fetchone()[0])
    if not job_url:
        detail.update(submitted_at=utc_now(), run_id="GCRP-" + task["id"])
        archive.store.update_task(task["id"], "submitting", detail_json=json.dumps(detail))
        try:
            response = archive.request("POST", archive.settings.delivery_url,
                       data={"job_id": tap_job_url.rstrip("/").rsplit("/", 1)[-1],
                             "table_name": product, "format": "parquet", "RUNID": detail["run_id"]})
        except Cancelled:
            archive.store.release_unsent_claim(task["id"])
            raise
        except ArchiveError as exc:
            archive.store.update_task(task["id"], "submission_uncertain" if getattr(exc,"status_code",0)>=500 or getattr(exc,"status_code",0)==408 else "failed")
            raise
        except requests.RequestException:
            archive.store.update_task(task["id"], "submission_uncertain")
            raise
        if not response.headers.get("Location"):
            archive.store.update_task(task["id"], "submission_uncertain")
            raise ArchiveError("Delivery service did not return a job URL")
        job_url = urljoin(archive.settings.delivery_url + "/", response.headers["Location"])
        archive.store.update_task(task["id"], "submitted", remote_url=job_url)
    archive.wait(job_url, task["id"])
    with archive.store.connection() as db:
        known=db.execute("SELECT sha256 FROM datasets WHERE path=?",(str(path.resolve()),)).fetchone()
    if not path.exists() or not known:
        links = archive.result_links(job_url)
        result_url = next((links[k] for k in ("parquet", "fits", "result", "votable") if k in links), next(iter(links.values())))
        staging=path.with_name(path.name+".incoming")
        try:
            archive.download(result_url, staging)
            product_metadata(staging)
            if known and digest_file(staging)!=known[0]:
                raise ArchiveError("Delivery differs from registered input")
            staging.replace(path)
        finally:
            staging.unlink(missing_ok=True)
    metadata = product_metadata(path)
    dataset_id = archive.store.register(path, "gaiadr4." + product, None,
                 metadata["rows"], {"input_job": tap_job_url, "delivery_job": job_url,
                 "source_count": source_count, "scope": "all product rows returned by Data Delivery",
                 "recovery": detail.get("recovery")})
    archive.store.update_task(task["id"], "complete", result_path=str(path))
    return {"path": str(path), **metadata, "dataset_id": dataset_id,
            "source_count": source_count, "cached": False, "delivery_job": job_url,
            "recovery": detail.get("recovery")}


def product_metadata(path: Path) -> dict:
    with path.open("rb") as f:
        magic = f.read(32)
    compressed = magic.startswith(b"\x1f\x8b")
    if compressed:
        with gzip.open(path, "rb") as f:
            magic = f.read(32)
    if magic.startswith(b"PAR1"):
        metadata = pq.read_metadata(path)
        return {"format": "parquet", "rows": metadata.num_rows}
    if magic.startswith(b"SIMPLE"):
        from astropy.io import fits
        with fits.open(path, memmap=not compressed, lazy_load_hdus=True) as hdus:
            counts = [int(h.header.get("NAXIS2", 0)) for h in hdus
                      if h.header.get("XTENSION") in ("BINTABLE", "TABLE")]
            hdus.verify("exception")
        return {"format": "fits.gz" if compressed else "fits", "rows": sum(counts),
                "table_hdu_rows": counts}
    if magic.lstrip().startswith(b"<"):
        from astropy.io.votable import parse_single_table
        try:
            table = parse_single_table(path).to_table()
            return {"format": "votable", "rows": len(table)}
        except Exception as error:
            from astropy.io.votable.exceptions import E05
            if not isinstance(error,E05):raise
            derived,changes=normalize_boolean_nulls(path)
            table=parse_single_table(derived).to_table()
            return {"format":"votable","rows":len(table),"normalized_votable":str(derived),
                    "normalized_sha256":digest_file(derived),"normalization_version":"AIP-boolean-None-to-IVOA-unknown-v1",
                    "boolean_null_tokens_normalized":changes,
                    "limitation":"AIP serialized missing boolean values as None. Original unchanged; derived VOTable uses IVOA unknown boolean '?'."}
    raise ArchiveError("Delivery file has an unrecognized scientific format")


def normalize_boolean_nulls(path):
    """Recorded adapter for AIP's observed invalid None boolean tokens."""
    from .archive import local_name
    root=ET.parse(path).getroot()
    changes=0
    for table in (e for e in root.iter() if local_name(e.tag)=="TABLE"):
        fields=[e for e in table if local_name(e.tag)=="FIELD"]
        booleans={i for i,e in enumerate(fields) if e.get("datatype")=="boolean"}
        for row in (e for e in table.iter() if local_name(e.tag)=="TR"):
            cells=[e for e in row if local_name(e.tag)=="TD"]
            for i in booleans:
                if i<len(cells) and cells[i].text:
                    text,n=re.subn(r"(?<!\S)None(?!\S)","?",cells[i].text)
                    cells[i].text=text;changes+=n
    if not changes:raise ArchiveError("Malformed VOTable is not the known AIP boolean-null issue")
    derived=path.with_suffix(".normalized.vot")
    ET.ElementTree(root).write(derived,encoding="utf-8",xml_declaration=True)
    return derived,changes


def source_product_records(path,source_ids):
    """Read one source from a bounded delivery without altering its original."""
    ids={int(s) for s in source_ids}
    metadata=product_metadata(path)
    if metadata["format"]=="parquet":
        import pyarrow.dataset as ds
        dataset=ds.dataset(path,format="parquet")
        return dataset.to_table(filter=ds.field("source_id").isin(list(ids))).to_pylist()
    if metadata["format"].startswith("fits"):
        from astropy.io import fits
        from astropy.table import Table
        tables=[]
        with fits.open(path,memmap=metadata["format"]=="fits") as hdus:
            for hdu in hdus:
                if hdu.data is None or not getattr(hdu.data.dtype,"names",None):continue
                names={n.lower():n for n in hdu.data.dtype.names}
                if "source_id" not in names:continue
                mask=[int(v) in ids for v in hdu.data[names["source_id"]]]
                tables.append(Table(hdu.data[mask]))
    else:
        from astropy.io.votable import parse_single_table
        table=parse_single_table(metadata.get("normalized_votable",path)).to_table(use_names_over_ids=True)
        mask=[int(v) in ids for v in table["source_id"]]
        tables=[table[mask]]
    rows=[]
    for table in tables:
        for record in table:
            row={}
            for name in table.colnames:
                value=record[name]
                import numpy as np
                if isinstance(value,np.ma.MaskedArray):value=value.tolist()
                elif np.ma.is_masked(value):value=None
                elif hasattr(value,"tolist"):value=value.tolist()
                if name.endswith("_id") and value is not None:value=str(value)
                row[name]=value
            rows.append(row)
    return rows
