from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from .geometry import offsets
from .storage import replace_file, atomic_json, digest_file


NUMERIC = ("ra", "dec", "ra_error", "dec_error", "parallax", "parallax_error",
    "pmra", "pmra_error", "pmdec", "pmdec_error", "ra_dec_corr", "ra_parallax_corr",
    "ra_pmra_corr", "ra_pmdec_corr", "dec_parallax_corr", "dec_pmra_corr", "dec_pmdec_corr",
    "parallax_pmra_corr", "parallax_pmdec_corr", "pmra_pmdec_corr", "ref_epoch", "ruwe",
    "phot_g_mean_mag", "phot_g_mean_mag_error", "phot_bp_mean_mag", "phot_bp_mean_mag_error",
    "phot_rp_mean_mag", "phot_rp_mean_mag_error", "radial_velocity", "radial_velocity_error",
    "teff", "logg", "mh", "ag", "ebpminrp", "tentative_parallax_bias")
FLAGS=("unreliable_astrometry","unreliable_g_photometry","blended","has_systemic_rv",
       "astrometric_params","astrometry_origin","g_photometry_origin","radial_velocity_origin","ap_origin")


def manifest_rows(manifest, columns=None):
    for page in manifest.get("pages",[]):
        parquet=pq.ParquetFile(page["path"])
        wanted=None if columns is None else [c for c in columns if c in parquet.schema_arrow.names]
        for batch in parquet.iter_batches(batch_size=10000,columns=wanted):
            yield from batch.to_pylist()


def finite(value):
    if value is None:return None
    try:
        f=float(value)
        return f if math.isfinite(f) else None
    except (TypeError,ValueError):return None


