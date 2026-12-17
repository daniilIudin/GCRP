from pathlib import Path

import pandas as pd
from streamlit.testing.v1 import AppTest

from gcrp.geometry import Region
from gcrp.jobs import Worker
from gcrp.research import Research
from gcrp.storage import Store, atomic_json


def test_profile_shows_primary_checkpoint_before_final_report(tmp_path, monkeypatch):
    monkeypatch.setenv("GCRP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GCRP_NO_KEYRING", "1")
    monkeypatch.setattr(Worker, "start", lambda worker: worker)
    research = Research(Store(tmp_path))
    with research.store.connection() as db:
        db.execute("INSERT INTO clusters(id,primary_name,status,ra_deg,dec_deg) VALUES ('cl','Preview','candidate',10,0)")
    run = research.create("cl", Region(10, 0, 1), products=[])
    folder = Path(run["folder"])
    research.state(run["id"], "analysing")
    stars = pd.DataFrame({
        "source_id": [9_007_199_254_740_993, 9_007_199_254_740_995],
        "x_deg": [0.0, 0.1], "y_deg": [0.0, 0.1], "radius_deg": [0.0, 0.15],
        "phot_g_mean_mag": [14.0, 15.0], "phot_bp_mean_mag": [14.5, 15.5],
        "phot_rp_mean_mag": [13.5, 14.5], "pmra": [2.0, 3.0], "pmdec": [1.0, 2.0],
        "parallax": [0.1, 0.2], "radial_velocity": [14.0, 13.0],
    })
    stars.to_parquet(folder / "normalized.parquet")
    atomic_json(folder / "datasets.json", {"positional": {}, "products": {}, "delivery": {}})
    atomic_json(folder / "analysis_progress.json", {"stage": "primary_membership"})
    script = Path(__file__).parents[1] / "src" / "gcrp" / "ui.py"
    app = AppTest.from_file(str(script), default_timeout=15)
    app.query_params["cluster"] = "cl"
    app.run()
    assert not app.exception
    assert [value.label for value in app.metric] == ["Источники Gaia в области"]

    pd.DataFrame({
        "source_id": stars.source_id, "p_member": [0.94, 0.35], "p_astrometry": [0.94, 0.35],
        "category": ["high_probability_member", "uncertain"],
    }).to_parquet(folder / "primary_membership.parquet")
    atomic_json(folder / "primary_checkpoint.json", {"key": "fixture"})
    atomic_json(folder / "analysis_progress.json", {"stage": "comparison_methods", "primary_checkpoint_ready": True})
    app.run()
    assert not app.exception
    assert next(value for value in app.metric if value.label == "Сумма вероятностей членства").value == "1.3"
    assert any("Основные вероятности готовы" in item.value for item in app.info)
    assert not (folder / "report.json").exists()
    assert all(item.label != "Сформировать локальный архив" for item in app.button)
