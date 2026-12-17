from pathlib import Path

import pytest
from gcrp.geometry import Region
from gcrp.jobs import Queue
from gcrp.research import Research
from gcrp.run_groups import GROUPS, archive_run, grouped, group_for
from gcrp.storage import Store


def test_status_order_and_creation_time():
    def run(key, state, t, archived=None):
        return dict(id=key, state=state, created_at=t, archived_at=archived)
    rows=[
        run("old","analysed_unvalidated",1), run("cancel","planned",2),
        run("new","analysed_unvalidated",5), run("a","analysed_unvalidated",6,"today"),
        run("pending","interrupted",3), run("partial","data_ready_partial",7),
        run("go","downloading",10), run("error","interrupted",4),
        run("wait","data_ready",11), run("archived","interrupted",12,"today"),
    ]
    groups=grouped(rows,{"pending":{"state":"queued"},"go":{"state":"running"},"cancel":{"state":"cancelled"}})
    assert list(groups)==list(GROUPS)
    assert [[r["id"] for r in group] for group in groups.values()]==[
        ["go","pending"],["new","old"],["wait","partial","error","cancel"],["archived","a"]]
    assert group_for(rows[3],{"state":"running"})==GROUPS[0]


def test_archive_does_not_touch_status_results_or_queue(tmp_path):
    research=Research(Store(tmp_path))
    q=Queue(research)
    with q.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('m3','M3','candidate',10,0)")
    run=research.create("m3",Region(10,0,.7),products=[])
    key=run["id"]
    job=q.enqueue(key)
    with pytest.raises(ValueError,match="Подождите"):
        archive_run(q,key,True)
    assert q.get(job)["state"]=="queued"
    q.cancel(job)
    research.state(key,"interrupted")
    snapshot=research.get(key)
    path=Path(run["folder"])/"config.json"
    original=path.read_bytes()
    archive_run(q,key,True)
    archive_run(q,key,True)
    q=Queue(Research(Store(tmp_path)))
    assert group_for(q.research.list()[0],q.get(job))==GROUPS[3]
    assert q.research.get(key)==snapshot and path.read_bytes()==original
    archive_run(q,key,False)
    assert group_for(q.research.list()[0],q.get(job))==GROUPS[2]
    assert q.list()==[q.get(job)] and not q.has_active(key)
    archive_run(q,key,True)
    again=q.enqueue(key)
    assert not q.research.list()[0]["archived_at"]
    assert group_for(q.research.list()[0],q.get(again))==GROUPS[0]
