from __future__ import annotations

import hashlib
from pathlib import Path
import xml.etree.ElementTree as ET

from .archive import Archive, local_name
from .storage import atomic_json, utc_now


# These routes are documented by AIP; the schema is discovered, not copied
# from DR3. A route is a declared capability until a real probe succeeds.
DELIVERY_PRODUCTS = frozenset((
    "xp_epoch_spectrum", "epoch_image", "epoch_astrometry", "rvs_epoch_spectrum",
    "epoch_photometry_ccd", "xp_continuous_mean_spectrum", "mcmc_samples_gsp_phot",
    "epoch_photometry", "rvs_mean_spectrum", "residual_image", "grav_lens_xp_mean_spectrum",
))


def relevant(name: str) -> bool:
    n = name.split(".")[-1]
    return (n.startswith(("all_source_", "ap_", "nss_", "vari_", "crowded_field_", "rvs_", "xp_", "epoch_"))
            or n in {"gaia_source", "gaia_source_environment", "dr3_neighbourhood",
                     "spurious_signal", "bright_source_astrometry", "bright_source_epoch_astrometry",
                     "residual_image", "mcmc_samples_gsp_phot", "optical_pair", "synthetic_photometry_gspc",
                     "interstellar_medium_params", "interstellar_medium_spectra", "bh_two_body_orbit",
                     "resolved_pair_orbit", "rv_combined_orbital_solutions", "rv_constrained_multiple_systems",
                     "rv_constrained_single_systems"})


def parse_tables(path: Path) -> list[dict]:
    root = ET.parse(path).getroot()
    tables = []
    for schema in root.iter():
        if local_name(schema.tag) != "schema":
            continue
        schema_name = next((e.text or "" for e in schema if local_name(e.tag) == "name"), "")
        for element in schema:
            if local_name(element.tag) != "table":
                continue
            fields = {local_name(e.tag): e.text or "" for e in element if local_name(e.tag) in ("name", "description")}
            name = fields.get("name", "")
            if "." not in name:
                name = schema_name + "." + name
            if not name.startswith("gaiadr4."):
                continue
            columns = []
            for c in element:
                if local_name(c.tag) != "column":
                    continue
                col = {local_name(e.tag): e.text or "" for e in c}
                dtype = next((e for e in c if local_name(e.tag) == "dataType"), None)
                if dtype is not None:
                    col["datatype_attributes"] = dict(dtype.attrib)
                columns.append(col)
            short = name.split(".")[-1]
            tables.append({"name": name, "description": fields.get("description", ""),
                           "columns": columns, "relevant": relevant(name),
                           "documented_route": "data_delivery" if short in DELIVERY_PRODUCTS else
                           "datalink_fits" if short == "crowded_field_image" else "tap",
                           "access_tested": False})
    return tables


def audit(archive: Archive, *, probe: bool = True) -> dict:
    timestamp = utc_now()
    identity = timestamp.replace(":", "").replace("+", "_")
    folder = archive.store.root / "audit" / identity
    folder.mkdir(parents=True)
    report = {"created_at": timestamp, "provider": "Gaia@AIP", "release": "Gaia DR4",
              "authentication": archive.settings.access_mode,
              "credential_source": archive.settings.credential_source,
              "trust_env": False, "status": "in_progress", "checks": [], "tables": []}
    try:
        for endpoint in ("capabilities", "tables"):
            path = archive.download(archive.settings.tap_url + "/" + endpoint, folder / (endpoint + ".xml"))
            archive.store.register(path, "VOSI " + endpoint, None)
            report["checks"].append({"name": endpoint, "status": "passed", "path": str(path)})
        report["tables"] = parse_tables(folder / "tables.xml")
        if not report["tables"]:
            raise RuntimeError("No Gaia DR4 schema in live TAP metadata")
        if probe:
            sample = archive.query("SELECT TOP 1 source_id FROM gaiadr4.gaia_source", maxrec=2, queue="30s",
                                   format="parquet", expected_rows=1)
            report["checks"].append({"name": "real_dr4_query", "status": "passed", "rows": len(sample)})
            for table in report["tables"]:
                if table["name"] == "gaiadr4.gaia_source":
                    table["access_tested"] = True
        else:
            report["checks"].append({"name": "real_dr4_query", "status": "not_run"})
        report["status"] = "metadata_and_query_verified" if probe else "metadata_verified"
        report["limitations"] = ["Product-specific TAP and delivery routes require individual real tests.",
                                 "This audit is not scientific membership validation."]
    except Exception as exc:
        report["status"] = "incomplete"
        # Deliberately exclude headers, cookies, configuration and response bodies.
        report["checks"].append({"name": "audit_error", "status": "failed", "type": type(exc).__name__})
        report["limitations"] = ["Live audit did not complete; no scientific stage is marked complete."]
    atomic_json(folder / "report.json", report)
    atomic_json(archive.store.root / "audit" / "latest.json", report)
    return report

