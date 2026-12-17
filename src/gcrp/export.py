from __future__ import annotations

import csv
import json
from pathlib import Path
import shutil
import uuid
import zipfile
import hashlib
import pyarrow.compute as pc

import pyarrow as pa
import pyarrow.parquet as pq
import pyarrow.dataset as ds

from .analysis import serializable
from .storage import atomic_json,digest_file,utc_now


DERIVED_COLUMNS={
    "source_id":{"description":"Gaia DR4 source identifier, exact integer/string; release given by research configuration"},
    "p_member":{"description":"Membership estimate. Since 0.6, arithmetic mean of finite selected model scores. Null if no estimate","unit":"1"},
    "p_catboost":{"description":"CatBoost estimate from models trained on other VB2021 fields","unit":"1"},
    "p_random_forest":{"description":"Random forest estimate from models trained on other VB2021 fields","unit":"1"},
    "models_scored":{"description":"Number of finite selected estimates entering p_member","unit":"count"},
    "p_astrometry":{"description":"XD posterior using measured astrometry, optional RV and spatial model, before optional CMD contribution","unit":"1"},
    "p_with_cmd":{"description":"Exploratory two-fold colour and magnitude score. Separate diagnostic since gcrp-0.5-xd-map","unit":"1"},
    "p_gmm":{"description":"Ordinary GMM baseline on complete astrometry; individual errors not deconvolved","unit":"1"},
    "hdbscan_label":{"description":"Diagnostic group label; -1 is noise, -2 not evaluated; not a probability"},
    "category":{"description":"Configurable membership category; insufficient_data is not a field classification"},
    "features_json":{"description":"JSON list of actually measured likelihood features"},
    "limitations_json":{"description":"JSON list of per-source restrictions on interpretation"},
    "quality_json":{"description":"Retained flags of the selected Gaia solution"},
    "availability_json":{"description":"Original Gaia availability flags; absent flags mean unknown, not false"},
    "raw_ids_json":{"description":"Release-qualified associated raw IDs; only unique official associations merged"},
    "x_deg":{"description":"Gnomonic east offset from the configured centre","unit":"deg"},
    "y_deg":{"description":"Gnomonic north offset from the configured centre","unit":"deg"},
    "radius_deg":{"description":"Exact spherical angular separation from configured centre","unit":"deg"},
    "algorithm":{"description":"Membership algorithm identifier; source snapshot accompanies the run"},
    "run_id":{"description":"Immutable research version identifier"},
}


def export_table(input_path,folder,format,*,category=None,membership_path=None,batch_size=50000,column_metadata=None,source_ids=None):
    """Stream full tables into bounded batches; raw and derived stay separate."""
    if format not in ("csv","fits","parquet"):raise ValueError("Unsupported export format")
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=False)
    selected_members=None
    if category:
        if not membership_path or not Path(membership_path).exists():
            raise ValueError("A membership table is required for a category export")
        selected_members=set()
        for batch in pq.ParquetFile(membership_path).iter_batches(columns=["source_id","category"]):
            mask=pc.equal(batch.column("category"),category)
            selected_members.update(batch.column("source_id").filter(mask).to_pylist())
    member_values={}
    raw_values={}
    files=[];total=0
    for part,batch in enumerate(pq.ParquetFile(input_path).iter_batches(batch_size=batch_size)):
        table=pa.Table.from_batches([batch])
        if source_ids is not None:
            mask=pa.array([False]*len(table))
            for key in ("source_id","cf_source_id","sea_source_id"):
                if key not in table.column_names:continue
                column=table[key]
                value_set=raw_values.get(column.type)
                if value_set is None:
                    values=[int(v) for v in source_ids] if pa.types.is_integer(column.type) else list(source_ids)
                    value_set=raw_values[column.type]=pa.array(values,type=column.type)
                mask=pc.or_kleene(mask,pc.fill_null(pc.is_in(column,value_set=value_set),False))
            table=table.filter(mask)
        if selected_members is not None:
            column=table["source_id"]
            value_set=member_values.get(column.type)
            if value_set is None:
                values=map(int,selected_members) if pa.types.is_integer(column.type) else map(str,selected_members)
                value_set=member_values[column.type]=pa.array(values,type=column.type)
            table=table.filter(pc.is_in(column,value_set=value_set))
        if not len(table):continue
        path=folder/f"part-{part:06d}.{format}"
        if format=="parquet":pq.write_table(table,path,compression="zstd")
        elif format=="csv":
            with path.open("w",encoding="utf-8",newline="") as f:
                writer=csv.DictWriter(f,fieldnames=table.column_names);writer.writeheader()
                for row in table.to_pylist():
                    writer.writerow({k:json.dumps(serializable(v),ensure_ascii=False,allow_nan=False) if isinstance(v,(list,dict)) else v for k,v in row.items()})
        else:
            from astropy.table import Table,MaskedColumn
            import numpy as np
            # Preserve IDs as 64-bit integers or strings; JSON-like columns are
            # serialized explicitly because FITS has no nested JSON column.
            out=Table()
            for field in table.schema:
                values=table[field.name].to_pylist()
                nulls=[v is None for v in values]
                if pa.types.is_integer(field.type):
                    out[field.name]=MaskedColumn([v if v is not None else 0 for v in values],mask=nulls,dtype="int64")
                elif pa.types.is_floating(field.type):out[field.name]=[float(v) if v is not None else np.nan for v in values]
                elif pa.types.is_boolean(field.type):
                    out[field.name]=MaskedColumn([bool(v) if v is not None else False for v in values],mask=nulls)
                else:
                    text=[json.dumps(serializable(v),ensure_ascii=True) if not isinstance(v,str) else v.encode("ascii","backslashreplace").decode() for v in values]
                    out[field.name]=MaskedColumn(text,mask=nulls)
            out.write(path,format="fits",overwrite=False,serialize_method="data_mask")
        files.append({"path":path.name,"rows":len(table),"sha256":digest_file(path)})
        total+=len(table)
    columns=[]
    for field in pq.ParquetFile(input_path).schema_arrow:
        info=(column_metadata or {}).get(field.name,DERIVED_COLUMNS.get(field.name,{}))
        columns.append({"name":field.name,"dtype":str(field.type),"nullable":field.nullable,
                        "unit":info.get("unit"),"description":info.get("description",field.name)})
    metadata={"created_at":utc_now(),"source_path":str(input_path),"source_sha256":digest_file(Path(input_path)),
        "category":category,"rows":total,"format":format,"files":files,"columns":columns,
        "raw_id_selection_count":len(source_ids) if source_ids is not None else None,
        "raw_id_selection_sha256":hashlib.sha256("\n".join(sorted(source_ids)).encode()).hexdigest() if source_ids is not None else None,
        "scope":"All selected rows; partitioning controls file size and does not truncate the sample.",
        "fits_string_encoding":"Non-ASCII text uses literal backslash escapes; originals retained in Parquet and JSON."}
    atomic_json(folder/"metadata.json",metadata)
    return metadata


