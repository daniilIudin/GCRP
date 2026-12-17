from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from gcrp.storage import atomic_json
from gcrp.structure import observed_structure, structure_run


def test_spherical_centroid_across_ra_wrap_and_weighted_shape():
    ra0 = 359.99
    ra = np.repeat([(ra0 - .1) % 360, (ra0 + .1) % 360, ra0, ra0], 10)
    dec = np.repeat([0, 0, -.05, .05], 10)
    result = observed_structure(np.r_[ra, 5], np.r_[dec, 0], np.r_[np.ones(40), np.nan],
                                {"ra": ra0, "dec": 0, "radius_deg": 1})
    estimate = result["estimate"]
    assert abs(estimate["centroid_icrs_ra_deg"] - ra0) < 1e-9
    assert abs(estimate["centroid_icrs_dec_deg"]) < 1e-9
    assert abs(estimate["half_weight_radius_arcmin"] - 3) < 1e-9
    assert abs(estimate["projected_moment_ellipticity"] - .5) < 1e-6
    assert abs(estimate["major_axis_position_angle_deg_east_of_north"] - 90) < 1e-8
    assert result["unscored_source_count"] == 1
    assert result["spatial_uncertainty"]["status"] == "insufficient_spatial_balance"


def test_spatial_uncertainty_reacts_to_removing_contiguous_sectors():
    phi = (np.arange(120) + .5) * 2 * np.pi / 120
    result = observed_structure(30 + .1 * np.sin(phi), .05 * np.cos(phi), np.ones(120),
                                {"ra": 30, "dec": 0, "radius_deg": .5})
    uncertainty = result["spatial_uncertainty"]
    assert uncertainty["status"] == "conditional_block_jackknife"
    assert uncertainty["standard_errors"]["centroid_east_offset_arcmin"] > 0
    assert uncertainty["standard_errors"]["half_weight_radius_arcmin"] > 0


def test_structure_run_aligns_by_source_id_and_keeps_old_version(tmp_path):
    class ResearchFixture:
        def get(self, run_id):
            return {"folder": tmp_path, "config": {"region": {"ra": 30, "dec": 0, "radius_deg": .5}}}

    n = 20
    ids = [str(2**60 + i) for i in range(n)]
    right = np.r_[np.full(n // 2, 29.9), np.full(n // 2, 30.1)]
    pq.write_table(pa.table({"source_id": ids, "ra": right, "dec": np.zeros(n)}), tmp_path / "normalized.parquet")
    path = tmp_path / "membership.parquet"
    pq.write_table(pa.table({"source_id": ids[::-1], "p_member": [1.] * 10 + [0.] * 10}), path)
    atomic_json(tmp_path / "report.json", {"status": "analysed_unvalidated"})
    first = structure_run(ResearchFixture(), "sample")
    assert abs(first["estimate"]["centroid_icrs_ra_deg"] - 30.1) < 1e-8
    assert structure_run(ResearchFixture(), "sample") == first
    pq.write_table(pa.table({"source_id": ids, "p_member": [1.] * 10 + [0.] * 10}), path)
    second = structure_run(ResearchFixture(), "sample")
    assert abs(second["estimate"]["centroid_icrs_ra_deg"] - 29.9) < 1e-8
    assert first["analysis_version"] != second["analysis_version"]
    assert len(list(Path(tmp_path).glob("structure/*/report.json"))) == 2
