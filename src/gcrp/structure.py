from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pyarrow.compute as pc
import pyarrow.parquet as pq

from .storage import atomic_json, digest_file, utc_now


METHOD = "observed-spherical-moments-v1"
ARCMIN_PER_RADIAN = 60 * 180 / np.pi


def _unit_vectors(ra, dec):
    a, d = np.deg2rad(ra), np.deg2rad(dec)
    return np.column_stack((np.cos(d) * np.cos(a), np.cos(d) * np.sin(a), np.sin(d)))


def _basis(direction):
    longitude = np.arctan2(direction[1], direction[0])
    east = np.array([-np.sin(longitude), np.cos(longitude), 0.0])
    return np.stack((east, np.cross(direction, east)))


def _separation(vectors, direction):
    # Chord lengths are stable for tiny separations at the cluster centre.
    chord = np.linalg.norm(vectors - direction, axis=-1)
    return 2 * np.arcsin(np.minimum(1.0, chord / 2))


def _weighted_median(values, weights):
    order = np.argsort(values, kind="stable")
    cumulative = np.cumsum(weights[order])
    return float(values[order[np.searchsorted(cumulative, cumulative[-1] / 2)]])


def _estimate(vectors, weights, origin, basis):
    total = float(weights.sum())
    effective_count = float(total**2 / np.dot(weights, weights)) if total > 0 else 0.0
    if total < 5 or effective_count < 8:
        return {"status": "insufficient_weight_support", "weight_sum": total, "effective_count": effective_count}
    centre = weights @ vectors
    norm = np.linalg.norm(centre)
    if norm <= 1e-10 * total:
        return {"status": "undefined_centroid", "weight_sum": total, "effective_count": effective_count}
    centre /= norm
    tangent = vectors @ _basis(centre).T
    covariance = (tangent.T * weights) @ tangent / total
    values, axes = np.linalg.eigh(covariance)
    ellipticity = angle = rms_major = rms_minor = None
    if values[-1] > 0:
        rms_minor, rms_major = np.sqrt(np.maximum(values, 0.0)) * ARCMIN_PER_RADIAN
        ellipticity = 1.0 - rms_minor / rms_major
        if ellipticity > 1e-6:
            angle = np.rad2deg(np.arctan2(axes[0, -1], axes[1, -1])) % 180
    radius = _weighted_median(_separation(vectors, centre), weights)
    offset = basis @ centre
    offsets = np.arctan2(offset, origin @ centre) * ARCMIN_PER_RADIAN
    ra = np.rad2deg(np.arctan2(centre[1], centre[0])) % 360
    dec = np.rad2deg(np.arctan2(centre[2], np.linalg.norm(centre[:2])))
    return {
        "status": "estimated",
        "weight_sum": total,
        "effective_count": effective_count,
        "centroid_icrs_ra_deg": float(ra),
        "centroid_icrs_dec_deg": float(dec),
        "centroid_east_offset_arcmin": float(offsets[0]),
        "centroid_north_offset_arcmin": float(offsets[1]),
        "half_weight_radius_arcmin": radius * ARCMIN_PER_RADIAN,
        "projected_moment_ellipticity": None if ellipticity is None else float(ellipticity),
        "major_axis_position_angle_deg_east_of_north": None if angle is None else float(angle),
        "major_axis_rms_arcmin": None if rms_major is None else float(rms_major),
        "minor_axis_rms_arcmin": None if rms_minor is None else float(rms_minor),
    }


