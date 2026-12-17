from __future__ import annotations

import json
from pathlib import Path
import re
import uuid

from astropy import units as u
from astropy.coordinates import SkyCoord
import requests

from .catalogue import Catalogue, normalized_name, number
from .storage import digest_file, utc_now, atomic_json


HARRIS_URL = "https://physics.mcmaster.ca/Fac_Harris/"
BIBCODE = "1996AJ....112.1487H"


def parse_harris(text: str) -> dict:
    """Read the original December 2010 fixed-width catalogue without
    collapsing blank values and shifting subsequent columns.
    """
    records = {}
    mode = None
    definitions = {
        2: [("metallicity_feh",12,18,"dex"),("reddening_ebv",22,28,"mag"),
            ("horizontal_branch_v",29,34,"mag"),("distance_modulus_v",35,40,"mag"),
            ("integrated_v",41,46,"mag"),("absolute_integrated_v",47,53,"mag"),
            ("integrated_u_b",54,60,"mag"),("integrated_b_v",61,66,"mag"),
            ("integrated_v_r",67,72,"mag"),("integrated_v_i",73,78,"mag"),
            ("ellipticity",85,90,"")],
        3: [("radial_velocity",12,19,"km/s"),("radial_velocity_lsr",26,33,"km/s"),
            ("central_velocity_dispersion",34,41,"km/s"),("king_concentration",48,54,""),
            ("core_radius",57,64,"arcmin"),("half_light_radius",65,70,"arcmin"),
            ("central_surface_brightness_v",71,78,"mag/arcsec2"),
            ("log_central_luminosity_density",79,85,"log10(Lsun/pc3)"),
            ("log_core_relaxation_time",86,92,"log10(yr)"),
            ("log_half_mass_relaxation_time",93,98,"log10(yr)")]
    }
    for line in text.splitlines():
        if "ID" in line and "R_Sun" in line: mode = 1; continue
        if line.strip().startswith("ID") and "[Fe/H]" in line: mode = 2; continue
        if line.strip().startswith("ID") and "sig_v" in line: mode = 3; continue
        if mode is None or not line.startswith(" "): continue
        name = line[1:11].strip()
        if mode == 1:
            ra, dec = line[24:36].strip(), line[37:49].strip()
            if not re.fullmatch(r"\d+\s+\d+\s+[\d.]+", ra): continue
            if not re.fullmatch(r"[+-]\d+\s+\d+\s+[\d.]+", dec): continue
            coord = SkyCoord(ra, dec, unit=(u.hourangle, u.deg))
            records[name] = {"name": name, "alias": line[11:24].strip(),
                "ra_deg": float(coord.ra.deg), "dec_deg": float(coord.dec.deg),
                "raw_lines": {"part_i": line}, "parameters": {}}
            distance = number(line[67:73])
            if distance is not None:
                records[name]["parameters"]["distance"] = {"value": distance, "unit": "kpc", "uncertainty": None}
        elif name in records:
            record = records[name]
            record["raw_lines"]["part_ii" if mode == 2 else "part_iii"] = line
            for parameter, start, stop, unit in definitions[mode]:
                value = number(line[start:stop])
                if value is not None:
                    error = number(line[20:25]) if parameter == "radial_velocity" else (
                            number(line[42:47]) if parameter == "central_velocity_dispersion" else None)
                    record["parameters"][parameter] = {"value": value, "unit": unit, "uncertainty": error}
            if mode == 3:
                record["core_collapsed_flag"] = "c" in line[48:57].lower()
    match = re.search(r"for\s+(\d+)\s+objects classified", text)
    if match and len(records) != int(match.group(1)):
        raise ValueError("Harris catalogue count differs from its published object count")
    if any(len(r["raw_lines"]) != 3 for r in records.values()):
        raise ValueError("Missing Harris catalogue section for one or more objects")
    if not records:
        raise ValueError("No Harris records parsed")
    return records


