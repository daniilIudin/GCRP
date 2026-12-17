from __future__ import annotations

from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

import pyarrow as pa
import pyarrow.parquet as pq

from .catalogue import normalized_name
from .geometry import Region
from .storage import atomic_json, digest_file, utc_now


MANIFEST="gcrp-research.json"
FORMAT="gcrp-research-v1"
FILES={
    "config.json","catalogue_snapshot.json","datasets.json","normalization.json",
    "normalized.parquet","membership.parquet","model.json","report.json",
    "radial_profile.csv","literature_comparison.csv",
}
REQUIRED={"config.json","catalogue_snapshot.json","datasets.json","normalized.parquet"}
CATALOGUE_SOURCE="gcrp_shared_research"


def _json(path):
    data=json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data,dict):
        raise ValueError(f"Неверное содержимое файла {path.name}.")
    return data


def _portable(metadata):
    if isinstance(metadata,list):
        return [_portable(item) for item in metadata]
    if isinstance(metadata,dict):
        return {key:_portable(value) for key,value in metadata.items()
                if not (key.endswith("_path") or key in {"path","folder","job_url","remote_url","delivery_job",
                                                       "token","authorization"})}
    return metadata


def _shared_datasets(data):
    result=_portable(data)
    for group in ("positional","products"):
        for table in result[group].values():
            table["pages"]=[]
    result["delivery"]={}
    result.pop("images",None)
    result["shared_without_raw"]=True
    return result


def _assert_idle(research, run_id):
    with research.store.connection() as db:
        queue=db.execute("SELECT 1 FROM sqlite_master WHERE name='job_queue' AND type='table'").fetchone()
        if queue and db.execute("SELECT 1 FROM job_queue WHERE run_id=? AND state IN ('queued','running')",(run_id,)).fetchone():
            raise ValueError("Файл можно подготовить после завершения текущего запуска.")


def export_snapshot(research, run_id):
    _assert_idle(research,run_id)
    run=research.get(run_id)
    folder=Path(run["folder"])
    if not all((folder/name).is_file() for name in REQUIRED):
        raise ValueError("Сначала дождитесь подготовки таблиц.")
    if run["state"] in {"downloading","normalizing","analysing"}:
        raise ValueError("Сохраните снимок после завершения текущего этапа.")
    if (folder/"report.json").is_file()!=((folder/"membership.parquet").is_file()):
        raise ValueError("Дождитесь сохранения полного результата.")
    if (folder/"report.json").is_file():
        verify_membership(folder,_json(folder/"report.json"))
    target=research.store.root/"shares"
    target.mkdir(exist_ok=True)
    destination=target/f"GCRP-{run_id}.gcrp.zip"
    source={key:run[key] for key in ("id","created_at","algorithm")}
    if (folder/"shared_snapshot.json").is_file():
        source=_json(folder/"shared_snapshot.json")["source"]
    manifest={"format":FORMAT,"source":source,"files":{}}
    with tempfile.NamedTemporaryFile(dir=target,suffix=".part",delete=False) as file:
        temporary=Path(file.name)
    try:
        with ZipFile(temporary,"w",ZIP_DEFLATED,compresslevel=1) as archive:
            for name in sorted(FILES):
                path=folder/name
                if not path.is_file():
                    continue
                if path.suffix==".json":
                    metadata=_json(path)
                    data=_shared_datasets(metadata) if name=="datasets.json" else _portable(metadata)
                    content=json.dumps(data,ensure_ascii=False,sort_keys=True).encode("utf-8")
                    archive.writestr(name,content)
                    manifest["files"][name]={"bytes":len(content),"sha256":hashlib.sha256(content).hexdigest()}
                else:
                    digest=hashlib.sha256()
                    size=0
                    with path.open("rb") as original,archive.open(name,"w",force_zip64=True) as entry:
                        while chunk:=original.read(1024*1024):
                            size+=len(chunk)
                            digest.update(chunk)
                            entry.write(chunk)
                    manifest["files"][name]={"bytes":size,"sha256":digest.hexdigest()}
            archive.writestr(MANIFEST,json.dumps(manifest,ensure_ascii=False,sort_keys=True))
        _assert_idle(research,run_id)
        if research.get(run_id)["updated_at"]!=run["updated_at"]:
            raise ValueError("Состояние исследования изменилось. Подготовьте файл ещё раз.")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def _extract_snapshot(upload, staging):
    with ZipFile(upload) as archive:
        infos=archive.infolist()
        if len(infos)>len(FILES)+1 or len({info.filename for info in infos})!=len(infos):
            raise ValueError("В архиве есть лишние или повторяющиеся файлы.")
        meta=archive.getinfo(MANIFEST)
        if meta.file_size>1024**2:
            raise ValueError("Некорректное описание архива.")
        manifest=json.loads(archive.read(meta))
        if not isinstance(manifest,dict):
            raise ValueError("Некорректное описание архива.")
        files=manifest.get("files")
        names={item.filename for item in infos}
        if (manifest.get("format")!=FORMAT or not isinstance(files,dict) or not REQUIRED<=files.keys()<=FILES
                or names!=set(files)|{MANIFEST}):
            raise ValueError("Этот ZIP не является файлом исследования GCRP.")
        if ("report.json" in files)!=("membership.parquet" in files):
            raise ValueError("В архиве отсутствует часть научного результата.")
        source=manifest.get("source")
        if not isinstance(source,dict) or not all(isinstance(source.get(key),str) for key in ("id","created_at","algorithm")):
            raise ValueError("В описании исследования отсутствуют дата или алгоритм.")
        source={"id":str(UUID(source["id"])),"created_at":datetime.fromisoformat(source["created_at"]).isoformat(),
                "algorithm":source["algorithm"]}
        if sum(archive.getinfo(name).file_size for name in files)>shutil.disk_usage(staging).free:
            raise ValueError("На диске не хватает места для исследования.")
        for name, expected in files.items():
            info=archive.getinfo(name)
            if not isinstance(expected,dict) or info.file_size!=expected.get("bytes"):
                raise ValueError(f"Размер файла {name} отличается от описания.")
            with archive.open(info) as original,(staging/name).open("wb") as output:
                shutil.copyfileobj(original,output)
            if digest_file(staging/name)!=expected.get("sha256"):
                raise ValueError(f"Нарушена контрольная сумма файла {name}.")
    signature=json.dumps(manifest,sort_keys=True,separators=(",",":")).encode("utf-8")
    return source,hashlib.sha256(signature).hexdigest()


