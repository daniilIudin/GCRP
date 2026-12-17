"""Read-only comparison of local search with the 0.6.0 SQLite lookup."""
import argparse
import json
from pathlib import Path
import sqlite3
import statistics
import time

from gcrp.catalogue import normalized_name
from gcrp.cluster_search import find


def benchmark(db):
    db.row_factory=sqlite3.Row
    total=db.execute("select count(*) from clusters where status!='merged'").fetchone()[0]
    by_host=db.execute("select id,primary_name from clusters where status!='merged' and host_galaxy='Milky Way'").fetchall()
    pairs=list(by_host)+db.execute("select id,primary_name from clusters where status!='merged' and coalesce(host_galaxy,'')!='Milky Way' order by id limit 120").fetchall()
    failed=[]
    for cid,name in pairs:
        page=find(db,name)
        if cid not in {r['id'] for r in page.rows}:
            failed.append(name)
    queries=['M3','М13','NGC 6205','NGC 5139','Омега Центавра','Omega Centauri','47 Tucanae','NGC 104','Арп 2','NGC 5466','NGC 7078','Паломар 5','6205','5139','47','13','M','NGC','Terzan','Омега Центвара','NCG 5139','???']
    stats=[]
    for term in queries:
        key=normalized_name(term)
        previous=db.execute("""SELECT count(*) FROM clusters c WHERE c.status!='merged' AND
             EXISTS (SELECT 1 FROM cluster_aliases a WHERE a.cluster_id=c.id AND a.normalized LIKE ?)""",('%'+key+'%',)).fetchone()[0]
        previous_time=[]
        current_time=[]
        for _ in range(4):
            t=time.perf_counter()
            db.execute("""SELECT c.* FROM clusters c WHERE c.status!='merged' AND
             EXISTS (SELECT 1 FROM cluster_aliases a WHERE a.cluster_id=c.id AND a.normalized LIKE ?)
             ORDER BY EXISTS (SELECT 1 FROM cluster_aliases a WHERE a.cluster_id=c.id AND a.normalized=?) DESC,c.primary_name LIMIT 13""",('%'+key+'%',key)).fetchall()
            previous_time.append(1000*(time.perf_counter()-t))
            t=time.perf_counter()
            current=find(db,term,limit=12,decorate=True)
            current_time.append(1000*(time.perf_counter()-t))
        stats.append(dict(term=term,old_total=previous,new_total=current.total,first=[' '.join(c['primary_name'].split()) for c in current.rows[:4]],suggestions=current.suggestions,
            old_ms=round(statistics.median(previous_time),2),new_ms=round(statistics.median(current_time),2)))
    output=dict(catalogue_total=total,milky_way_targets=len(by_host),other_targets=len(pairs)-len(by_host),missing_primary=failed,queries=stats,
                median_old_ms=statistics.median(x['old_ms'] for x in stats),median_new_ms=statistics.median(x['new_ms'] for x in stats))
    return output


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--database",type=Path,default=Path("data/gcrp.sqlite"))
    args=cli.parse_args()
    connection=sqlite3.connect(args.database.resolve().as_uri()+"?mode=ro",uri=True)
    try:
        report=benchmark(connection)
    finally:
        connection.close()
    print(json.dumps(report,indent=2,ensure_ascii=False))
    if report["missing_primary"]:
        raise SystemExit(1)
