from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict
import hashlib
import json
from math import ceil
from pathlib import Path
import re
import uuid
import shutil

from .archive import Archive, Cancelled, IncompleteResult, temporary_archive_error
from .transfer import TransferInterrupted
from .catalogue import Catalogue
from .cluster_identity import ALGORITHM
from .geometry import Region
from .ingest import POSITIONAL, count, download_region_table, download_ids_table, product_batch_size, read_ids, schema
from .storage import Store, atomic_json, digest_file, utc_now
from .supplemental import download_supplemental_tables


SCHEMA = """
CREATE TABLE IF NOT EXISTS research_runs (
 id TEXT PRIMARY KEY, cluster_id TEXT NOT NULL REFERENCES clusters(id),
 algorithm TEXT NOT NULL, state TEXT NOT NULL, config_json TEXT NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, folder TEXT NOT NULL,
 error_type TEXT
);
CREATE TABLE IF NOT EXISTS research_archive (
 run_id TEXT PRIMARY KEY REFERENCES research_runs(id) ON DELETE CASCADE,
 archived_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_cluster ON research_runs(cluster_id,created_at);
CREATE TABLE IF NOT EXISTS source_index (
 run_id TEXT NOT NULL REFERENCES research_runs(id), source_id TEXT NOT NULL,
 table_name TEXT NOT NULL, path TEXT NOT NULL,
 PRIMARY KEY(run_id,source_id,table_name,path)
);
CREATE INDEX IF NOT EXISTS idx_sources_id ON source_index(source_id);
CREATE TABLE IF NOT EXISTS source_aliases (
 run_id TEXT NOT NULL REFERENCES research_runs(id), raw_source_id TEXT NOT NULL,
 canonical_source_id TEXT NOT NULL, reason TEXT NOT NULL,
 PRIMARY KEY(run_id,raw_source_id)
);
CREATE INDEX IF NOT EXISTS idx_source_canonical ON source_aliases(run_id,canonical_source_id);
CREATE TABLE IF NOT EXISTS cluster_parameters (
 run_id TEXT NOT NULL REFERENCES research_runs(id), parameter TEXT NOT NULL,
 value REAL, lower REAL, upper REAL, unit TEXT, method TEXT NOT NULL,
 origin TEXT NOT NULL, limitations_json TEXT NOT NULL,
 PRIMARY KEY(run_id,parameter)
);
"""

TAP_PRODUCT_GROUPS = {
    "variable": "Переменные звёзды",
    "multiple": "Двойные и кратные системы",
    "physical": "Физические параметры и химический состав",
    "spectroscopic": "Спектроскопические параметры",
}
ASSOCIATION_TABLES = (("all_source_match","source_id"),("all_source_match","cf_source_id"),
                      ("all_source_match","sea_source_id"),
                      ("crowded_field_source_environment_match","cf_source_id"),
                      ("crowded_field_source_environment_match","sea_source_id"))


def _tap_product_group(name):
    if name.startswith("vari_"):
        return "variable"
    if name.startswith(("nss_", "bh_two_body_", "resolved_pair_", "rv_constrained_", "rv_combined_")) or name == "optical_pair":
        return "multiple"
    if name.startswith("ap_"):
        return "physical"
    if name.startswith(("rvs_", "xp_")):
        return "spectroscopic"
    return None


def _selected_tap_tables(config,available):
    if config["products"]!="all":
        return config["products"]
    groups=config.get("product_groups")
    return [name for name,table in available.items() if table["relevant"] and
            table["documented_route"]=="tap" and name not in POSITIONAL and name!="all_source_match" and
            (not groups or _tap_product_group(name) in groups) and
            "source_id" in {column["name"] for column in table["columns"]}]

def normalize_delivery_source_ids(values):
    """Keep opt-in DDS selection exact, including integer IDs above 2**53."""
    if values is None:
        return None
    if isinstance(values, str):
        values = [part for part in re.split(r"[\s,;]+", values.strip()) if part]
    try:
        values = iter(values)
    except TypeError as exc:
        raise ValueError("Для DDS укажите список целочисленных Gaia source_id") from exc
    ids = set()
    for value in values:
        raw = str(value).strip()
        if not re.fullmatch(r"[0-9]{1,19}", raw) or not 0 < int(raw) < 2**63:
            raise ValueError("Для DDS укажите положительные целочисленные Gaia source_id")
        ids.add(int(raw))
    if not ids:
        raise ValueError("Укажите хотя бы один Gaia source_id для выбранной выборки DDS")
    return [str(identity) for identity in sorted(ids)]


