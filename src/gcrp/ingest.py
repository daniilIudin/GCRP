from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
from math import ceil
from pathlib import Path
import re

import pyarrow.parquet as pq

from .archive import Archive, ArchiveError, IncompleteResult
from .geometry import Region
from .storage import atomic_json, utc_now, digest_file
from .transfer import PAGE_FLOOR, SplitPage, TransferInterrupted


POSITIONAL = ("gaia_source", "all_source_astrometry", "crowded_field_source",
              "gaia_source_environment", "bright_source_astrometry")


def schema(archive):
    path = archive.store.root / "audit" / "latest.json"
    if not path.exists():
        raise ValueError("Run the archive schema audit first")
    return {t["name"].split(".")[-1]: t for t in json.loads(path.read_text())["tables"]}


def identifier(value):
    if not re.fullmatch(r"[a-z][a-z0-9_]*", value):
        raise ValueError("Invalid archive identifier")
    return value


def count(archive, table, where, *, refresh=False):
    column="verified_n" if refresh else "n"
    query=f"SELECT COUNT(*) AS {column} FROM gaiadr4.{identifier(table)} WHERE {where}"
    result = archive.query(query,queue="2h", format="parquet", expected_rows=1)
    return int(result[column][0])


def region_manifest_path(root: Path, table: str, region: Region, cache_namespace: str = "") -> Path:
    key = hashlib.sha256(json.dumps([table, asdict(region)], sort_keys=True).encode()).hexdigest()
    if cache_namespace:
        key = hashlib.sha256((key + cache_namespace).encode()).hexdigest()
    return root / "regions" / key / "manifest.json"


