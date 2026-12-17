import json
from pathlib import Path

from gcrp.storage import Store,atomic_json
from gcrp.research import Research
from gcrp.geometry import Region


def test_new_analysis_inherits_parent_metadata_despite_archive_schema_update(tmp_path):
    research=Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")
    audit=tmp_path/'audit'/'latest.json'
    atomic_json(audit,{'tables':[],'version':'original'})
    parent=research.create('c',Region(10,0,1),products=[])
    original=json.loads((Path(parent['folder'])/'archive_schema_reference.json').read_text())
    atomic_json(audit,{'tables':[{'name':'new_table'}],'version':'later'})
    cloned=research.clone_analysis(parent['id'],{'field_components':2})
    reference=json.loads((Path(cloned['folder'])/'archive_schema_reference.json').read_text())
    assert reference==original
    assert json.loads(Path(reference['path']).read_text())['version']=='original'