def export_run(research,run_id,format="parquet",category=None,include_raw=True):
    run=research.get(run_id);source=Path(run["folder"])
    folder=research.store.root/"exports"/str(uuid.uuid4());folder.mkdir(parents=True)
    schema_file=research.store.root/"audit"/"latest.json"
    if (source/"archive_schema.json").exists():schema_file=source/"archive_schema.json"
    elif (source/"archive_schema_reference.json").exists():
        reference=json.loads((source/"archive_schema_reference.json").read_text());schema_file=Path(reference["path"])
        if digest_file(schema_file)!=reference["sha256"]:raise ValueError("Frozen archive schema was modified")
    schema=json.loads(schema_file.read_text()) if schema_file.exists() else {"tables":[]}
    descriptions={t["name"].split(".")[-1]:{c["name"]:c for c in t["columns"]} for t in schema["tables"]}
    outputs={}
    for name in ("normalized","membership"):
        if (source/(name+".parquet")).exists():
            metadata={**descriptions.get("gaia_source",{}),**DERIVED_COLUMNS}
            outputs[name]=export_table(source/(name+".parquet"),folder/name,format,category=category,
                                     membership_path=source/"membership.parquet",column_metadata=metadata)
    for path in source.iterdir():
        if path.suffix in (".json",".csv") or path.name=="implementation-source.zip":shutil.copyfile(path,folder/path.name)
    for name in ("validation","references","sensitivity","diagnostics","structure"):
        if (source/name).exists():shutil.copytree(source/name,folder/name)
    if (source/"report.json").exists():
        from .cluster_identity import saved_review
        review=saved_review(source)
        if review:atomic_json(folder/"membership_review.json",review)
        from .reports import build_report
        build_report(research,run_id,folder/"research_report.html")
    if include_raw:
        raw_ids=None
        if category:
            import pyarrow.dataset as ds
            members=ds.dataset(source/"membership.parquet",format="parquet").to_table(
                columns=["source_id"],filter=ds.field("category")==category)
            canonical=set(members["source_id"].to_pylist())
            with research.store.connection() as db:
                aliases=[dict(r) for r in db.execute("SELECT raw_source_id,canonical_source_id,reason FROM source_aliases WHERE run_id=?",(run_id,)) if r["canonical_source_id"] in canonical]
            raw_ids={r["raw_source_id"] for r in aliases}
            alias_schema=pa.schema([(name,pa.string()) for name in ("raw_source_id","canonical_source_id","reason")])
            pq.write_table(pa.Table.from_pylist(aliases,schema=alias_schema),folder/"selected_source_aliases.parquet")
        manifests=json.loads((source/"datasets.json").read_text())
        for group in ("positional","products"):
            for label,m in manifests[group].items():
                for i,page in enumerate(m.get("pages",[])):
                    target=folder/("raw_subset" if category else "raw")/group/(label.replace(":","_")+f"-{i:06d}")
                    outputs[str(target.relative_to(folder))]=export_table(page["path"],target,format,
                                                         column_metadata=descriptions.get(m["table"]),source_ids=raw_ids)
        for label,m in manifests["delivery"].items():
            target=folder/"raw"/"delivery"/label.replace(":","_")
            target.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(m["path"],target/Path(m["path"]).name)
            atomic_json(target/"metadata.json",m)
        images=manifests.get("images",{})
        for delivery in images.get("deliveries",[]):
            for image in delivery["files"]:
                target=folder/"raw"/"images"/image["image_id"];target.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(image["path"],target/Path(image["path"]).name)
                atomic_json(target/"metadata.json",image)
    atomic_json(folder/"export_manifest.json",{"run_id":run_id,"format":format,"category":category,
        "raw_included":include_raw,"outputs":outputs,"created_at":utc_now()})
    zip_path=folder.with_suffix(".zip")
    with zipfile.ZipFile(zip_path,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True) as archive:
        for path in folder.rglob("*"):
            if path.is_file():archive.write(path,path.relative_to(folder))
    return zip_path