def download_region_table(archive: Archive, table: str, region: Region):
    """Keyset-paginate source tables, checking independent total and page counts.

    TOP limits each transfer, never the total scientific sample. All columns and
    all qualities are retained. Unique source IDs are required for this route.
    """
    table = identifier(table)
    description = schema(archive)[table]
    columns = {c["name"] for c in description["columns"]}
    if not {"source_id", "ra", "dec"} <= columns:
        raise ValueError("This table needs a different partition adapter")
    target = region_manifest_path(archive.store.root, table, region, archive.settings.cache_namespace)
    if target.exists():
        manifest = json.loads(target.read_text())
        for page in manifest["pages"]:
            if digest_file(Path(page["path"])) != page["sha256"]:
                raise ValueError("Region shard was modified")
        if manifest["status"] == "complete":
            return manifest
    else:
        page_rows = getattr(archive.settings, "position_page_rows", None)
        if page_rows is None:
            page_rows = archive.settings.shard_rows
        if not 1 <= page_rows < 5_000_000:
            raise ValueError("A position page must be below the TAP row limit")
        manifest = {"table": table, "release": "Gaia DR4", "region": asdict(region),
                    "created_at": utc_now(), "status": "downloading", "pages": [],
                    "position_page_rows": page_rows}
        atomic_json(target, manifest)
    # An old manifest can already have a COUNT or pending 50k page job. Keep
    # its transport size when a new default is configured for future regions.
    if "position_page_rows" not in manifest:
        manifest["position_page_rows"] = archive.settings.shard_rows
        atomic_json(target, manifest)
    page_rows = manifest["position_page_rows"]
    received = sum(p["rows"] for p in manifest["pages"])
    last = manifest["pages"][-1]["last_source_id"] if manifest["pages"] else -1
    if "expected_rows" not in manifest or ("max_source_id" not in manifest and manifest["expected_rows"]):
        statistics=archive.query(f"SELECT COUNT(*) AS n,MIN(source_id) AS min_id,MAX(source_id) AS max_id FROM gaiadr4.{table} WHERE {region.adql()}",
                         format="parquet",expected_rows=1)
        total = int(statistics["n"][0])
        if "expected_rows" in manifest and total != manifest["expected_rows"]:
            raise IncompleteResult("Region changed before keyset paging")
        manifest["expected_rows"] = total
        if total:
            manifest["min_source_id"] = int(statistics["min_id"][0])
            manifest["max_source_id"] = int(statistics["max_id"][0])
        atomic_json(target,manifest)
    while received < manifest["expected_rows"]:
        expected = min(page_rows, manifest["expected_rows"] - received)
        final_page=manifest["expected_rows"]-received<=page_rows
        projection="*" if final_page else f"TOP {expected} *"
        query = (f"SELECT {projection} FROM gaiadr4.{table} WHERE {region.adql()} "
                 f"AND source_id>{last} AND source_id<={manifest['max_source_id']}"+
                 ("" if final_page else " ORDER BY source_id"))
        try:
            result = archive.query(query, maxrec=expected+1, format="parquet", expected_rows=expected)
        except SplitPage as exc:
            # Only a completed TAP result with repeated body failures qualifies.
            # Keep the verified cursor and the original COUNT, including on restart.
            if expected <= PAGE_FLOOR:
                raise
            page_rows = max(PAGE_FLOOR, expected // 4)
            manifest.setdefault("page_reductions", []).append({
                "at": utc_now(), "task": exc.task_id, "after_rows": received,
                "from_rows": expected, "to_rows": page_rows,
            })
            manifest["position_page_rows"] = page_rows
            atomic_json(target, manifest)
            continue
        ids = [int(x) for x in result["source_id"]]
        if (len(ids) != expected or len(set(ids)) != len(ids) or min(ids) <= last or
                max(ids) > manifest["max_source_id"] or (not final_page and ids != sorted(ids)) or
                (received == 0 and min(ids) != manifest.get("min_source_id", min(ids))) or
                (final_page and max(ids) != manifest["max_source_id"])):
            raise IncompleteResult("Non-unique or unordered source IDs; use a row-key adapter")
        path = Path(result.meta["gcrp_raw_path"])
        manifest["pages"].append({"path": str(path), "sha256": digest_file(path),
             "rows": len(result), "first_source_id": min(ids), "last_source_id": max(ids),
             "job_url": result.meta["gcrp_remote_job_url"], "query": query})
        received += len(result)
        last = max(ids)
        atomic_json(target, manifest)
    # Repeat count after paging. A changing archive must not pass completeness.
    final_count = count(archive, table, region.adql(), refresh=True)
    if final_count != received:
        raise IncompleteResult("Archive count changed during ingestion")
    manifest.update(status="complete", rows=received, completed_at=utc_now(), manifest_path=str(target))
    atomic_json(target, manifest)
    return manifest


def read_ids(manifest, column="source_id"):
    result = set()
    for page in manifest.get("pages", []):
        for batch in pq.ParquetFile(page["path"]).iter_batches(columns=[column], batch_size=50000):
            result.update(int(v) for v in batch.column(0).to_pylist() if v is not None and int(v)>0)
    return sorted(result)


def product_batch_size(settings, route):
    return min(5000, settings.tap_id_batch) if route == "integer_in" else settings.tap_id_batch


def download_ids_table(archive, table, ids, id_column="source_id",selection_route="upload", *, on_batch=None):
    """Retrieve all rows for IDs, recursively splitting one-to-many tables.

    Rows with repeated source_id (epochs, NSS alternatives) remain separate.
    Counts refer to rows, not to sources or epochs expected from Gaia coverage.
    """
    table, id_column = identifier(table), identifier(id_column)
    if selection_route not in ("upload","integer_in"):raise ValueError("Unknown TAP selection route")
    ids = sorted(set(int(x) for x in ids if int(x)>0))
    batch_size = product_batch_size(archive.settings,selection_route)
    batches = ceil(len(ids)/batch_size)
    if id_column not in {c["name"] for c in schema(archive)[table]["columns"]}:
        raise ValueError("ID column absent from live schema")
    key = hashlib.sha256(json.dumps([table, id_column, ids]).encode()).hexdigest()
    if archive.settings.cache_namespace:key=hashlib.sha256((key+archive.settings.cache_namespace).encode()).hexdigest()
    target = archive.store.root / "products" / table / (key + ".json")
    previous = None
    if target.exists():
        previous = json.loads(target.read_text())
        if previous["status"] == "complete":
            for p in previous["pages"]:
                if digest_file(Path(p["path"])) != p["sha256"]:
                    raise ValueError("Product shard was modified")
            if on_batch:
                on_batch(batches,batches)
            return previous
    result = {"table": table, "id_column": id_column, "requested_sources": len(ids),
              "created_at": utc_now(), "status": "downloading", "pages": [], "rows": 0,
              "requested_selection_route":selection_route}
    verify_by_id = (table == "all_source_flags" and id_column == "source_id" and archive.settings.tap_verified_batches
                    and (previous is None or previous.get("try_exact_source_ids")))
    verify_before = (previous or {}).get("exact_source_ids_failed_from")
    if verify_by_id:
        result["try_exact_source_ids"] = True
        if verify_before is not None:
            result["exact_source_ids_failed_from"] = verify_before

    # Remember the exact subdivision for each failed batch. On resume this
    # rebuilds the same queries and reuses their checked Parquet results.
    splits = result["stream_splits"] = (previous or {}).get("stream_splits", {})

    def fetch(batch,route="upload"):
        key = f"{route}:{batch[0]}:{batch[-1]}:{len(batch)}"
        if key in splits:
            return subdivide(batch,route,splits[key]["size"])
        try:return transfer(batch,route)
        except SplitPage as exc:
            if len(batch) <= PAGE_FLOOR:
                raise
            size = max(PAGE_FLOOR, len(batch)//4)
            splits[key] = {"size":size,"task":exc.task_id,"at":utc_now()}
            atomic_json(target,result)
            return subdivide(batch,route,size)
        except ArchiveError as error:
            # Adapt only after a confirmed terminal remote error. An unknown
            # POST outcome must first be recovered by Archive, not duplicated.
            if route!="upload" or "Remote job entered ERROR" not in str(error):raise
            result.setdefault("access_adaptations",[]).append({"from":"TAP Upload join","to":"bounded integer IN selections",
                "reason":"confirmed terminal server ERROR","source_count":len(batch)})
            for start in range(0,len(batch),5000):transfer(batch[start:start+5000],"integer_in")

    def subdivide(batch, route, size):
        if type(size) is not int or not PAGE_FLOOR <= size < len(batch):
            raise ValueError("Invalid saved ID subdivision")
        for start in range(0,len(batch),size):
            fetch(batch[start:start+size], route)

    def save_page(data, batch, route, verification):
        returned={int(x) for x in data[id_column]}
        if not returned <= set(batch):
            raise IncompleteResult("Product contains unexpected source identifiers")
        path=Path(data.meta["gcrp_raw_path"])
        result["pages"].append({"path":str(path),"sha256":digest_file(path),"rows":len(data),
                                "job_url":data.meta["gcrp_remote_job_url"],"selection_route":route,
                                "verification":verification})
        result["rows"] += len(data)
        atomic_json(target,result)

    def transfer(batch,route):
        nonlocal verify_before
        from .upload import source_id_upload
        if route=="upload":
            upload=source_id_upload(archive.store,batch)
            uploads={"gcrp_ids":upload}
            source=f"gaiadr4.{table} AS t JOIN TAP_UPLOAD.gcrp_ids AS u ON t.{id_column}=u.source_id"
        else:
            uploads=None
            source=f"gaiadr4.{table} AS t WHERE t.{id_column} IN ("+",".join(map(str,batch))+")"
        query = f"SELECT t.* FROM {source}"
        if (verify_by_id and len(batch) <= archive.settings.shard_rows
                and (verify_before is None or batch[0] < verify_before)):
            # One row for every exact input ID proves coverage for this source-level table.
            # MAXREC leaves room to detect any additional row instead of clipping to len(batch).
            try:
                data = archive.query(query, uploads=uploads, maxrec=len(batch)+1,
                                     format="parquet", expected_rows=len(batch))
            except TransferInterrupted:
                raise
            except IncompleteResult:
                pass
            else:
                returned = data[id_column]
                if all(type(value) is int for value in returned) and sorted(returned) == batch:
                    return save_page(data, batch, route, "exact_source_ids")
            verify_before = batch[0]
            result["exact_source_ids_failed_from"] = verify_before
            atomic_json(target, result)
        n=int(archive.query(f"SELECT COUNT(*) AS n FROM {source}",format="parquet",expected_rows=1,
                            uploads=uploads)["n"][0])
        if not n:
            return
        if n > archive.settings.shard_rows and len(batch)>1:
            mid=len(batch)//2
            fetch(batch[:mid],route); fetch(batch[mid:],route)
            return
        if n >= 5000000:
            raise IncompleteResult("Single-ID product exceeds provider row cap; an epoch-range adapter is required")
        data=archive.query(query,uploads=uploads,
                          maxrec=n+1, format="parquet", expected_rows=n)
        save_page(data, batch, route, "archive_row_count")
    if on_batch:
        on_batch(0,batches)
    for finished,start in enumerate(range(0,len(ids),batch_size),1):
        fetch(ids[start:start+batch_size],selection_route)
        if on_batch:
            on_batch(finished,batches)
    result.update(status="complete",manifest_path=str(target),completed_at=utc_now())
    atomic_json(target,result)
    return result
