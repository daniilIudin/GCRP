from __future__ import annotations

import json
from pathlib import Path

from .archive import Archive
from .products import data_delivery, source_product_records
from .storage import atomic_json,utc_now,digest_file


DELIVERY_SELECTIONS={
    "epoch_astrometry":("all_source_flags","has_epoch_astrometry=True"),
    "epoch_photometry":("all_source_flags","has_epoch_photometry=True"),
    "epoch_photometry_ccd":("all_source_flags","has_epoch_photometry=True"),
    "xp_continuous_mean_spectrum":("all_source_flags","has_xp=True"),
    "xp_epoch_spectrum":("all_source_flags","has_epoch_xp=True"),
    "rvs_mean_spectrum":("all_source_flags","has_rvs>0"),
    "rvs_epoch_spectrum":("all_source_flags","has_epoch_rvs>0"),
    "mcmc_samples_gsp_phot":("all_source_flags","has_mcmc_gspphot=True"),
    "epoch_image":("all_source_flags","has_epoch_image=True"),
    "residual_image":("all_source_flags","has_residual_image=True"),
    "grav_lens_xp_mean_spectrum":("grav_lens_component","source_id IS NOT NULL AND n_obs >= 20 AND bp_flux > 0 AND rp_flux > 0 AND is_quasar = True"),
}

SPECTRAL_PROBE_FIELDS = {
    "xp_epoch_spectrum": {"transit_id", "bp_pseudo_wavelength", "rp_pseudo_wavelength"},
    "grav_lens_xp_mean_spectrum": {"bp_coefficients", "rp_coefficients", "bp_n_epoch"},
}


def probe_delivery_products(settings,store):
    """One documented eligible source per product; never a cluster census."""
    path=store.root/"audit"/"delivery_products_probe.json"
    report=json.loads(path.read_text()) if path.exists() else {"created_at":utc_now(),"checks":{},
        "scope":"One-source access and format tests only; does not validate epoch completeness or membership."}
    archive=Archive(settings,store)
    for product,(table,where) in DELIVERY_SELECTIONS.items():
        previous = report["checks"].get(product, {})
        if previous.get("status") == "nonempty_delivery_verified":continue
        check = {"selection_table": table, "selection_condition": where}
        try:
            sample=archive.query(f"SELECT TOP 1 source_id FROM gaiadr4.{table} WHERE {where}",
                maxrec=2,queue="30s",format="parquet",expected_rows=1)
            check.update(source_id=str(sample["source_id"][0]), input_job=sample.meta["gcrp_remote_job_url"])
            delivered=data_delivery(archive,check["input_job"],product,len(sample))
            check.update(delivered, sha256=digest_file(Path(delivered["path"])))
            if delivered["rows"] and product in SPECTRAL_PROBE_FIELDS:
                rows = source_product_records(Path(delivered["path"]), [check["source_id"]])
                if len(rows) != delivered["rows"] or not SPECTRAL_PROBE_FIELDS[product] <= set(rows[0]):
                    raise ValueError("Delivered schema or source identifier does not match the probe")
                check["returned_source_and_schema_verified"] = True
            check["status"] = "nonempty_delivery_verified" if delivered["rows"] else "delivery_empty_for_probe_source"
        except Exception as error:
            check.update(status="interrupted", error_type=type(error).__name__)
        if previous and previous != check:
            report.setdefault("previous_checks", {}).setdefault(product, []).append(previous)
        report["checks"][product]=check;report["updated_at"]=utc_now();atomic_json(path,report)
        print(json.dumps({"product":product,**{k:check[k] for k in ("status","rows","format","error_type") if k in check}}),flush=True)
    return report