def _sector_uncertainty(vectors, weights, origin, basis, primary, sectors):
    tangential = vectors @ basis.T
    position_angle = np.arctan2(tangential[:, 0], tangential[:, 1])
    blocks = np.floor(sectors * ((position_angle / (2 * np.pi)) % 1)).astype(int) % sectors
    block_weights = np.bincount(blocks, weights=weights, minlength=sectors)
    total = float(block_weights.sum())
    effective = float(total**2 / np.dot(block_weights, block_weights))
    result = {
        "method": "delete-one equal-angle sky sectors with a refitted centroid and fixed membership weights",
        "sector_count": sectors,
        "sector_angle_deg": 360 / sectors,
        "effective_sector_count": effective,
        "max_sector_weight_fraction": float(block_weights.max() / total),
        "sector_weights": block_weights.tolist(),
        "standard_errors": {},
    }
    # A highly imbalanced footprint does not support an equal-group jackknife.
    if np.any(block_weights <= 0) or effective < sectors / 2 or block_weights.max() > total / 3:
        return {**result, "status": "insufficient_spatial_balance"}
    estimates = []
    for block in range(sectors):
        retained = blocks != block
        estimate = _estimate(vectors[retained], weights[retained], origin, basis)
        if estimate["status"] != "estimated":
            return {**result, "status": "a_deleted_sector_has_insufficient_support"}
        estimates.append(estimate)
    fields = (
        "centroid_east_offset_arcmin", "centroid_north_offset_arcmin", "half_weight_radius_arcmin",
        "projected_moment_ellipticity",
    )
    for field in fields:
        if primary[field] is None or any(estimate[field] is None for estimate in estimates):
            continue
        values = np.array([estimate[field] for estimate in estimates])
        result["standard_errors"][field] = float(np.sqrt((sectors - 1) * np.var(values)))
    angle = "major_axis_position_angle_deg_east_of_north"
    shape = "projected_moment_ellipticity"
    result["position_angle_status"] = "undefined_or_unstable_under_sector_deletion"
    if primary[angle] is not None and all(estimate[angle] is not None for estimate in estimates):
        shifts = (np.array([estimate[angle] for estimate in estimates]) - primary[angle] + 90) % 180 - 90
        maximum_shift = float(np.max(np.abs(shifts)))
        result["max_leave_one_sector_position_angle_shift_deg"] = maximum_shift
        if maximum_shift <= 45 and primary[shape] > result["standard_errors"].get(shape, np.inf):
            result["position_angle_status"] = "local_axial_scatter_reportable"
            result["standard_errors"][angle] = float(np.sqrt((sectors - 1) * np.var(shifts)))
    return {**result, "status": "conditional_block_jackknife"}


def observed_structure(ra_deg, dec_deg, p_member, region, *, sectors=12):
    """Describe the footprint and conditional membership-weighted detections."""
    if not 8 <= sectors <= 36:
        raise ValueError("Choose 8 to 36 spatial sectors")
    if not 0 < region["radius_deg"] <= 90:
        raise ValueError("Choose a finite research radius in (0, 90] degrees")
    ra, dec, p = (np.asarray(values, dtype=float) for values in (ra_deg, dec_deg, p_member))
    if ra.ndim != 1 or ra.shape != dec.shape or ra.shape != p.shape:
        raise ValueError("RA, Dec and membership must be aligned one-dimensional arrays")
    scored = np.isfinite(p)
    if np.any(scored & ((p < 0) | (p > 1))):
        raise ValueError("Finite membership values must be in [0, 1]")
    valid = np.isfinite(ra) & np.isfinite(dec) & (ra >= 0) & (ra < 360) & (np.abs(dec) <= 90)
    retained = valid & scored & (p > 0)
    weights = p[retained]
    vectors = _unit_vectors(ra[retained], dec[retained])
    origin = _unit_vectors([region["ra"]], [region["dec"]])[0]
    basis = _basis(origin)
    result = {
        "method_version": METHOD,
        "scope": "Observed probability-weighted Gaia detections in the saved input sample",
        "region": dict(region),
        "input_source_count": len(ra),
        "scored_source_count": int(scored.sum()),
        "unscored_source_count": int((~scored).sum()),
        "invalid_coordinate_count": int((~valid).sum()),
        "positive_weight_valid_coordinate_count": int(retained.sum()),
        "limitations": [
            "Membership weights remain fixed. Uncertainty from membership fitting, crowding and Gaia spatial systematics needs separate analysis.",
            "Survey resolution, extinction, crowding, pipeline choice and footprint boundaries can shift the measurements.",
            "Ellipticity uses orthographic moments about the spherical centroid. A small weighted population at large radii can dominate these moments.",
            "The half-weight radius describes detected source counts weighted by P. A half-light radius or a physical three-dimensional size requires additional data.",
            "The spatial sensitivity depends on the sector layout. Nearby sectors can share systematics, so the standard errors are conditional diagnostics.",
            "The moment major-axis direction is descriptive. An angular sensitivity is reported only if sector deletions keep the axis locally identifiable.",
        ],
    }
    main = _estimate(vectors, weights, origin, basis)
    result["estimate"] = main
    if main["status"] != "estimated":
        return result
    inside_radius = np.rad2deg(_separation(vectors, origin))
    result["weight_fraction_outside_configured_cone"] = float(
        weights[inside_radius > region["radius_deg"] + 1e-8].sum() / weights.sum()
    )
    result["aperture_sensitivity"] = []
    for fraction in (0.25, 0.5, 1.0):
        radius = fraction * region["radius_deg"]
        inside = inside_radius <= radius + 1e-8
        estimate = _estimate(vectors[inside], weights[inside], origin, basis)
        result["aperture_sensitivity"].append({
            "aperture_radius_arcmin": radius * 60,
            "retained_weight_fraction": estimate["weight_sum"] / main["weight_sum"],
            **estimate,
        })
    result["spatial_uncertainty"] = _sector_uncertainty(vectors, weights, origin, basis, main, sectors)
    return result