def source_ids_digest(ids):
    digest = hashlib.sha256()
    for identity in ids:
        digest.update(f"{identity}\n".encode("ascii"))
    return digest.hexdigest()


def reusable_manifest(manifest, fingerprint=None):
    """Use a saved table only for the exact input selection that produced it."""
    if not manifest or manifest.get("status")!="complete":
        return False
    if fingerprint is not None and manifest.get("input_ids_sha256")!=fingerprint:
        # Older runs can still reuse the ID-keyed shard cache in ingest.py.
        return False
    return all(not page.get("sha256") or (Path(page["path"]).is_file() and
               digest_file(Path(page["path"]))==page["sha256"]) for page in manifest.get("pages",()))


def download_research_deliveries(archive, area_ids, products, chosen_ids, datasets, save):
    from .products import data_delivery

    ids = area_ids if chosen_ids is None else [int(identity) for identity in chosen_ids]
    fingerprint = source_ids_digest(ids)
    scope = datasets.get("delivery_scope")
    if scope is None:
        # Old completed batches use numeric offsets into the 100-ID plan.
        batch_size = 100 if datasets["delivery"] else archive.settings.delivery_transfer_batch
        if not 0 < batch_size <= min(1000, archive.settings.delivery_batch):
            raise ValueError("Пакет DDS должен содержать от 1 до 1000 идентификаторов")
        scope = {"selection":"all_area" if chosen_ids is None else "selected_source_ids",
                 "batch_size":batch_size, "input_source_count":len(ids),
                 "input_source_ids_sha256":fingerprint, "empty_flag_batches":{}}
        if chosen_ids is not None:
            scope["source_ids"] = chosen_ids
        datasets["delivery_scope"] = scope
        save()
    elif scope["input_source_ids_sha256"] != fingerprint:
        raise IncompleteResult("Список source_id для DDS изменился. Для новой выборки создайте отдельное исследование")
    batch_size = scope["batch_size"]
    pending = [start for start in range(0, len(ids), batch_size)
               if str(start) not in scope["empty_flag_batches"]
               and not all(f"{product}:{start}" in datasets["delivery"] for product in products)]
    if not pending:
        return

    # The retained all_source_flags snapshot can prove that a batch has all
    # of its IDs, one per row. Other cases still get an independent TAP count.
    known_ids = set()
    flags = datasets["products"].get("all_source_flags", {})
    if flags.get("status") == "complete":
        for page in flags.get("pages", []):
            if digest_file(Path(page["path"])) != page["sha256"]:
                raise IncompleteResult("Сохранённая таблица all_source_flags не прошла проверку SHA-256")
        observed = read_ids(flags)
        if len(observed) == flags.get("rows"):
            known_ids = set(observed)

    for start in pending:
        batch = ids[start:start+batch_size]
        selector = "source_id IN (" + ",".join(map(str, batch)) + ")"
        if known_ids.issuperset(batch):
            expected = len(batch)
            count_source = "verified_local_flag_snapshot"
        else:
            expected = count(archive, "all_source_flags", selector)
            count_source = "direct_tap_count"
        if not expected:
            scope["empty_flag_batches"][str(start)] = source_ids_digest(batch)
            save()
            continue
        input_table = archive.query("SELECT source_id FROM gaiadr4.all_source_flags WHERE " + selector,
                                    maxrec=expected+1, format="parquet", expected_rows=expected)
        returned = {int(identity) for identity in input_table["source_id"]}
        if len(returned) != expected or not returned.issubset(batch):
            raise IncompleteResult("DDS TAP-задание вернуло непредусмотренные или повторяющиеся source_id")
        input_job = input_table.meta["gcrp_remote_job_url"]
        for product in products:
            label = f"{product}:{start}"
            if label not in datasets["delivery"]:
                item = data_delivery(archive, input_job, product, expected)
                item.update(input_job=input_job, input_source_ids_sha256=source_ids_digest(sorted(returned)),
                            expected_count_source=count_source, requested_sources=len(batch))
                if chosen_ids is not None:
                    item["input_source_ids"] = [str(identity) for identity in sorted(returned)]
                    item["missing_flag_source_ids"] = [str(identity) for identity in batch if identity not in returned]
                datasets["delivery"][label] = item
                save()


