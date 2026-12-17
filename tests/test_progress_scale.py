from dataclasses import asdict
from pathlib import Path

import pytest

from gcrp.geometry import Region
from gcrp.ingest import region_manifest_path
from gcrp.progress_scale import retained_fractions, table_fraction
from gcrp.research_progress import TableProgress, research_progress
from gcrp.research_ui import _percent
from gcrp.storage import atomic_json


@pytest.fixture
def run(tmp_path):
    folder = tmp_path / "one"
    folder.mkdir()
    region = Region(10, 0, .5)
    return {"id": "one", "folder": str(folder), "state": "downloading",
            "config": {"region": asdict(region), "positional": ["gaia_source"]}}


def test_single_page_has_two_checks_and_never_finishes_before_final_state(run, tmp_path):
    folder = Path(run["folder"])
    region = Region(**run["config"]["region"])
    path = region_manifest_path(tmp_path, "gaia_source", region)
    atomic_json(folder / "ingestion_progress.json", {
        "stage": "positional", "table": "gaia_source", "tap_tables": [0, 1]})
    results = []
    def observe():
        value = research_progress(tmp_path, run)
        results.append(_percent(value.overall))
        return value
    assert "сколько строк" in observe().action
    status = {"expected_rows": 47663, "position_page_rows": 50000, "pages": []}
    atomic_json(path, status)
    assert "Скачиваем" in observe().action
    status["pages"] = [{"rows": 47663}]
    atomic_json(path, status)
    pending = observe()
    assert pending.table.received == pending.table.total
    assert "Сверяем" in pending.action and pending.fractions == pytest.approx((2/3, 0, 0))
    atomic_json(path, dict(status, status="complete"))
    atomic_json(folder / "ingestion_progress.json", {"stage": "normalizing", "tap_tables": [1, 1]})
    run["state"] = "normalizing"
    for step in range(4):
        atomic_json(folder / "normalization_progress.json", {"steps_completed": step})
        observe()
    run["state"] = "analysing"
    for step in ("primary_membership", "comparison_methods", "summary", "complete"):
        atomic_json(folder / "analysis_progress.json", {"stage": step})
        observe()
    run["state"] = "analysed_unvalidated"
    observe()
    assert results == ["0%", "11,1%", "22,2%", "33,3%", "44,4%", "55,6%", "66,7%",
                       "66,7%", "77,8%", "88,9%", "88,9%", "100%"]


def test_pause_requeue_retry_and_incomplete_input_do_not_reset(run, tmp_path):
    folder = Path(run["folder"])
    step = folder / "ingestion_progress.json"
    atomic_json(step, {"stage": "supplemental", "tap_tables": [1, 3],
                       "batches_by_table": {"a": [5, 10], "b": [3, 4]}})
    progress = research_progress(tmp_path, run)
    assert progress.fractions == pytest.approx((.75, 0, 0))
    run["state"] = "interrupted"
    for state in ("cancelled", "queued"):
        assert research_progress(tmp_path, run, {"state": state}).overall == progress.overall
    atomic_json(step, {"stage": "starting", "tap_tables": [1, 3]})
    run["state"] = "downloading"
    assert research_progress(tmp_path, run).overall == progress.overall
    atomic_json(step, {"stage": "normalizing", "tap_tables": [2, 3]})
    atomic_json(folder / "datasets.json", {"products": {"a": {"status": "interrupted"}}})
    (folder / "normalized.parquet").touch()
    run["state"] = "data_ready_partial"
    partial = research_progress(tmp_path, run)
    assert partial.phases == ("partial", "complete", "pending")
    assert progress.overall < partial.overall < 1
    run["state"] = "downloading"
    assert research_progress(tmp_path, run).overall == partial.overall
    run["state"] = "analysed_unvalidated"
    assert research_progress(tmp_path, run).overall < 1


def test_optional_files_have_separate_work_in_the_download_phase(run, tmp_path):
    folder = Path(run["folder"])
    run["config"].update(delivery=["xp", "rvs"], images=True)
    atomic_json(folder / "ingestion_progress.json", {"stage": "delivery", "tap_tables": [1, 1]})
    assert research_progress(tmp_path, run).overall == pytest.approx(1/9)
    datasets = {"delivery_scope": {"batch_size": 100, "input_source_count": 180,
                                   "empty_flag_batches": {"0": "empty"}},
                "delivery": {"xp:100": {}}}
    atomic_json(folder / "datasets.json", datasets)
    files = research_progress(tmp_path, run)
    assert files.delivery == (3, 4) and files.overall == pytest.approx(1.75/9)
    datasets["delivery"]["rvs:100"] = {}
    atomic_json(folder / "datasets.json", datasets)
    atomic_json(folder / "ingestion_progress.json", {"stage": "images", "tap_tables": [1, 1]})
    images = research_progress(tmp_path, run)
    assert "изображения" in images.action and images.overall == pytest.approx(2/9)


def test_progress_is_per_run_and_clamped_before_rounding(tmp_path):
    assert table_fraction(TableProgress("x", 0, 0, (0, 0))) == .5
    assert table_fraction(TableProgress("x", 50000, 80000, (1, 2))) == .5
    assert _percent(.99999) == "99,9%"
    assert retained_fractions(tmp_path, "a", (.5, 0., 0.)) == (.5, 0., 0.)
    assert retained_fractions(tmp_path, "a", (.2, 0., 0.)) == (.5, 0., 0.)
    assert retained_fractions(tmp_path, "b", (0., 0., 0.)) == (0., 0., 0.)
