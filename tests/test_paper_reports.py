from pathlib import Path
from zipfile import ZipFile

from gcrp.paper_content import Table, load_paper_report
from gcrp.reports import build_report
from gcrp.storage import atomic_json, digest_file


class SavedReport:
    def __init__(self, path):
        self.path = path

    def get(self, _):
        return {"folder": self.path, "algorithm": "gcrp-test", "config": {"region": {"ra": 30, "dec": 0, "radius_deg": .5}}}


def _fixture(folder: Path):
    atomic_json(folder / "report.json", {"created_at": "2026-12-10T11:30:00+00:00", "sources": 17,
        "membership_counts": {"high_probability_member": 5, "insufficient_data": 12}, "parameters": {},
        "not_estimated": {"age": "not estimated"}, "ingestion_scope": {"positional_tables": ["gaia_source"]}})
    atomic_json(folder / "catalogue_snapshot.json", {"primary_name": "Скопление", "literature": []})
    atomic_json(folder / "validation" / "old-check" / "metrics.json", {
        "created_at": "2026-12-10T11:30:00+00:00", "reference_path": "/private/science/hugs-v1/matches.parquet",
        "independence": "HST_relative", "matched_rows": 9, "threshold": .9, "known_positive": 5, "known_negative": 0,
        "precision_among_labelled_sources": 0.0, "recall_among_scored_labelled_positives": .6})
    return SavedReport(folder)


def test_print_metrics_exclude_stale_precision_without_known_negative_labels(tmp_path):
    paper = load_paper_report(_fixture(tmp_path), "sample")
    comparison = next(value for value in paper.sections[1] if isinstance(value, Table))
    rows = dict(comparison.rows)
    assert rows["Точность отбора среди размеченных"] == "н/д"
    assert rows["Доля отобранных членов с оценкой P"] == "60,00 %"
    assert rows["Доля отобранных членов с учётом неоценённых"] == "н/д"


def test_pdf_and_docx_reports_protect_input_and_local_path(tmp_path):
    research = _fixture(tmp_path)
    original = digest_file(tmp_path / "report.json")
    pdf = build_report(research, "sample", tmp_path / "exports" / "sample.pdf")
    docx = build_report(research, "sample", tmp_path / "exports" / "sample.docx")
    data = pdf.read_bytes()
    assert data.startswith(b"%PDF-") and b"/FontFile2" in data
    with ZipFile(docx) as archive:
        xml = archive.read("word/document.xml").decode()
        assert "Скопление" in xml and "н/д" in xml and "<w:tbl>" in xml
        assert "/private/science/" not in xml and original in xml
        assert "https://doi.org/10.17909/T9810F" in archive.read("word/_rels/document.xml.rels").decode()
    assert digest_file(tmp_path / "report.json") == original