def normalize(research,run,datasets):
    """Keep solutions in raw tables; select an indivisible astrometric solution.

    Full astrometry and its covariance are never patched field by field from
    different pipelines. Only unique official associations can merge IDs;
    ambiguous matches remain distinct with a limitation flag.
    """
    folder=Path(run["folder"])
    progress=folder/"normalization_progress.json"
    atomic_json(progress,{"steps_completed":0})
    positional=datasets["positional"]
    priority=["gaia_source","all_source_astrometry","crowded_field_source",
              "gaia_source_environment","bright_source_astrometry"]
    rows={}; table_ids={}; origin={}; ambiguous=set()
    needed=set(NUMERIC)|set(FLAGS)|{"source_id","winning_source_id_astro","winning_source_id_phot"}|{f"phot_{band}_mean_flux_over_error" for band in ("g","bp","rp")}
    for name in priority:
        table_ids[name]=set()
        for row in manifest_rows(positional.get(name,{}),columns=needed):
            source=int(row["source_id"])
            if name=="gaia_source":table_ids[name].add(source)
            if source not in rows:
                rows[source]=row;origin[source]=name
    parent={s:s for s in rows}
    def find(s):
        parent.setdefault(s,s)
        while parent[s]!=s:
            parent[s]=parent[parent[s]];s=parent[s]
        return s
    def union(a,b):
        a,b=find(a),find(b)
        if a!=b:parent[b]=a
    relations=defaultdict(set)
    winner_keys=("winning_source_id_astro","winning_source_id_phot")
    for row in manifest_rows(positional.get("gaia_source",{}),columns=("source_id",*winner_keys)):
        source=int(row["source_id"])
        for key in winner_keys:
            other=row.get(key)
            if other and int(other)>0 and int(other)!=source:
                relations[("winner",source)].add(int(other))
    for m in datasets["products"].values():
        if m["table"] not in ("all_source_match","crowded_field_source_environment_match"):continue
        for row in manifest_rows(m,columns=("source_id","cf_source_id","sea_source_id","both_in_gaia_source")):
            main=row.get("source_id")
            if main:
                for key in ("cf_source_id","sea_source_id"):
                    if row.get(key) and int(row[key])>0:
                        relations[(key,int(main))].add(int(row[key]))
            elif row.get("cf_source_id") and row.get("sea_source_id") and not row.get("both_in_gaia_source"):
                relations[("cf_sea",int(row["cf_source_id"]))].add(int(row["sea_source_id"]))
    reverse=defaultdict(set)
    for (kind,a),others in relations.items():
        for b in others:reverse[(kind,b)].add(a)
    for (kind,a),others in relations.items():
        for b in others:
            # Two selected Gaia source records are retained as distinct unless
            # a future adjudication has stronger evidence than positional match.
            both_gaia=(a in table_ids["gaia_source"] and b in table_ids["gaia_source"] and a!=b)
            if len(others)==1 and len(reverse[(kind,b)])==1 and not both_gaia:
                union(a,b)
            else:ambiguous.update((a,b))
    groups=defaultdict(list)
    for source in list(parent):groups[find(source)].append(source)
    canonical={}; selected={}
    for group in groups.values():
        present=[s for s in group if s in rows]
        if not present:continue
        main=min(present,key=lambda s:(priority.index(origin[s]),s))
        for source in group:canonical[source]=main
        base={key:finite(rows[main].get(key)) for key in NUMERIC}
        base.update(source_id=str(main),astrometric_table=origin[main],
                    astrometric_source_id=str(rows[main].get("winning_source_id_astro") or main),
                    quality_json=json.dumps({key:rows[main].get(key) for key in FLAGS},default=str),
                    association_ambiguous=any(s in ambiguous for s in group),
                    raw_ids_json=json.dumps([str(s) for s in sorted(group)]),
                    availability_json="{}",photometric_table=origin[main],rv_table=origin[main])
        for band in ("g","bp","rp"):
            key=f"phot_{band}_mean_mag_error"
            snr=finite(rows[main].get(f"phot_{band}_mean_flux_over_error"))
            if base[key] is None and snr and snr>0:
                base[key]=2.5/np.log(10)/snr
        selected[main]=base
        for source in group:
            rows.pop(source,None)
    # Only compact normalized records remain; wide originals stay on disk.
    del rows,parent,groups,origin,table_ids,relations,reverse
    atomic_json(progress,{"steps_completed":1})
    for name,manifest in datasets["products"].items():
        if name not in ("all_source_flags","all_source_photometry","all_source_rvs"):continue
        for row in manifest_rows(manifest):
            source=canonical.get(int(row["source_id"]))
            if source not in selected:continue
            base=selected[source]
            if name=="all_source_flags":
                base["availability_json"]=json.dumps({k:v for k,v in row.items()
                          if k.startswith(("has_","in_")) or k in ("non_single_star","phot_variable_flag")},default=str)
            if name=="all_source_photometry":
                for key in NUMERIC:
                    if key.startswith("phot_") and base[key] is None:
                        base[key]=finite(row.get(key))
                        if base[key] is not None:base["photometric_table"]=name
                for band in ("g","bp","rp"):
                    key=f"phot_{band}_mean_mag_error"
                    snr=finite(row.get(f"phot_{band}_mean_flux_over_error"))
                    if base[key] is None and snr and snr>0:base[key]=2.5/np.log(10)/snr
            if name=="all_source_rvs" and base["radial_velocity"] is None:
                for prefix in ("radial_velocity_sys","radial_velocity_single"):
                    value,error=finite(row.get(prefix)),finite(row.get(prefix+"_error"))
                    # Validity flags are retained; a missing/false flag must not
                    # silently become a usable RV for membership or dynamics.
                    flag=row.get(prefix+"_is_valid")
                    if prefix=="radial_velocity_sys":flag=row.get("has_systemic_rv")
                    if flag is None:flag=row.get("has_"+prefix)
                    if value is not None and error is not None and error>0 and flag is True:
                        base["radial_velocity"],base["radial_velocity_error"]=value,error
                        base["rv_table"]=name+":"+prefix;break
    output=list(selected.values())
    region=run["config"]["region"]
    if output:
        x,y,r=offsets(np.array([v["ra"] for v in output]),np.array([v["dec"] for v in output]),region["ra"],region["dec"])
        for i,row in enumerate(output):
            row.update(x_deg=finite(x[i]),y_deg=finite(y[i]),radius_deg=finite(r[i]))
    arrow_schema=pa.schema([(c,pa.float64()) for c in (*NUMERIC,"x_deg","y_deg","radius_deg")]+
         [(c,pa.string()) for c in ("source_id","astrometric_table","astrometric_source_id","quality_json",
            "raw_ids_json","availability_json","photometric_table","rv_table")]+[("association_ambiguous",pa.bool_())])
    table=pa.Table.from_pylist(output,schema=arrow_schema)
    path=folder/"normalized.parquet"
    partial=path.with_suffix(".parquet.part");pq.write_table(table,partial,compression="zstd");replace_file(partial, path)
    atomic_json(progress,{"steps_completed":2})
    with research.store.connection() as db:
        db.execute("DELETE FROM source_index WHERE run_id=?",(run["id"],))
        db.execute("DELETE FROM source_aliases WHERE run_id=?",(run["id"],))
        db.executemany("INSERT INTO source_aliases VALUES (?,?,?,?)",[(run["id"],str(s),str(c),
            "unique official DR4 association" if s!=c else "selected source") for s,c in canonical.items()])
        for m in [*positional.values(),*datasets["products"].values()]:
            for page in m.get("pages",[]):
                names=pq.ParquetFile(page["path"]).schema_arrow.names
                keys=[k for k in ("source_id","cf_source_id","sea_source_id") if k in names]
                values=set()
                for batch in pq.ParquetFile(page["path"]).iter_batches(columns=keys):
                    for key in keys:
                        values.update(str(v) for v in batch.column(key).to_pylist() if v is not None and int(v)>0)
                db.executemany("INSERT OR IGNORE INTO source_index VALUES (?,?,?,?)",
                   [(run["id"],s,m["table"],page["path"]) for s in values])
    report={"sources":len(output),"raw_positional_rows":{k:m["rows"] for k,m in positional.items()},
            "linked_raw_ids":len(canonical),"ambiguous_ids":len(ambiguous),
            "normalized_path":str(path),"sha256":digest_file(path),
            "limitations":["Official one-to-one associations only; ambiguous associations retained.",
              "Recorded Gaia sources do not represent the complete stellar population.",
              "No quality cut removed a source from the raw sample."]}
    report["limitations"].append("Magnitude errors derived as (2.5/ln(10))/flux_SNR when no magnitude error is supplied; no calibration floor added.")
    atomic_json(folder/"normalization.json",report)
    atomic_json(progress,{"steps_completed":3})
    return report


