"""Cluster-level references and plausibility checks, separate from star labels."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

ALGORITHM = "gcrp-0.6-ensemble"
UNITS = {"pmra":"mas/yr", "pmdec":"mas/yr", "parallax":"mas", "radial_velocity":"km/s",
         "distance":"kpc", "central_velocity_dispersion":"km/s", "half_light_radius":"arcmin"}
FEATURES = ("pmra","pmdec","parallax","radial_velocity")
SCALES = np.array([1.,1.,1.,10.])


def finite(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def select_references(rows):
    """Only use a PM vector from a single citation. Never average catalogues."""
    def rank(item):
        error = item.get("uncertainty")
        bib = item.get("bibcode") or ""
        year = int(bib[:4]) if bib[:4].isdigit() else 0
        return (error if finite(error) and error > 0 else math.inf, -year,
                bib, item.get("source_id") or "", item["value"], item.get("id") or "")
    selected = {}
    pairs = {}
    for item in sorted((v for v in rows if finite(v.get("value"))), key=rank):
        key = item.get("parameter")
        if key not in UNITS or item.get("unit") != UNITS[key]:
            continue
        if key in ("distance","central_velocity_dispersion","half_light_radius") and item["value"] <= 0:
            continue
        if key in ("pmra","pmdec"):
            origin = item.get("source_id"), item.get("bibcode")
            if all(origin):
                pairs.setdefault(origin, {}).setdefault(key, item)
        else:
            selected.setdefault(key, item)
    complete = [pair for pair in pairs.values() if len(pair)==2]
    if complete:
        selected.update(min(complete, key=lambda pair: max(rank(row) for row in pair.values())))
    return {k:{field:v.get(field) for field in
               ("value","unit","uncertainty","source_id","bibcode","quality","id")} for k,v in selected.items()}


def prior_widths(references, config):
    floors = [config.pm_prior_masyr]*2 + [config.parallax_prior_mas, config.rv_prior_kms]
    return np.array([math.hypot(floor, err if finite(err) and err > 0 else 0.)
                     for floor, name in zip(floors, FEATURES)
                     for err in [references.get(name, {}).get("uncertainty")]])


def core_start(y, observed, r, radius, spatial, config):
    # A deterministic k-nearest-neighbour mode in the inner field. The cap
    # concerns initialization only. Every usable star enters every likelihood.
    order = np.argsort(r, kind="stable")
    count = min(len(y), config.core_seed_limit,
                max(40, int((r <= min(radius/3, 2*spatial)).sum())))
    core = order[:count]
    k = min(count, max(8, int(math.sqrt(count))))
    tree = cKDTree(y[core,:2])
    width = tree.query(y[core,:2], k=[k])[0][:,0]
    peak = y[core[np.argmin(width)],:2]
    neighbours = core[np.atleast_1d(tree.query(peak, k=k)[1])]
    initial = np.median(y[neighbours,:2], axis=0).tolist()
    for j in range(2, y.shape[1]):
        sample = neighbours[observed[neighbours,j]]
        if not len(sample):
            sample = core[observed[core,j]]
        initial.append(float(np.median(y[sample,j])) if len(sample) else 0.)
    return np.asarray(initial)


def review_identity(means, cov, scale_deg, radius, references, config, *, effective=None,
                    selected=None, converged=True, rv_support=None):
    """Inputs are in physical units. These checks do not calibrate posteriors."""
    widths = prior_widths(references, config)
    values = {name:v["value"] for name,v in references.items()}
    sigma = np.sqrt(np.maximum(np.diag(cov), 0.))
    errors, warnings = [], []
    if not np.all(np.isfinite(means)) or not np.all(np.isfinite(sigma)) or not np.isfinite(scale_deg):
        errors.append("nonfinite_fit")
    if not converged:
        errors.append("iteration_limit")
    if effective is not None and (effective < config.minimum_member_weight or selected == 0):
        errors.append("weak_support")
    if scale_deg >= radius * config.max_scale_ratio:
        errors.append("diffuse_profile")
    offsets = {}
    for j,name in enumerate(FEATURES[:len(means)]):
        if name not in values:
            continue
        if j==3 and rv_support is not None and rv_support < config.minimum_rv_weight:
            warnings.append("sparse_rv")
            continue
        offsets[name] = float((means[j]-values[name])/widths[j])
    if "pmra" in offsets and "pmdec" in offsets:
        if math.hypot(offsets["pmra"], offsets["pmdec"]) > config.max_reference_offset:
            errors.append("motion_mismatch")
    else:
        warnings.append("no_motion_reference")
    for name in ("parallax","radial_velocity"):
        if abs(offsets.get(name,0.)) > config.max_reference_offset:
            errors.append(name+"_mismatch")
    if "distance" in values:
        if max(sigma[:2])*4.74047*values["distance"] > config.max_velocity_dispersion_kms:
            errors.append("broad_motion")
    if len(sigma)>3 and sigma[3] > config.max_velocity_dispersion_kms:
        errors.append("broad_rv")
    if sigma[2] > config.max_parallax_dispersion_mas:
        errors.append("broad_parallax")
    elif sigma[2] > config.warn_parallax_dispersion_mas:
        warnings.append("parallax_scatter")
    return {"status":"failed_scientific_check" if errors else "plausible_unvalidated",
            "errors":errors, "warnings":warnings, "offset_in_prior_widths":offsets,
            "fitted_center":dict(zip(FEATURES, map(float,means))),
            "intrinsic_sigma":dict(zip(FEATURES, map(float,sigma))),
            "scale_deg":float(scale_deg), "radius_deg":float(radius),
            "effective_members":effective,"probable_or_high":selected, "rv_support":rv_support}


REASONS = {
    "tree_checks_only":"Для моделей машинного обучения проверены число кандидатов и их концентрация к центру. Динамическая модель XD в итог не вошла.",
    "skipped_model":"Одна или несколько моделей не прошли проверку и исключены из среднего.",
    "training_overlap":"Нет обученной модели без пересечения с выбранной областью неба.",
    "missing_references":"Для моделей машинного обучения нужны справочные движение, расстояние и радиус половинного света.",
    "motion_mismatch":"Собственное движение группы сильно отличается от опубликованного.",
    "parallax_mismatch":"Параллакс группы расходится с опубликованным.",
    "radial_velocity_mismatch":"Лучевая скорость группы расходится с опубликованной.",
    "broad_motion":"Разброс движений слишком велик при указанном расстоянии.",
    "broad_rv":"Слишком большой разброс лучевых скоростей.",
    "broad_parallax":"Слишком большой разброс параллаксов.",
    "parallax_scatter":"Велик разброс параллаксов. Его нельзя трактовать как глубину скопления.",
    "nonfinite_fit":"Параметры группы не удалось оценить.",
    "iteration_limit":"Расчёт не сошёлся за отведённое число шагов.",
    "weak_support":"Слишком мало свидетельств в пользу общей группы.",
    "diffuse_profile":"Распределение группы слишком широкое для выбранной области.",
    "no_motion_reference":"В справочнике нет согласованной пары собственных движений.",
    "no_control":"Для отдельной оценки фона мало данных за пределами скопления.",
    "single_start":"Только один из двух расчётов прошёл проверку.",
    "sparse_rv":"Для надёжной сверки лучевых скоростей мало измерений.",
    "ambiguous_starts":"Разные начальные группы привели к разным спискам кандидатов.",
    "insufficient_fit_sample":"Для расчёта слишком мало звёзд с измеренным движением.",
}


def summary(review):
    if not review:
        return ""
    if review.get("message"):
        return review["message"]
    failed = review["status"]=="failed_scientific_check"
    title = ("Группу не удалось надёжно связать со скоплением." if failed
             else "Группа прошла внутреннюю проверку. Вероятности требуют внешней калибровки.")
    return " ".join([title]+[REASONS.get(key,key) for key in review.get("errors",[])+review.get("warnings",[])])


def saved_review(folder, *, preview=False):
    """Read old snapshots without altering the run or its original results."""
    folder = Path(folder)
    def read(name):
        path = folder/name
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    manual = read("quality_review.json")
    if manual.get("status") == "failed_scientific_check":
        return manual
    model = read("primary_model.json" if preview else "model.json")
    if model.get("identity_check"):
        return model["identity_check"]
    if not model.get("means") or not model.get("intrinsic_covariance"):
        return manual
    from .membership import MembershipConfig
    region = read("config.json").get("region",{})
    if not region.get("radius_deg") or not model.get("scale_deg"):
        return manual
    references = select_references(read("catalogue_snapshot.json").get("literature",[]))
    scales = np.asarray(model.get("feature_scales", SCALES[:len(model["means"][0])]),float)
    if len(scales) not in (3,4):
        return manual
    check = review_identity(np.asarray(model["means"][0])*scales,
                            np.asarray(model["intrinsic_covariance"][0])*np.outer(scales,scales),
                            model["scale_deg"], region["radius_deg"], references,
                            MembershipConfig(), converged=model.get("converged",True))
    return {**check,"legacy":True,"references":references}