def structure_run(research, run_id, *, sectors=12):
    """Save a separately reproducible structure report from a completed run."""
    run = research.get(run_id)
    folder = Path(run["folder"])
    normalized = folder / "normalized.parquet"
    membership = folder / "membership.parquet"
    if not normalized.is_file() or not membership.is_file() or not (folder / "report.json").is_file():
        raise ValueError("Finish membership analysis before measuring observed structure")
    config = run["config"]["region"]
    signature = {
        "run_id": run_id,
        "normalized_sha256": digest_file(normalized),
        "membership_sha256": digest_file(membership),
        "structure_source_sha256": digest_file(Path(__file__)),
        "region": config,
        "sectors": sectors,
        "sector_method": METHOD,
        "numpy_version": np.__version__,
    }
    key = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()[:20]
    path = folder / "structure" / key / "report.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    positions = pq.read_table(normalized, columns=["source_id", "ra", "dec"])
    predictions = pq.read_table(membership, columns=["source_id", "p_member"])
    ids, prediction_ids = positions["source_id"], predictions["source_id"]
    if ids.null_count or prediction_ids.null_count or len(ids) != len(prediction_ids):
        raise ValueError("Structure requires the same complete source ID list in both inputs")
    if pc.count_distinct(ids).as_py() != len(ids) or pc.count_distinct(prediction_ids).as_py() != len(ids):
        raise ValueError("Structure inputs contain duplicate source identifiers")
    probabilities = predictions["p_member"]
    if not pc.all(pc.equal(ids, prediction_ids)).as_py():
        indices = pc.index_in(ids, value_set=prediction_ids)
        if indices.null_count:
            raise ValueError("Structure inputs do not contain matching source IDs")
        probabilities = pc.take(probabilities, indices)
    source_report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    model_file = folder / "model.json"
    parent_model = json.loads(model_file.read_text(encoding="utf-8")) if model_file.exists() else {}
    report = observed_structure(positions["ra"].to_numpy(), positions["dec"].to_numpy(),
                                probabilities.to_numpy(), config, sectors=sectors)
    report.update(
        created_at=utc_now(),
        analysis_version=key,
        input_provenance=signature,
        parent_membership_status=source_report.get("status"),
        parent_membership_converged=source_report.get("model_converged", parent_model.get("converged")),
        parent_ingestion_scope=source_report.get("ingestion_scope", {}),
    )
    atomic_json(path, report)
    return report
