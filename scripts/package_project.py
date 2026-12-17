"""Create a portable source/catalogue package and optional research snapshot."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import zipfile

from gcrp.storage import Store,atomic_json,digest_file,utc_now
from gcrp.evidence import access_inventory,verification_snapshot


def sqlite_backup(source,target):
    with sqlite3.connect(source) as original,sqlite3.connect(target) as copied:original.backup(copied)


def add_files(archive,paths,prefix,base):
    for path in paths:
        if path.is_file():archive.write(path,str(Path(prefix)/path.relative_to(base)))


def package(project,output,include_research=False):
    store=Store(project/"data");output.mkdir(parents=True,exist_ok=True)
    access_inventory(store,project/"docs"/"api_inventory.csv")
    status=verification_snapshot(store);atomic_json(project/"docs"/"verification_snapshot.json",status)
    sources=[]
    for folder in ("src","tests","docs","scripts",".streamlit"):
        sources.extend(p for p in (project/folder).rglob("*") if p.is_file() and "__pycache__" not in p.parts and not p.name.endswith(".pyc"))
    sources.extend(p for p in (project/"desktop").glob("*") if p.is_file() and p.suffix in {".go",".html",".md",".py",".mod"})
    sources.append(project/"desktop/vendor/PySocks-1.7.1-py3-none-any.whl")
    sources.extend(project/name for name in ("README.md","README.ru.md","LICENSE","pyproject.toml","requirements.lock.txt","start.ps1","start.command",".env.example",".gitignore"))
    with tempfile.TemporaryDirectory(prefix="gcrp-package-") as temporary:
        seed=Path(temporary)/"data";seed.mkdir()
        sqlite_backup(store.root/"gcrp.sqlite",seed/"gcrp.sqlite")
        with sqlite3.connect(seed/"gcrp.sqlite") as db:
            db.execute("PRAGMA foreign_keys=OFF")
            tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ("cluster_parameters","source_aliases","source_index","task_queue_links","job_queue",
                          "research_runs","tasks","task_display_counter","audit_runs"):
                if table in tables:
                    db.execute('DELETE FROM "'+table+'"')
            db.execute("DELETE FROM datasets WHERE path NOT LIKE ?",(str(store.root/"raw"/"catalogues")+"/%",))
            db.commit();db.execute("VACUUM")
        for name in ("raw/catalogues","schema_snapshots"):
            if (store.root/name).exists():shutil.copytree(store.root/name,seed/name)
        latest=json.loads((store.root/"audit"/"latest.json").read_text())
        (seed/"audit").mkdir()
        shutil.copyfile(store.root/"audit"/"latest.json",seed/"audit"/"latest.json")
        for check in latest.get("checks",[]):
            if check.get("path"):
                original=Path(check["path"]);relative=original.relative_to(store.root)
                target=seed/relative;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(original,target)
        shutil.copyfile(store.root/"location.json",seed/"location.json")
        atomic_json(seed/"package_scope.json",{"created_at":utc_now(),"contents":"Complete selected catalogue seed and metadata; research observation files are separate.",
            "catalogue":status["catalogue"],"token_included":False})
        path=output/"GCRP_source_and_catalogue_2026-12-10.zip"
        with zipfile.ZipFile(path,"w",zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True) as archive:
            add_files(archive,sources,"GCRP",project)
            add_files(archive,seed.rglob("*"),"GCRP/data",seed)
        print(json.dumps({"package":str(path),"bytes":path.stat().st_size,"sha256":digest_file(path)}),flush=True)
        if include_research:
            backup=Path(temporary)/"research.sqlite";sqlite_backup(store.root/"gcrp.sqlite",backup)
            selected=[p for p in store.root.rglob("*") if p.is_file() and p.parts[len(store.root.parts)] not in ("exports","backups")
                      and not p.name.endswith((".part","-wal","-shm")) and p.name not in ("gcrp.sqlite","worker.lock")]
            estimated=sum(p.stat().st_size for p in selected)+backup.stat().st_size
            if estimated+256*1024**2>shutil.disk_usage(output).free:raise OSError("Insufficient space for research snapshot")
            manifest=[];path=output/"GCRP_research_data_2026-12-10.zip"
            with zipfile.ZipFile(path,"w",zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True) as archive:
                archive.write(backup,"data/gcrp.sqlite")
                manifest.append({"path":"gcrp.sqlite","sha256":digest_file(backup),"bytes":backup.stat().st_size})
                for p in selected:
                    relative=str(p.relative_to(store.root));archive.write(p,"data/"+relative)
                    manifest.append({"path":relative,"sha256":digest_file(p),"bytes":p.stat().st_size})
                archive.writestr("data/package_manifest.json",json.dumps({"created_at":utc_now(),"files":manifest,
                    "scope":"Research snapshot; interrupted tasks remain explicit. Exports and incomplete .part transfers excluded."},ensure_ascii=False,indent=2))
            print(json.dumps({"research_package":str(path),"bytes":path.stat().st_size,"sha256":digest_file(path)}),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--include-research",action="store_true");args=parser.parse_args()
    package(Path(__file__).resolve().parents[1],args.output.resolve(),args.include_research)