def import_harris(catalogue: Catalogue) -> dict:
    store = catalogue.store
    folder = store.root / "raw" / "catalogues" / "harris-2010"
    folder.mkdir(parents=True, exist_ok=True)
    session = requests.Session(); session.trust_env = False
    for filename in ("mwgc.dat", "mwgc.ref"):
        path = folder / filename
        if not path.exists():
            response = session.get(HARRIS_URL + filename, timeout=(15, 60))
            response.raise_for_status()
            temporary = path.with_suffix(path.suffix + ".part")
            temporary.write_bytes(response.content); temporary.replace(path)
        store.register(path, "Harris " + filename, None,
            metadata={"url": HARRIS_URL + filename, "bibcode": BIBCODE,
                      "version": "December 2010", "licence": "Free redistribution with original-source credit; see original notice"},
            provider="Harris", release="December 2010")
    records = parse_harris((folder / "mwgc.dat").read_text())
    source_id = "harris2010-" + digest_file(folder / "mwgc.dat")[:16]
    review = []; merged = 0; added = 0
    with store.connection() as db:
        db.execute("INSERT OR IGNORE INTO catalogue_sources VALUES (?,?,?,?,?)",
                   (source_id, "Harris", "December 2010", utc_now(),
                    json.dumps({"url": HARRIS_URL + "mwgc.dat", "bibliography": str(folder / "mwgc.ref"), "bibcode": BIBCODE})))
        for name, record in records.items():
            names = [name] + ([record["alias"]] if record["alias"] else [])
            # SIMBAD uses the generic object prefix 'Cl' for e.g. Cl Pal 5.
            # Try the explicit identifier variants, always verifying position.
            norms = sorted({normalized_name(x) for x in names} | {normalized_name("Cl " + x) for x in names})
            candidates = list(db.execute("SELECT DISTINCT c.id,c.ra_deg,c.dec_deg,c.simbad_oid FROM clusters c JOIN cluster_aliases a "
                 "ON a.cluster_id=c.id WHERE c.status!='merged' AND a.normalized IN (" + ",".join("?" for _ in norms) + ")", norms))
            matching = []
            for candidate in candidates:
                if candidate["ra_deg"] is not None and candidate["dec_deg"] is not None:
                    sep = SkyCoord(record["ra_deg"]*u.deg, record["dec_deg"]*u.deg).separation(
                          SkyCoord(candidate["ra_deg"]*u.deg, candidate["dec_deg"]*u.deg)).arcmin
                    if sep < 5:
                        matching.append(dict(candidate))
            simbad_matching = [c for c in matching if c["simbad_oid"] is not None]
            if len(simbad_matching) == 1 or len(matching) == 1:
                identity = (simbad_matching[0] if len(simbad_matching)==1 else matching[0])["id"]
                merged += 1
                previous_id = str(uuid.uuid5(uuid.NAMESPACE_URL, HARRIS_URL + "#" + normalized_name(name)))
                if previous_id != identity and db.execute("SELECT 1 FROM clusters WHERE id=? AND status!='merged'", (previous_id,)).fetchone():
                    before = {"cluster": dict(db.execute("SELECT * FROM clusters WHERE id=?", (previous_id,)).fetchone()),
                              "records": [dict(x) for x in db.execute("SELECT * FROM cluster_catalogue_records WHERE cluster_id=?", (previous_id,))]}
                    db.execute("INSERT INTO cluster_identity_events VALUES (?,?,?,?,?,?)", (str(uuid.uuid4()), utc_now(),
                               previous_id, identity, source_id, json.dumps(before, ensure_ascii=False)))
                    for table in ("cluster_aliases","cluster_catalogue_records","literature_parameters","cluster_host_evidence"):
                        db.execute(f"UPDATE OR IGNORE {table} SET cluster_id=? WHERE cluster_id=?", (identity, previous_id))
                    db.execute("UPDATE clusters SET status='merged' WHERE id=?", (previous_id,))
                    db.execute("INSERT OR REPLACE INTO cluster_redirects VALUES (?,?,?,?,?)", (previous_id, identity,
                               source_id, utc_now(), "Harris name, explicit Cl identifier variant and centre agree"))
            elif candidates:
                # Preserve evidence rather than creating an unreviewed duplicate.
                review.append({"name": name, "reason": "ambiguous or position-disagreeing identifier", "record": record})
                continue
            else:
                identity = str(uuid.uuid5(uuid.NAMESPACE_URL, HARRIS_URL + "#" + normalized_name(name)))
                inserted = db.execute("INSERT OR IGNORE INTO clusters(id,primary_name,status,ra_deg,dec_deg,host_galaxy) VALUES (?,?,?,?,?,?)",
                           (identity, name, "classified_in_harris2010", record["ra_deg"], record["dec_deg"], "Milky Way"))
                added += inserted.rowcount
            db.execute("UPDATE clusters SET host_galaxy='Milky Way' WHERE id=? AND host_galaxy IS NULL", (identity,))
            for alias in names:
                db.execute("INSERT OR IGNORE INTO cluster_aliases VALUES (?,?,?,?)",
                           (identity, alias, normalized_name(alias), source_id))
            db.execute("INSERT OR IGNORE INTO cluster_catalogue_records VALUES (?,?,?,?)",
                       (identity, source_id, name, json.dumps(record, ensure_ascii=False)))
            for parameter, value in record["parameters"].items():
                pid = str(uuid.uuid5(uuid.NAMESPACE_URL, source_id + identity + parameter))
                db.execute("INSERT OR IGNORE INTO literature_parameters VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (pid, identity, source_id, parameter, value["value"], value["uncertainty"], value["unit"],
                            BIBCODE, "compilation; see original reference file", json.dumps(record["raw_lines"])))
    report = {"source": source_id, "published_objects": len(records), "matched": merged,
              "added": added, "identity_review_required": review,
              "status": "complete_for_source" if not review else "identity_review_required"}
    atomic_json(store.root / "harris_import.json", report)
    return report
