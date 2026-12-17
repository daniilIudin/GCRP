from __future__ import annotations

import csv
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from .discovery import DELIVERY_PRODUCTS,relevant
from .storage import atomic_json,utc_now,digest_file


def access_inventory(store,destination):
    audit=json.loads((store.root/"audit"/"latest.json").read_text())
    delivery_path=store.root/"audit"/"delivery_products_probe.json"
    delivery=json.loads(delivery_path.read_text()).get("checks",{}) if delivery_path.exists() else {}
    with store.connection() as db:
        datasets=[dict(r) for r in db.execute("SELECT query,path,row_count,sha256 FROM datasets WHERE provider='Gaia@AIP'")]
    rows=[]
    for table in audit["tables"]:
        name=table["name"];short=name.split(".")[-1]
        selected=[d for d in datasets if d["query"] and re.search(r"\b(?:FROM|JOIN)\s+"+re.escape(name)+r"\b",d["query"],re.I)]
        material=[d for d in selected if not d["query"].upper().startswith("SELECT COUNT(")]
        status="downloaded_rows_verified" if material else "count_query_verified" if selected else "metadata_only"
        if short in DELIVERY_PRODUCTS:status=delivery.get(short,{}).get("status","documented_not_individually_probed")
        rows.append({"table":name,"columns":len(table["columns"]),"relevant":relevant(name),
            "documented_route":table["documented_route"],"access_evidence":status,
            "verified_query_outputs":len(selected),"downloaded_rows_in_queries":sum(d["row_count"] or 0 for d in material),
            "description":table["description"]})
    for product in sorted(DELIVERY_PRODUCTS):
        if any(r["table"]=="gaiadr4."+product for r in rows):continue
        check=delivery.get(product,{})
        rows.append({"table":"gaiadr4."+product,"columns":None,"relevant":True,"documented_route":"data_delivery",
            "access_evidence":check.get("status","documented_not_individually_probed"),
            "verified_query_outputs":0,"downloaded_rows_in_queries":check.get("rows"),
            "description":"Non-TAP product; source-scoped Data Delivery"})
    link_path=store.root/"audit"/"datalink_probe.json"
    link=json.loads(link_path.read_text()) if link_path.exists() else {}
    rows.append({"table":"gaiadr4.crowded_field_image","columns":None,"relevant":True,"documented_route":"datalink_fits",
        "access_evidence":"FITS_download_verified" if link.get("files") else "documented_not_individually_probed",
        "verified_query_outputs":0,"downloaded_rows_in_queries":None,"description":"Overlapping image footprints via image_id/#this; not a stellar table"})
    destination=Path(destination);destination.parent.mkdir(parents=True,exist_ok=True)
    with destination.open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=rows[0]);writer.writeheader();writer.writerows(rows)
    report={"created_at":utc_now(),"schema_sha256":digest_file(store.root/"audit"/"latest.json"),"rows":rows,
        "limitations":["A downloaded probe does not establish a full cluster product selection.",
            "Rows across overlapping requests are not a unique-star census.","Metadata-only products need real integration checks."]}
    atomic_json(store.root/"audit"/"product_access_evidence.json",report)
    return report


def verification_snapshot(store):
    with store.connection() as db:
        catalogue=dict(db.execute("SELECT COUNT(*) AS objects,SUM(status='candidate') AS candidates FROM clusters WHERE status!='merged'").fetchone())
        runs=[dict(r) for r in db.execute("SELECT id,cluster_id,state,algorithm,created_at,updated_at,error_type FROM research_runs ORDER BY created_at")]
        registered=db.execute("SELECT COUNT(*),SUM(row_count) FROM datasets").fetchone()
    result={"created_at":utc_now(),"catalogue":catalogue,"runs":runs,"registered_datasets":registered[0],
        "registered_table_rows_including_overlapping_queries":registered[1],
        "scientific_acceptance":"incomplete; no claim of complete-catalogue processing or calibrated membership"}
    for name in ("real_export_checks","ui-checks","star_card_probe","AP_star_card_probe","delivery_products_probe"):
        file=store.root/"audit"/(name+".json")
        if file.exists():result[name]=json.loads(file.read_text())
    experiment=store.root/"experiments"/"real-smoke-v1"/"progress.json"
    if experiment.exists():result["source_only_experiment"]=json.loads(experiment.read_text())
    junit=store.root/"audit"/"pytest-results.xml"
    if junit.exists():
        tree=ET.parse(junit)
        result["tests"]=[dict(t.attrib) for t in tree.iter("testsuite")]
    return result
