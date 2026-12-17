import json
import shutil

from gcrp.storage import Store,atomic_json,digest_file


def test_moving_data_relocates_references_but_preserves_original_bytes(tmp_path):
    old=tmp_path/'original';store=Store(old)
    raw=old/'raw'/'observations.txt';raw.parent.mkdir();raw.write_text('immutable observation\n')
    checksum=digest_file(raw);store.register(raw,'fixture',None)
    task=store.task('fixture','key',{'input_path':str(raw)})
    store.update_task(task['id'],'complete',result_path=str(raw))
    atomic_json(old/'manifest.json',{'path':str(raw),'sha256':checksum,'url':'https://example.org/source'})
    new=tmp_path/'moved';shutil.copytree(old,new)
    moved=Store(new)
    with moved.connection() as db:
        assert db.execute('SELECT path FROM datasets').fetchone()[0]==str(new/'raw'/'observations.txt')
        assert db.execute('SELECT result_path FROM tasks').fetchone()[0]==str(new/'raw'/'observations.txt')
    manifest=json.loads((new/'manifest.json').read_text())
    assert manifest['path']==str(new/'raw'/'observations.txt')
    assert manifest['url']=='https://example.org/source'
    assert digest_file(new/'raw'/'observations.txt')==checksum
    assert list((new/'backups').glob('relocation-*/gcrp.sqlite'))