def star_records(research,run_id,source_id):
    """All registered raw rows for a source; JSON IDs are strings, never floats."""
    import pyarrow.dataset as ds
    with research.store.connection() as db:
        row=db.execute("SELECT canonical_source_id FROM source_aliases WHERE run_id=? AND raw_source_id=?",
                       (run_id,str(source_id))).fetchone()
        canonical=row[0] if row else str(source_id)
        ids=[r[0] for r in db.execute("SELECT raw_source_id FROM source_aliases WHERE run_id=? AND canonical_source_id=?",
                                    (run_id,canonical))] or [str(source_id)]
        placeholders=",".join("?" for _ in ids)
        paths=[dict(r) for r in db.execute("SELECT DISTINCT table_name,path FROM source_index WHERE run_id=? AND source_id IN ("+
                         placeholders+")",(run_id,*ids))]
    result={"source_id":canonical,"raw_ids":ids,"tables":{},"table_provenance":{}}
    run=research.get(run_id);folder=Path(run["folder"])
    schema_path=folder/"archive_schema.json"
    schema_origin="frozen_run_schema"
    if (folder/"archive_schema_reference.json").exists():
        frozen=json.loads((folder/"archive_schema_reference.json").read_text())
        schema_path=Path(frozen["path"])
        if digest_file(schema_path)!=frozen["sha256"]:raise ValueError("Frozen archive schema was modified")
    if not schema_path.exists():
        schema_path=research.store.root/"audit"/"latest.json"
        schema_origin="current_audited_DR4_schema_not_pinned_at_legacy_run_creation"
    schema_tables=json.loads(schema_path.read_text()).get("tables",[]) if schema_path.exists() else []
    fields={t["name"].split(".")[-1]:t["columns"] for t in schema_tables}
    seen={}
    membership=folder/"membership.parquet"
    membership_stage="final"
    if not membership.exists():
        primary=folder/"primary_membership.parquet"
        progress=folder/"analysis_progress.json"
        if (primary.exists() and (folder/"primary_checkpoint.json").exists()
                and progress.exists() and json.loads(progress.read_text()).get("primary_checkpoint_ready") is True):
            membership=primary
            membership_stage="primary_checkpoint"
    for name,path in (("normalized",folder/"normalized.parquet"),("membership",membership)):
        if path.exists():
            result[name]=ds.dataset(path,format="parquet").to_table(filter=ds.field("source_id")==canonical).to_pylist()
            if name=="membership":result["membership_stage"]=membership_stage
    for item in paths:
        dataset=ds.dataset(item["path"],format="parquet")
        keys=[k for k in ("source_id","cf_source_id","sea_source_id") if k in dataset.schema.names]
        condition=None
        for k in keys:
            expr=ds.field(k).isin([int(v) for v in ids]);condition=expr if condition is None else condition|expr
        with research.store.connection() as db:
            origin=db.execute("SELECT provider,release,table_name,query,retrieved_at,sha256 FROM datasets WHERE path=?",(item["path"],)).fetchone()
        provenance={"path":item["path"],**(dict(origin) if origin else {})}
        result["table_provenance"].setdefault(item["table_name"],{"columns":fields.get(item["table_name"],[]),
            "column_metadata_origin":schema_origin,"inputs":[]})["inputs"].append(provenance)
        for raw in dataset.to_table(filter=condition).to_pylist():
            for key in list(raw):
                if (key.endswith("_id") or (isinstance(raw[key],int) and abs(raw[key])>2**53)) and raw[key] is not None:
                    raw[key]=str(raw[key])
            from .analysis import serializable
            fingerprint=json.dumps(serializable(raw),sort_keys=True)
            observed=seen.setdefault(item["table_name"],set())
            if fingerprint not in observed:
                result["tables"].setdefault(item["table_name"],[]).append(raw)
                observed.add(fingerprint)
    datasets=json.loads((folder/"datasets.json").read_text())
    result["product_access"]={}
    for name,manifest in datasets["products"].items():
        result["product_access"][name]={"requested":True,"request_status":manifest["status"],
            "source_status":"rows_available" if manifest["table"] in result["tables"] else
                            "raw_rows_not_in_shared_snapshot" if datasets.get("shared_without_raw") else
                            "no_row_returned_in_requested_product" if manifest["status"]=="complete" else "not_assessed_due_to_download_error"}
    for name,manifest in datasets["delivery"].items():
        from .products import source_product_records
        rows=source_product_records(Path(manifest["path"]),ids)
        result["tables"]["delivery:"+name]=rows
        result["product_access"]["delivery:"+name]={"requested":True,"path":manifest["path"],"source_rows":len(rows)}
    result["membership_sensitivity"]=[]
    for path in (folder/"sensitivity").glob("*/source_stability.parquet"):
        rows=ds.dataset(path,format="parquet").to_table(filter=ds.field("source_id")==canonical).to_pylist()
        if rows:result["membership_sensitivity"].append({"model_set":path.parent.name,"values":rows,
            "interpretation":"Range across the specified fits; not a Bayesian credible interval."})
    return result
