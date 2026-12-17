from __future__ import annotations

import argparse
import json
from pathlib import Path

from .archive import Archive
from .config import Settings
from .discovery import audit
from .storage import Store, atomic_json, utc_now


def main(argv=None):
    parser = argparse.ArgumentParser(prog="gcrp")
    parser.add_argument("--data-dir", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    command = sub.add_parser("audit", help="Snapshot real DR4 metadata and run a tiny TAP probe")
    command.add_argument("--metadata-only", action="store_true")
    sub.add_parser("probe", help="Resume the small real-data probe without downloading schema again")
    sub.add_parser("probe-delivery", help="Test epoch astrometry for one source with a positive availability flag")
    cat=sub.add_parser("catalogue", help="Import a source-complete public globular-cluster registry")
    cat.add_argument("--search")
    sub.add_parser("import-harris", help="Reconcile original Harris 2010 catalogue without overwriting literature")
    new=sub.add_parser("new-run", help="Create an immutable research configuration and ingest its footprint")
    new.add_argument("name")
    new.add_argument("--radius",type=float)
    new.add_argument("--products",default="all",help="all or comma-separated TAP tables; empty for positional only")
    new.add_argument("--delivery",default="",help="Explicit comma-separated epoch/spectral products")
    new.add_argument("--plan-only",action="store_true")
    resume=sub.add_parser("run",help="Resume a saved ingestion")
    resume.add_argument("id")
    resume.add_argument("--direct-table",action="append",default=[],help="Use bounded integer-IN selections for this table instead of TAP Upload")
    analysis=sub.add_parser("analyse",help="Analyse a complete saved source sample")
    analysis.add_argument("id")
    sub.add_parser("runs",help="List reproducible research runs")
    smoke=sub.add_parser("real-smoke",help="Run the explicitly source-only real-data experiment on four clusters")
    smoke.add_argument("--passes",type=int,default=1,help="Bounded passes; completed targets and shards are reused")
    sub.add_parser("configure-token",help="Save a token in the operating-system credential store")
    sub.add_parser("probe-datalink",help="Retrieve a real crowded-field FITS through discovered DataLink")
    sub.add_parser("probe-products",help="Resume one-source delivery/format tests for documented products")
    batch=sub.add_parser("batch",help="Plan a complete selected catalogue subset")
    batch.add_argument("--host",help="Exact displayed host name; omit for all hosts")
    batch.add_argument("--include-candidates",action="store_true")
    batch.add_argument("--enqueue",action="store_true",help="Also add all planned objects to the durable queue")
    worker=sub.add_parser("worker",help="Process the durable local queue in the foreground")
    worker.add_argument("--once",action="store_true")
    exported=sub.add_parser("export",help="Export full saved tables and provenance")
    exported.add_argument("id")
    exported.add_argument("--format",choices=("parquet","csv","fits"),default="parquet")
    exported.add_argument("--category")
    exported.add_argument("--no-raw",action="store_true")
    html=sub.add_parser("report",help="Build a self-contained research report")
    html.add_argument("id");html.add_argument("output",type=Path)
    stable=sub.add_parser("sensitivity",help="Refit specified background/initialization alternatives on identical inputs")
    stable.add_argument("id")
    validation=sub.add_parser("validate",help="Compare with a versioned, separately labelled reference")
    validation.add_argument("id");validation.add_argument("reference",type=Path)
    validation.add_argument("--independence",required=True,help="Document instrumental independence or shared Gaia observations")
    comparison=sub.add_parser("compare",help="Recompute separately versioned GMM/HDBSCAN diagnostics on all complete rows")
    comparison.add_argument("id");comparison.add_argument("--min-samples",type=int,default=20)
    structural=sub.add_parser("structure",help="Estimate observed centroid, shape and half-weight radius from a saved run")
    structural.add_argument("id");structural.add_argument("--sectors",type=int,default=12)
    args = parser.parse_args(argv)
    if args.command=="configure-token":
        from getpass import getpass
        from .config import save_token
        save_token(getpass("Gaia@AIP token (hidden): "))
        print("Token saved in the operating-system credential store; no project file contains it.")
        return 0
    settings = Settings.load()
    if args.command=="run" and args.direct_table:
        from dataclasses import replace
        settings=replace(settings,direct_tap_tables=tuple(args.direct_table))
    if args.data_dir:
        from dataclasses import replace
        settings = replace(settings, data_dir=args.data_dir.resolve())
    store = Store(settings.data_dir)
    if args.command in ("export","report","sensitivity","validate","compare","structure"):
        from .research import Research
        research=Research(store)
        if args.command=="export":
            from .export import export_run
            print(export_run(research,args.id,args.format,args.category,not args.no_raw))
        elif args.command=="report":
            from .reports import build_report
            print(build_report(research,args.id,args.output))
        elif args.command=="sensitivity":
            from .sensitivity import sensitivity
            print(json.dumps(sensitivity(research,args.id),ensure_ascii=False,indent=2))
        elif args.command=="compare":
            from .diagnostics import compare_run
            print(json.dumps(compare_run(research,args.id,hdbscan_min_samples=args.min_samples),ensure_ascii=False,indent=2))
        elif args.command=="structure":
            from .structure import structure_run
            print(json.dumps(structure_run(research,args.id,sectors=args.sectors),ensure_ascii=False,indent=2))
        else:
            from .validation import validate_run
            print(json.dumps(validate_run(research,args.id,args.reference,args.independence),ensure_ascii=False,indent=2))
        return 0
    if args.command=="probe-products":
        from .probes import probe_delivery_products
        probe_delivery_products(settings,store);return 0
    if args.command=="batch":
        from .batch import plan_batch
        from .research import Research
        print(json.dumps(plan_batch(Research(store),args.host,args.include_candidates,args.enqueue),ensure_ascii=False,indent=2));return 0
    if args.command=="worker":
        from .jobs import Worker,Queue
        from .research import Research
        queue=Queue(Research(store));worker=Worker(queue,settings)
        if not worker.acquire():raise RuntimeError("Another local worker already owns this data directory")
        try:
            while queue.work_one(settings):
                print(json.dumps(queue.list()[0],ensure_ascii=False),flush=True)
                if args.once:break
        finally:worker.lock.close()
        return 0
    if args.command=="probe-datalink":
        from .datalink import download_for_job
        archive=Archive(settings,store)
        table=archive.query("SELECT TOP 1 * FROM gaiadr4.crowded_field_image_summary",maxrec=2,format="parquet",expected_rows=1)
        result=download_for_job(archive,table.meta["gcrp_remote_job_url"],table["image_id"])
        atomic_json(store.root/"audit"/"datalink_probe.json",result)
        print(json.dumps(result,ensure_ascii=False,indent=2));return 0
    if args.command=="real-smoke":
        from .research import Research
        from .experiments import real_smoke
        import time
        if not 1<=args.passes<=5:raise ValueError("Choose 1..5 bounded passes")
        research=Research(store)
        for attempt in range(args.passes):
            result=real_smoke(research,settings)
            print(json.dumps({"pass":attempt+1,"status":result["status"],"targets":{k:v["state"] for k,v in result["targets"].items()}},ensure_ascii=False),flush=True)
            if result["status"]=="source_only_experiment_complete":return 0
            if attempt+1<args.passes:time.sleep(30)
        return 1
    if args.command in ("new-run","run","analyse","runs"):
        from .research import Research
        research=Research(store)
        if args.command=="runs":
            print(json.dumps(research.list(),ensure_ascii=False,indent=2));return 0
        if args.command=="new-run":
            from .geometry import default_region,Region
            cluster=research.catalogue.get(research.catalogue.resolve_exact(args.name)["id"])
            region=default_region(cluster)
            if args.radius is not None:
                region=Region(region.ra,region.dec,args.radius,"Explicit research footprint; not a membership boundary")
            products="all" if args.products=="all" else [s for s in args.products.split(",") if s]
            run=research.create(cluster["id"],region,products=products,
                                delivery=[s for s in args.delivery.split(",") if s])
            print(json.dumps({"run_id":run["id"],"state":run["state"],"config":run["config"]},ensure_ascii=False),flush=True)
            if args.plan_only:return 0
        else:run=research.get(args.id)
        result=research.analyse(run["id"]) if args.command=="analyse" else research.ingest(run["id"],Archive(settings,store))
        print(json.dumps(result,ensure_ascii=False,indent=2));return 0
    if args.command == "catalogue":
        from .catalogue import Catalogue, SimbadImporter
        catalogue = Catalogue(store)
        result = catalogue.search(args.search) if args.search else SimbadImporter(catalogue).import_all()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "import-harris":
        from .catalogue import Catalogue
        from .harris import import_harris
        result = import_harris(Catalogue(store))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] == "complete_for_source" else 1
    if args.command == "audit":
        report = audit(Archive(settings, store), probe=not args.metadata_only)
        print(json.dumps({"status": report["status"], "tables": len(report["tables"]),
                          "relevant_tables": sum(t["relevant"] for t in report["tables"]),
                          "checks": report["checks"], "report": str(store.root / "audit" / "latest.json")},
                         ensure_ascii=False, indent=2))
        return 0 if report["status"] != "incomplete" else 1
    if args.command == "probe":
        archive = Archive(settings, store)
        table = archive.query("SELECT TOP 1 source_id FROM gaiadr4.gaia_source", maxrec=2, queue="30s",
                              format="parquet", expected_rows=1)
        path = store.root / "audit" / "latest.json"
        if path.exists():
            report = json.loads(path.read_text())
            report["checks"] = [x for x in report["checks"] if x["name"] != "real_dr4_query"]
            report["checks"].append({"name": "real_dr4_query", "status": "passed", "rows": len(table),
                                     "verified_at": utc_now()})
            report["status"] = "metadata_and_query_verified"
            for t in report["tables"]:
                if t["name"] == "gaiadr4.gaia_source": t["access_tested"] = True
            atomic_json(path, report)
        print(json.dumps({"status": "real_query_passed", "rows": len(table),
                          "source_id": str(table["source_id"][0]) if len(table) else None}))
        return 0
    if args.command == "probe-delivery":
        from .products import data_delivery
        archive = Archive(settings, store)
        table = archive.query("SELECT TOP 1 source_id FROM gaiadr4.all_source_flags WHERE has_epoch_astrometry=True",
                    maxrec=2, queue="30s", format="parquet", expected_rows=1)
        result = data_delivery(archive, table.meta["gcrp_remote_job_url"], "epoch_astrometry", len(table))
        result["source_id"] = str(table["source_id"][0])
        atomic_json(store.root / "audit" / "delivery_probe.json", result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
