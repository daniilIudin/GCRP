from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
import uuid

from .storage import atomic_json,utc_now


def relocated(value,old_root,new_root):
    if isinstance(value,dict):return {k:relocated(v,old_root,new_root) for k,v in value.items()}
    if isinstance(value,list):return [relocated(v,old_root,new_root) for v in value]
    if isinstance(value,str) and (value==old_root or value.startswith(old_root+"/") or value.startswith(old_root+"\\")):
        relative=value[len(old_root):].lstrip("/\\")
        return str(Path(new_root).joinpath(*re.split(r"[/\\]",relative)))
    return value


def relocate_metadata(root,old_root):
    """Move path references, never alter registered original measurements.

    Makes a SQLite backup and a reversible JSON-change journal. This is a local
    metadata migration when a data directory is moved between machines.
    """
    root=Path(root).resolve();database=root/"gcrp.sqlite"
    backup_dir=root/"backups"/("relocation-"+str(uuid.uuid4()))
    backup_dir.mkdir(parents=True)
    db=sqlite3.connect(database)
    backup=sqlite3.connect(backup_dir/"gcrp.sqlite");db.backup(backup);backup.close()
    tables=[row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    immutable={row[0] for row in db.execute("SELECT path FROM datasets")}
    json_changes=[]
    for path in root.rglob("*.json"):
        if backup_dir in path.parents or root/"backups" in path.parents or path.name=="location.json":continue
        old_path=old_root+"/"+path.relative_to(root).as_posix()
        if old_path in immutable:continue
        text=path.read_text(encoding="utf-8")
        try:original=json.loads(text)
        except (ValueError,UnicodeError):continue
        updated=relocated(original,old_root,root)
        if updated!=original:json_changes.append((path,text,updated))
    with db:
        for table in tables:
            columns=[row[1] for row in db.execute(f'PRAGMA table_info("{table}")') if row[2].upper()=="TEXT"]
            for column in columns:
                if column.endswith("_json"):
                    for rowid,value in db.execute(f'SELECT rowid,"{column}" FROM "{table}" WHERE "{column}" IS NOT NULL').fetchall():
                        try:original=json.loads(value)
                        except (ValueError,TypeError):continue
                        updated=relocated(original,old_root,root)
                        if updated!=original:
                            db.execute(f'UPDATE "{table}" SET "{column}"=? WHERE rowid=?',(json.dumps(updated,ensure_ascii=False),rowid))
                elif column in ("path","folder","result_path","report_path"):
                    for rowid,value in db.execute(f'SELECT rowid,"{column}" FROM "{table}" WHERE "{column}" IS NOT NULL').fetchall():
                        updated=relocated(value,old_root,root)
                        if updated!=value:db.execute(f'UPDATE "{table}" SET "{column}"=? WHERE rowid=?',(updated,rowid))
        for path,original,updated in json_changes:
            saved=backup_dir/"json"/path.relative_to(root);saved.parent.mkdir(parents=True,exist_ok=True);saved.write_text(original,encoding="utf-8")
            atomic_json(path,updated)
    db.close()
    atomic_json(backup_dir/"migration.json",{"at":utc_now(),"old_data_root":old_root,"new_data_root":str(root),
                "changed_json_files":len(json_changes),"original_measurements_modified":False})
    return backup_dir