class Research:
    def __init__(self, store: Store):
        self.store=store
        self.catalogue=Catalogue(store)
        with store.connection() as db:
            db.executescript(SCHEMA)

    def create(self, cluster_id, region: Region, *, products="all", delivery=(), model=None,images=False,fresh_data=False,
               positional=None,associations=True,delivery_source_ids=None,mode=None,product_groups=(),extends=None,_transaction=None):
        cluster=self.catalogue.get(cluster_id)
        previous=self.get(extends) if extends else None
        if previous and previous["cluster_id"] != cluster["id"]:
            raise ValueError("Дополнить можно только исследование того же скопления")
        if set(product_groups) - TAP_PRODUCT_GROUPS.keys():
            raise ValueError("Неизвестная группа таблиц Gaia")
        previous_config=previous["config"] if previous else {}
        delivery_source_ids = normalize_delivery_source_ids(delivery_source_ids)
        from .membership import MembershipConfig
        model=dict(model or {})
        model["models"]=list(MembershipConfig(**model).models)
        if model.get("control_inner_deg") is None:
            p={p["parameter"]:p["value"] for p in cluster["literature"] if p["source_id"].startswith("harris") and p["value"] is not None}
            if p.get("core_radius",0)>0 and "king_concentration" in p:
                control=1.2*p["core_radius"]/60*10**p["king_concentration"]
                if control<region.radius_deg:model["control_inner_deg"]=control
        identity=_transaction[1] if _transaction else str(uuid.uuid4())
        folder=self.store.root/"research"/identity
        folder.mkdir(parents=True)
        if _transaction:
            _transaction[2].append(folder)
        config={"region":asdict(region),"products":products,"delivery":list(delivery),
                "delivery_source_ids":delivery_source_ids,
                "model":model,"images":images,"release":"Gaia DR4", "random_seed":42,
                "data_snapshot":str(uuid.uuid4()) if fresh_data else previous_config.get("data_snapshot","shared_release_cache"),
                "positional":list(positional or POSITIONAL),"associations":associations}
        if mode:
            config["mode"]=mode
        if product_groups:
            config["product_groups"]=list(product_groups)
        if extends:
            config["extends"]=extends
        now=utc_now()
        with (nullcontext(_transaction[0]) if _transaction else self.store.connection()) as db:
            if not _transaction:
                db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO research_runs VALUES (?,?,?,?,?,?,?,?,?)",
                       (identity,cluster["id"],ALGORITHM, "planned",json.dumps(config),now,now,str(folder),None))
            atomic_json(folder/"config.json",config)
            atomic_json(folder/"catalogue_snapshot.json",cluster)
            source=self.store.root/"audit"/"latest.json"
            if source.exists():
                snapshot=source.read_bytes()
                checksum=hashlib.sha256(snapshot).hexdigest()
                shared=self.store.root/"schema_snapshots"/(checksum+".json")
                shared.parent.mkdir(parents=True,exist_ok=True)
                if not shared.exists():
                    temporary=shared.with_suffix(".part")
                    temporary.write_bytes(snapshot)
                    temporary.replace(shared)
                atomic_json(folder/"archive_schema_reference.json",{"path":str(shared),"sha256":checksum})
        return {"id":identity} if _transaction else self.get(identity)

    def get(self, identity):
        with self.store.connection() as db:
            row=db.execute("SELECT * FROM research_runs WHERE id=?",(identity,)).fetchone()
        if not row: raise KeyError(identity)
        result=dict(row);result["config"]=json.loads(result["config_json"])
        return result

    def list(self, cluster_id=None):
        with self.store.connection() as db:
            sql="""SELECT r.*,c.primary_name,a.archived_at FROM research_runs r
                   JOIN clusters c ON c.id=r.cluster_id LEFT JOIN research_archive a ON a.run_id=r.id"""
            return [dict(r) for r in db.execute(sql+(" WHERE r.cluster_id=?" if cluster_id else "")+
                         " ORDER BY r.created_at DESC,r.rowid DESC",(cluster_id,) if cluster_id else ())]

    def state(self, identity, state, error_type=None):
        with self.store.connection() as db:
            db.execute("UPDATE research_runs SET state=?,updated_at=?,error_type=? WHERE id=?",
                       (state,utc_now(),error_type,identity))

    def ingest(self, identity, archive: Archive):
        run=self.get(identity); folder=Path(run["folder"])
        if any((folder/name).exists() for name in ("report.json","parent_run.json","shared_snapshot.json")):
            raise ValueError("Saved analysis inputs are frozen; create a new ingestion version")
        original_archive=archive
        if run["config"].get("data_snapshot","shared_release_cache")!="shared_release_cache":
            from dataclasses import replace
            archive=archive.independent_session(replace(archive.settings,cache_namespace=run["config"]["data_snapshot"]))
        region=Region(**run["config"]["region"])
        path=folder/"datasets.json"
        progress_path=folder/"ingestion_progress.json"
        datasets=json.loads(path.read_text()) if path.exists() else {"positional":{},"products":{},"delivery":{},"issues":[]}
        positional_tables=run["config"].get("positional",POSITIONAL)
        association_tables=ASSOCIATION_TABLES if run["config"].get("associations",True) else ()
        product_tables=set()
        failures=[]
        def save():atomic_json(path,datasets)
        def progress(stage, table=None, **details):
            scopes=(("positional", set(positional_tables)),("products",product_tables))
            details["tap_tables"]=[sum(datasets[group].get(name,{}).get("status")=="complete"
                                       for group,names in scopes for name in names),
                                   sum(len(names) for _,names in scopes)]
            remaining=details.get("remaining_product_batches")
            if remaining is not None:
                tap_count=self.store.request_counts(identity).get("tap",{}).get("total",0)
                details["tap_plan"]=[tap_count+remaining,tap_count+2*remaining]
                details["tap_full_scope"]=not run["config"]["delivery"] and all(
                    item.get("status")=="complete"
                    for group in ("positional","products") for item in datasets[group].values()
                )
            atomic_json(progress_path,{"stage":stage,"table":table,**details})
        def product_progress(table):
            def report(finished, total):
                progress("supplemental",table,batches_done=finished,batches_total=total)
            return report
        try:
            available=schema(archive)
            selected=_selected_tap_tables(run["config"],available)
            product_tables=set(selected)|{f"{name}:{column}" for name,column in association_tables}
            progress("starting")
            self.state(identity,"downloading")
            positional_failure = None
            for table in positional_tables:
                if not reusable_manifest(datasets["positional"].get(table)):
                    progress("positional",table)
                    try:datasets["positional"][table]=download_region_table(archive,table,region)
                    except Cancelled:raise
                    except Exception as exc:
                        failures.append(exc)
                        positional_failure = exc
                        datasets["positional"][table]={"table":table,"status":"interrupted","rows":None,"pages":[],"error_type":type(exc).__name__}
                        datasets["issues"].append({"product":table,"at":utc_now(),"error_type":type(exc).__name__})
                    save()
            if not any(m["status"]=="complete" for m in datasets["positional"].values()):
                if positional_failure is not None:
                    raise positional_failure
                raise RuntimeError("No positional family could be retrieved; sample not assessed")
            progress("supplemental")
            from .normalize import manifest_rows
            linked_ids=set()
            if run["config"].get("associations",True) or run["config"]["products"] or run["config"]["delivery"]:
                for manifest in datasets["positional"].values():
                    linked_ids.update(read_ids(manifest))
                    for row in manifest_rows(manifest,columns=["winning_source_id_astro","winning_source_id_phot","matched_source_id"]):
                        linked_ids.update(int(v) for v in row.values() if v is not None and int(v)>0)
            ids=sorted(linked_ids)
            # Retrieve official associations before supplemental products. An
            # ID found only by CF/SEA may map to a nominal ID outside the cone.
            failed_families=set()
            scopes={}
            fingerprints={}
            def selection(scope,default_ids,stage):
                if scope and scope not in scopes:
                    scopes[scope]=read_ids(datasets["positional"].get(scope,{}))
                selected_ids=scopes[scope] if scope else default_ids
                key=scope or stage
                if key not in fingerprints:
                    fingerprints[key]=source_ids_digest(selected_ids)
                return selected_ids,fingerprints[key]

            for table,column in association_tables:
                label=table+":"+column
                scope={"cf_source_id":"crowded_field_source","sea_source_id":"gaia_source_environment"}.get(column)
                selected_ids,fingerprint=selection(scope,ids,"before_associations")
                if not reusable_manifest(datasets["products"].get(label),fingerprint):
                    if table in failed_families:
                        datasets["products"][label]={"table":table,"status":"interrupted","rows":None,
                                                      "pages":[],"error_type":"DependencyUnavailable"}
                        save()
                        continue
                    progress("supplemental",table)
                    try:
                        item=download_ids_table(archive,table,selected_ids,column,on_batch=product_progress(table))
                        datasets["products"][label]={**item,"input_ids_sha256":fingerprint}
                    except Cancelled:raise
                    except Exception as exc:
                        datasets["products"][label]={"table":table,"status":"interrupted","rows":None,"pages":[],"error_type":type(exc).__name__}
                        datasets["issues"].append({"product":label,"at":utc_now(),"error_type":type(exc).__name__})
                        failures.append(exc)
                        failed_families.add(table)
                    save()
            linked=set(ids)
            for label,m in datasets["products"].items():
                if "match" in label:
                    for row in manifest_rows(m):
                        for key in ("source_id","cf_source_id","sea_source_id"):
                            if row.get(key) and int(row[key])>0:linked.add(int(row[key]))
            ids=sorted(linked)
            delivery_source_ids = normalize_delivery_source_ids(run["config"].get("delivery_source_ids"))
            if run["config"]["delivery"] and delivery_source_ids is not None:
                outside = [value for value in delivery_source_ids if int(value) not in linked]
                if outside:
                    datasets["issues"].append({"product":"dds_source_selection", "at":utc_now(),
                                               "outside_loaded_source_ids":outside})
                    save()
                    raise ValueError("Часть выбранных DDS source_id отсутствует в области и её официальных связях")
            product_scopes = {}
            plan = []
            for table in dict.fromkeys(selected):
                scope = ("crowded_field_source" if table.startswith("crowded_field_") else
                         "bright_source_astrometry" if table=="bright_source_epoch_astrometry" else None)
                selected_ids,fingerprint=selection(scope,ids,"after_associations")
                if reusable_manifest(datasets["products"].get(table),fingerprint):
                    continue
                product_scopes[table]=fingerprint
                datasets["products"].pop(table,None)
                route="integer_in" if table in archive.settings.direct_tap_tables else "upload"
                plan.append((table,selected_ids,route,ceil(len(selected_ids)/product_batch_size(archive.settings,route))))
            def save_product(table, result, error):
                if error is None:
                    datasets["products"][table]={**result,"input_ids_sha256":product_scopes[table]}
                else:
                    failures.append(error)
                    datasets["products"][table]={"table":table,"status":"interrupted","rows":None,"pages":[],"error_type":type(error).__name__}
                    datasets["issues"].append({"product":table,"at":utc_now(),"error_type":type(error).__name__})
                save()
            download_supplemental_tables(archive,plan,progress,save_product)
            # Epoch/spectral deliveries are opt-in scientific products, each
            # is split at the AIP limit; absence is not inferred from no request.
            if run["config"]["delivery"]:
                progress("delivery")
                if delivery_source_ids is None and (
                    failed_families or any(datasets["positional"][table]["status"] != "complete"
                                           for table in positional_tables)
                ):
                    datasets["delivery_waiting_for_complete_source_scope"] = True
                    save()
                else:
                    if datasets.pop("delivery_waiting_for_complete_source_scope", None):
                        save()
                    download_research_deliveries(archive, ids, run["config"]["delivery"],
                                                 delivery_source_ids, datasets, save)
            if run["config"].get("images") and datasets.get("images",{}).get("status")!="complete_for_image_metadata_snapshot":
                progress("images")
                try:
                    from .images import collect_images
                    datasets["images"]=collect_images(archive,region)
                except Cancelled:raise
                except Exception as exc:
                    failures.append(exc)
                    datasets["images"]={"status":"interrupted","error_type":type(exc).__name__}
                    datasets["issues"].append({"product":"crowded_field_image","at":utc_now(),"error_type":type(exc).__name__})
                save()
            archive.check_active()
            from .normalize import normalize
            progress("normalizing")
            self.state(identity,"normalizing")
            result=normalize(self,run,datasets)
            partial=any(m["status"]!="complete" for group in ("positional","products") for m in datasets[group].values())
            partial|=datasets.get("images",{}).get("status")=="interrupted"
            partial|=bool(datasets.get("delivery_waiting_for_complete_source_scope"))
            self.state(identity,"data_ready_partial" if partial else "data_ready")
            with self.store.connection() as db:
                db.execute("UPDATE clusters SET gaia_status=? WHERE id=?",
                           ("sources_available" if result["sources"] else "no_sources_in_footprint",run["cluster_id"]))
            if partial and failures and all(temporary_archive_error(e) or isinstance(e,TransferInterrupted) for e in failures):
                return {**result,"retryable_incomplete":True}
            return result
        except Exception as exc:
            self.state(identity,"interrupted",type(exc).__name__)
            raise
        finally:
            if original_archive is not archive:archive.session.close()

    def analyse(self,identity):
        run=self.get(identity)
        folder=Path(run["folder"])
        existing=folder/"report.json"
        if existing.exists():
            try:
                report=json.loads(existing.read_text(encoding="utf-8"))
                membership=folder/"membership.parquet"
                expected=report.get("membership_sha256")
                origin=folder/"shared_snapshot.json"
                expected_run=(json.loads(origin.read_text(encoding="utf-8"))["source"]["id"] if origin.is_file() else identity)
                if (not membership.is_file() or report.get("run_id",expected_run)!=expected_run or
                        (expected and digest_file(membership)!=expected)):
                    raise IncompleteResult("Saved membership does not match the report")
                if "sources" in report:
                    import pyarrow.parquet as pq
                    if pq.read_metadata(membership).num_rows!=report["sources"]:
                        raise IncompleteResult("Membership row count differs from the report")
            except Exception as exc:
                self.state(identity,"interrupted",type(exc).__name__)
                raise
            if run["state"] in ("analysing","interrupted"):
                self.state(identity,"analysed_unvalidated")
            return report
        if not (folder/"normalized.parquet").exists():
            raise ValueError("Ingestion must finish before analysis")
        self.state(identity,"analysing")
        try:
            from .analysis import analyse
            report=analyse(self,run)
            self.state(identity,"analysed_unvalidated")
            return report
        except Exception as exc:
            self.state(identity,"interrupted",type(exc).__name__)
            raise

    def clone_analysis(self,identity,model):
        previous=self.get(identity)
        run=self.create(previous["cluster_id"],Region(**previous["config"]["region"]),
            products=previous["config"]["products"],delivery=previous["config"]["delivery"],model=model,
            delivery_source_ids=previous["config"].get("delivery_source_ids"),
            images=previous["config"].get("images",False),positional=previous["config"].get("positional"),
            associations=previous["config"].get("associations",True),mode=previous["config"].get("mode"),
            product_groups=previous["config"].get("product_groups",()),extends=previous["config"].get("extends"))
        run["config"]["data_snapshot"]=previous["config"].get("data_snapshot","shared_release_cache")
        with self.store.connection() as db:db.execute("UPDATE research_runs SET config_json=? WHERE id=?",(json.dumps(run["config"]),run["id"]))
        atomic_json(Path(run["folder"])/"config.json",run["config"])
        for name in ("normalized.parquet","datasets.json","normalization.json","catalogue_snapshot.json"):
            source=Path(previous["folder"])/name
            if source.exists():shutil.copyfile(source,Path(run["folder"])/name)
        for name in ("archive_schema.json","archive_schema_reference.json"):
            target=Path(run["folder"])/name
            if target.exists():target.unlink()
            source=Path(previous["folder"])/name
            if source.exists():shutil.copyfile(source,target)
        with self.store.connection() as db:
            db.execute("INSERT INTO source_index SELECT ?,source_id,table_name,path FROM source_index WHERE run_id=?",(run["id"],identity))
            db.execute("INSERT INTO source_aliases SELECT ?,raw_source_id,canonical_source_id,reason FROM source_aliases WHERE run_id=?",(run["id"],identity))
        atomic_json(Path(run["folder"])/"parent_run.json",{"parent_run_id":identity,"relation":"independent analysis of the same immutable source snapshot"})
        self.state(run["id"],"data_ready")
        return self.get(run["id"])