def _index_aliases(db, identity, stars):
    has_aliases="raw_ids_json" in stars.schema_arrow.names
    columns=["source_id","raw_ids_json"] if has_aliases else ["source_id"]
    for batch in stars.iter_batches(columns=columns,batch_size=25_000):
        rows=[]
        for star in batch.to_pylist():
            canonical=str(star["source_id"])
            aliases=json.loads(star["raw_ids_json"]) if has_aliases and star["raw_ids_json"] else []
            if not isinstance(aliases,list):
                raise ValueError("Неверная таблица соответствий Gaia source_id.")
            for alias in set(map(str,aliases))|{canonical}:
                if not alias.isascii() or not alias.isdecimal() or not 0<int(alias)<2**63:
                    raise ValueError("Некорректный Gaia source_id в архиве.")
                rows.append((identity,alias,canonical,"shared research"))
        db.executemany("INSERT INTO source_aliases VALUES (?,?,?,?)",rows)


def _save_cluster(db, snapshot):
    identity=str(UUID(snapshot["id"]))
    oid=snapshot.get("simbad_oid")
    if isinstance(oid,int) and not isinstance(oid,bool):
        existing=db.execute("SELECT id FROM clusters WHERE simbad_oid=?",(oid,)).fetchone()
        if existing:
            identity=existing[0]
    else:
        oid=None
    visited=set()
    while redirect:=db.execute("SELECT new_id FROM cluster_redirects WHERE old_id=?",(identity,)).fetchone():
        if identity in visited:
            raise ValueError("Циклическая ссылка в каталоге скоплений.")
        visited.add(identity)
        identity=redirect[0]
    if db.execute("SELECT 1 FROM clusters WHERE id=?",(identity,)).fetchone():
        return identity
    name=snapshot["primary_name"].strip()
    if not name:
        raise ValueError("В архиве отсутствует название скопления.")
    db.execute("""INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg,host_galaxy,simbad_oid)
                  VALUES (?,?,?,?,?,?,?)""",(identity,name,"candidate",snapshot.get("ra_deg"),
                                              snapshot.get("dec_deg"),snapshot.get("host_galaxy"),oid))
    db.execute("INSERT OR IGNORE INTO catalogue_sources VALUES (?,?,?,?,?)",
               (CATALOGUE_SOURCE,"GCRP research exchange",FORMAT,utc_now(),"{}"))
    for alias in set(snapshot.get("aliases",[]))|{name}:
        db.execute("INSERT OR IGNORE INTO cluster_aliases VALUES (?,?,?,?)",
                   (identity,alias,normalized_name(alias),CATALOGUE_SOURCE))
    return identity


