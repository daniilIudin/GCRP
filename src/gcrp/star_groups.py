"""A selection is a frozen set of Gaia identifiers scoped to one research run."""
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from zipfile import ZipFile, ZIP_DEFLATED
import zlib

import numpy as np
import pandas as pd

from .storage import utc_now

SCHEMA = """CREATE TABLE IF NOT EXISTS star_groups(
 run_id TEXT NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
 name TEXT NOT NULL, created_at TEXT NOT NULL, metadata TEXT NOT NULL,
 size INTEGER NOT NULL, ids BLOB NOT NULL, PRIMARY KEY(run_id,name))"""


def select_area(frame, x, y, boxes, lassos):
    """Union of regions in plot coordinates. Test the full table, including unsampled points."""
    xx, yy = frame[x].to_numpy(float), frame[y].to_numpy(float)
    chosen = np.zeros(len(xx), dtype=bool)
    for rectangular, regions in ((True,boxes),(False,lassos)):
        for shape in regions:
            a,b = np.asarray(shape["x"],float),np.asarray(shape["y"],float)
            if (a.ndim!=1 or a.shape!=b.shape or len(a)<(2 if rectangular else 3)
                    or not np.isfinite(a).all() or not np.isfinite(b).all()):
                continue
            inside = (xx>=min(a)) & (xx<=max(a)) & (yy>=min(b)) & (yy<=max(b))
            if rectangular:
                chosen |= inside
                continue
            if not inside.any():
                continue
            ix=np.flatnonzero(inside)
            u,v=xx[ix],yy[ix]
            odd=np.zeros(len(u),bool)
            edge=np.zeros(len(u),bool)
            # Even-odd crossing handles concave loops. Include points exactly on edges.
            for i in range(len(a)):
                x0,y0,x1,y1=a[i-1],b[i-1],a[i],b[i]
                if y0==y1:
                    edge |= (v==y0)&(u>=min(x0,x1))&(u<=max(x0,x1))
                else:
                    crossing=(y0>v)!=(y1>v)
                    cut=x0+(v-y0)*((x1-x0)/(y1-y0))
                    odd ^= crossing & (u<cut)
                    edge |= (v>=min(y0,y1))&(v<=max(y0,y1))&(u==cut)
            chosen[ix] |= odd|edge
    return frame.loc[chosen,"source_id"].astype(str).to_numpy()


def save_group(store,run_id,name,ids,meta):
    name=name.strip()
    if not name or len(name)>80 or not len(ids):
        raise ValueError("Выберите звёзды и укажите название группы.")
    values=np.unique(np.asarray(ids,dtype="<i8"))
    with store.connection() as db:
        db.execute(SCHEMA)
        try:
            db.execute("INSERT INTO star_groups VALUES (?,?,?,?,?,?)",
                       (run_id,name,utc_now(),json.dumps(meta,ensure_ascii=False,allow_nan=False),
                        len(values),zlib.compress(values.tobytes(),level=3)))
        except sqlite3.IntegrityError as exc:
            raise ValueError("Выберите другое имя для группы в этом исследовании.") from exc


def list_groups(store,run_id):
    with store.connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='star_groups'").fetchone():
            return {}
        return dict(db.execute("SELECT name,size FROM star_groups WHERE run_id=? ORDER BY created_at DESC",(run_id,)))


def load_group(store,run_id,name):
    with store.connection() as db:
        row=db.execute("SELECT metadata,ids FROM star_groups WHERE run_id=? AND name=?",(run_id,name)).fetchone()
    if row is None:
        raise ValueError("Эта группа больше не сохранена.")
    return {"ids":np.frombuffer(zlib.decompress(row["ids"]),dtype="<i8").astype(str).astype(object),
            "meta":json.loads(row["metadata"]),"name":name}


def remove_group(store,run_id,name):
    with store.connection() as db:
        db.execute("DELETE FROM star_groups WHERE run_id=? AND name=?",(run_id,name))


def group_summary(group):
    fields={"radius_deg":"Радиус, °","phot_g_mean_mag":"G, зв. вел.","BP−RP":"Цвет BP−RP",
            "pmra":"Движение к востоку, mas/год","pmdec":"Движение к северу, mas/год",
            "parallax":"Параллакс, mas","radial_velocity":"Лучевая скорость, км/с",
            "p_member":"Членство, %"}
    if "phot_bp_mean_mag" in group and "phot_rp_mean_mag" in group:
        group=group.assign(**{"BP−RP":group.phot_bp_mean_mag-group.phot_rp_mean_mag})
    rows=[]
    for key,label in fields.items():
        if key not in group:continue
        a=group[key].to_numpy(float)
        a=a[np.isfinite(a)]
        if not len(a):continue
        if key=="p_member":a=a*100
        p16,med,p84=np.percentile(a,[16,50,84])
        rows.append({"Измерение":label,"Есть":len(a),"Медиана":float(med),"16%":float(p16),"84%":float(p84)})
    return pd.DataFrame(rows)


def group_zip(folder,run_id,group,member_file):
    """Use the original files to preserve units and keep calculated results separate."""
    import pyarrow.parquet as pq
    from . import __version__
    buf=BytesIO()
    with ZipFile(buf,"w",compression=ZIP_DEFLATED,compresslevel=3) as archive:
        ids=group['ids']
        archive.writestr("source_ids.csv",pd.DataFrame({"source_id":ids}).to_csv(index=False))
        meta=dict(run_id=run_id,release="Gaia DR4",gcrp=__version__,name=group.get("name"),
                  selection=group["meta"],sources=len(ids),exported=utc_now(),tables={})
        for file,dest in (("normalized.parquet","normalized.csv"),(member_file,"membership.csv")):
            if not file:continue
            table=pq.ParquetFile(Path(folder)/file)
            count=0
            with archive.open(dest,"w",force_zip64=True) as stream:
                for batch in table.iter_batches(batch_size=50000):
                    frame=batch.to_pandas()
                    frame["source_id"]=frame.source_id.astype(str)
                    hit=frame[frame.source_id.isin(ids)]
                    if len(hit):
                        stream.write(hit.to_csv(index=False,header=count==0).encode())
                        count+=len(hit)
                if not count:
                    stream.write(pd.DataFrame(columns=table.schema_arrow.names).to_csv(index=False).encode())
            meta["tables"][dest]={"rows":count,"file":file,"schema":str(table.schema_arrow)}
        meta["notes"]="source_id хранить как текст. normalized.csv содержит подготовленные измерения и координаты. membership.csv содержит результаты модели, вероятности в долях единицы. Выделение не меняет эти значения."
        archive.writestr("metadata.json",json.dumps(meta,ensure_ascii=False,indent=2))
    return buf.getvalue()
