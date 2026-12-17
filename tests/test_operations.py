import json
from pathlib import Path

import keyring
import pytest

from gcrp.config import Settings, TOKEN_KEYS
from gcrp.geometry import Region
from gcrp.maintenance import cleanup_candidates, remove_candidates, storage_sizes, vacuum_database
from gcrp.profile import check_access, classify_access
from gcrp.research import Research
from gcrp.storage import Store, atomic_json


@pytest.mark.parametrize(("status", "detail", "expected"), [
    (200, "", "available"),
    (401, "", "unauthorized"),
    (403, "Invalid token", "forbidden"),
    (403, "Quota exceeded", "quota"),
    (429, "", "quota"),
    (503, "", "http_error"),
])
def test_access_statuses(status, detail, expected):
    assert classify_access(status, detail) == expected


def test_access_audit_omits_token(tmp_path, monkeypatch):
    def probe(label, url, token):
        assert token == "fixture-value"
        return {"service": label, "url": url, "http_status": 200, "state": "available"}

    monkeypatch.setattr("gcrp.profile._probe", probe)
    result = check_access(Settings(tmp_path, token="fixture-value", credential_source="keyring"))
    audit = (tmp_path / "audit" / "access_check.json").read_text(encoding="utf-8")
    assert result["mode"] == "token" and len(result["checks"]) == 2
    assert "fixture-value" not in audit
    assert "fixture-value" not in repr(Settings(tmp_path, token="fixture-value"))


def test_profile_updates_without_replacing_worker(tmp_path, monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    from gcrp.jobs import Worker

    for key in (*TOKEN_KEYS, "GCRP_ENV_FILE", "GCRP_NO_KEYRING"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GCRP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GCRP_ENV_FILE", str(tmp_path / ".env"))
    saved = {}
    monkeypatch.setattr(keyring, "get_password", lambda service, user: saved.get(user))
    monkeypatch.setattr(keyring, "set_password", lambda service, user, token: saved.update({user: token}))
    monkeypatch.setattr(keyring, "delete_password", lambda service, user: saved.pop(user))
    workers = []

    def start(worker):
        workers.append(worker)
        return worker

    monkeypatch.setattr(Worker, "start", start)
    st.cache_resource.clear()
    try:
        app = AppTest.from_file(
            str(Path(__file__).parents[1] / "src" / "gcrp" / "ui.py"), default_timeout=12,
        ).run()
        assert not app.exception and len(workers) == 1
        assert any("anonymous" in item.value for item in app.sidebar.caption)
        widget = next(item for item in app.sidebar.text_input if item.label == "Токен Gaia@AIP")
        widget.set_value("abcd-fixture")
        next(btn for btn in app.sidebar.button if btn.label.startswith("Сохранить в")).click().run()
        assert not app.exception and len(workers) == 1
        assert any("token: abcd…" in item.value for item in app.sidebar.caption)
        assert workers[0].settings.token == "abcd-fixture"
        assert all("abcd-fixture" not in item.value for item in app.sidebar.caption)
        next(btn for btn in app.sidebar.button if btn.label == "Удалить сохранённый токен").click().run()
        assert not app.exception and not saved
        assert len(workers) == 1 and workers[0].settings.access_mode == "anonymous"
        app.sidebar.radio[0].set_value("Хранилище").run()
        assert not app.exception and any(item.value == "Хранилище" for item in app.title)
    finally:
        st.cache_resource.clear()


def test_dotenv_does_not_leave_credentials_in_environment(tmp_path, monkeypatch):
    for key in (*TOKEN_KEYS, "GCRP_ENV_FILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GCRP_NO_KEYRING", "1")
    env = tmp_path / ".env"
    env.write_text("GAIA_TOKEN=abcd-fixture\nGCRP_DATA_DIR=data-dir\n", encoding="utf-8")
    assert Settings.load(tmp_path).credential_source == "dotenv"
    assert Settings.load(tmp_path).data_dir == tmp_path / "data-dir"
    env.unlink()
    assert Settings.load(tmp_path).access_mode == "anonymous"


def test_cleanup_preserves_pinned_snapshot_and_originals(tmp_path):
    store = Store(tmp_path)
    research = Research(store)
    with store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('c','Fixture','candidate',10,0)")
    atomic_json(tmp_path / "audit" / "latest.json", {"test": "snapshot"})
    run = research.create("c", Region(10, 0, 1), products=[])
    marker = Path(run["folder"]) / "archive_schema_reference.json"
    pinned = Path(json.loads(marker.read_text(encoding="utf-8"))["path"])
    unused = pinned.with_name("f" * 64 + ".json")
    atomic_json(unused, {"test": "unreferenced"})
    original = tmp_path / "raw" / "result.json"
    atomic_json(original, {"gaia_source": 1})
    store.register(original, "catalogue", None)
    backup = tmp_path / "backups" / "relocation-00000000-0000-4000-8000-000000000000"
    atomic_json(backup / "migration.json", {"test": "backup"})
    backup_link = backup.with_name("relocation-00000000-0000-4000-8000-000000000001")
    try:
        backup_link.symlink_to(original.parent, target_is_directory=True)
    except OSError:
        pass
    assert storage_sizes(store)["raw"] == original.stat().st_size
    approved = [item.relative for item in cleanup_candidates(store)]
    assert set(approved) == {item.relative_to(tmp_path).as_posix() for item in (unused, backup)}
    with pytest.raises(ValueError):
        remove_candidates(store, [pinned.relative_to(tmp_path).as_posix()])
    assert len(remove_candidates(store, approved)) == 2
    assert pinned.is_file() and original.is_file()
    vacuum_database(store)
    with store.connection() as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