def verify_membership(folder,report):
    """Verify identity and order, including older results without checksums."""
    path=folder/"membership.parquet"
    source=folder/"normalized.parquet"
    for item,expected in [(path,report.get("membership_sha256")),
                          (source,(report.get("inputs") or {}).get("normalized_sha256"))]:
        if expected and digest_file(item)!=expected:
            raise ValueError("Контрольная сумма таблицы не совпадает с отчётом.")
    with closing(pq.ParquetFile(source)) as stars, closing(pq.ParquetFile(path)) as members:
        if ("source_id" not in members.schema_arrow.names or members.metadata.num_rows!=stars.metadata.num_rows
                or report.get("sources",stars.metadata.num_rows)!=stars.metadata.num_rows):
            raise ValueError("Число строк не совпадает с отчётом.")
        if not (pa.types.is_string(members.schema_arrow.field("source_id").type) or
                pa.types.is_large_string(members.schema_arrow.field("source_id").type)):
            raise ValueError("Ожидаются строковые идентификаторы Gaia.")
        def ids(reader):
            for batch in reader.iter_batches(columns=["source_id"],batch_size=65536):
                yield batch.column(0).cast(pa.large_string())
        for left,right in zip(ids(stars),ids(members),strict=True):
            if left.null_count or not left.equals(right):
                raise ValueError("Идентификаторы Gaia в таблице членства и измерениях не совпадают.")


def import_snapshot(research, upload):
    root=research.store.root/"research"
    root.mkdir(exist_ok=True)
    identity=str(uuid4())
    destination=root/identity
    installed=False
    try:
        with tempfile.TemporaryDirectory(prefix=".sharing-",dir=root) as scratch:
            staging=Path(scratch)
            source, fingerprint=_extract_snapshot(upload,staging)
            for name in FILES-{"datasets.json"}:
                path=staging/name
                if path.suffix==".json" and path.is_file():
                    atomic_json(path,_portable(_json(path)))
            config=_json(staging/"config.json")
            Region(**config["region"])
            if not isinstance(config.get("model"),dict):
                raise ValueError("В архиве отсутствуют настройки модели членства.")
            snapshot=_json(staging/"catalogue_snapshot.json")
            datasets=_shared_datasets(_json(staging/"datasets.json"))
            atomic_json(staging/"datasets.json",datasets)
            with closing(pq.ParquetFile(staging/"normalized.parquet")) as stars:
                if "source_id" not in stars.schema_arrow.names or not pa.types.is_string(stars.schema_arrow.field("source_id").type):
                    raise ValueError("В архиве отсутствует таблица Gaia source_id.")
                count=stars.metadata.num_rows
            report=(staging/"report.json").is_file()
            if report:
                results=_json(staging/"report.json")
                verify_membership(staging,results)
                report_fields={"parameters":dict,"kinematics":dict,"not_estimated":dict,"limitations":list,
                               "membership_counts":dict,"status":str,"created_at":str}
                with closing(pq.ParquetFile(staging/"membership.parquet")) as members:
                    if (not {"source_id","p_member","category"}<=set(members.schema_arrow.names)
                            or members.metadata.num_rows!=count
                            or "apparent_rotation" not in results
                            or not all(isinstance(results.get(key),kind) for key,kind in report_fields.items())):
                        raise ValueError("Таблица членства и отчёт не соответствуют данным исследования.")
            atomic_json(staging/"shared_snapshot.json",{"source":source,"fingerprint":fingerprint,"imported_at":utc_now()})
            with research.store.connection() as db:
                db.execute("""CREATE TABLE IF NOT EXISTS shared_snapshots (
                  fingerprint TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE REFERENCES research_runs(id) ON DELETE CASCADE
                )""")
                db.execute("BEGIN IMMEDIATE")
                previous=db.execute("SELECT run_id FROM shared_snapshots WHERE fingerprint=?",(fingerprint,)).fetchone()
                if previous:
                    return previous[0]
                cluster_id=_save_cluster(db,snapshot)
                db.execute("INSERT INTO research_runs VALUES (?,?,?,?,?,?,?,?,?)",
                           (identity,cluster_id,source["algorithm"],"analysed_unvalidated" if report else "data_ready",
                            json.dumps(config,ensure_ascii=False),source["created_at"],utc_now(),str(destination),None))
                with closing(pq.ParquetFile(staging/"normalized.parquet")) as stars:
                    _index_aliases(db,identity,stars)
                db.execute("INSERT INTO shared_snapshots VALUES (?,?)",(fingerprint,identity))
                staging.rename(destination)
                installed=True
    except (BadZipFile,KeyError,TypeError,pa.ArrowInvalid,sqlite3.IntegrityError) as exc:
        if installed:
            shutil.rmtree(destination)
        raise ValueError("Архив GCRP повреждён или имеет неподдерживаемый формат.") from exc
    except BaseException:
        if installed:
            shutil.rmtree(destination)
        raise
    return identity
