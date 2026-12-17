from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import re
import uuid

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .storage import Store, atomic_json, utc_now, digest_file


SIMBAD_TAP = "https://simbad.cfa.harvard.edu/simbad/sim-tap"
SIMBAD_RELEASE = "CfA mirror, CDS reports ingestion through 2026-10-14"
SCOPE = "b.otype IN ('GlC','Gl?')"
SCHEMA = """
CREATE TABLE IF NOT EXISTS catalogue_sources (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL,
 retrieved_at TEXT NOT NULL, metadata_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clusters (
 id TEXT PRIMARY KEY, primary_name TEXT NOT NULL, status TEXT NOT NULL,
 ra_deg REAL, dec_deg REAL, host_galaxy TEXT,
 gaia_status TEXT NOT NULL DEFAULT 'not_assessed',
 simbad_oid INTEGER UNIQUE
);
CREATE TABLE IF NOT EXISTS cluster_aliases (
 cluster_id TEXT NOT NULL REFERENCES clusters(id), name TEXT NOT NULL,
 normalized TEXT NOT NULL, source_id TEXT NOT NULL REFERENCES catalogue_sources(id),
 PRIMARY KEY(cluster_id,name,source_id)
);
CREATE INDEX IF NOT EXISTS idx_alias_search ON cluster_aliases(normalized);
CREATE INDEX IF NOT EXISTS idx_cluster_host ON clusters(host_galaxy);
CREATE TABLE IF NOT EXISTS cluster_catalogue_records (
 cluster_id TEXT NOT NULL REFERENCES clusters(id),
 source_id TEXT NOT NULL REFERENCES catalogue_sources(id),
 external_id TEXT NOT NULL, original_json TEXT NOT NULL,
 PRIMARY KEY(cluster_id,source_id,external_id)
);
CREATE TABLE IF NOT EXISTS literature_parameters (
 id TEXT PRIMARY KEY, cluster_id TEXT NOT NULL REFERENCES clusters(id),
 source_id TEXT NOT NULL REFERENCES catalogue_sources(id),
 parameter TEXT NOT NULL, value REAL, uncertainty REAL, unit TEXT,
 bibcode TEXT, quality TEXT, original_json TEXT NOT NULL,
 UNIQUE(cluster_id,source_id,parameter)
);
CREATE TABLE IF NOT EXISTS cluster_host_evidence (
 cluster_id TEXT NOT NULL REFERENCES clusters(id),
 source_id TEXT NOT NULL REFERENCES catalogue_sources(id),
 host_name TEXT NOT NULL, host_type TEXT, membership REAL, bibcode TEXT,
 PRIMARY KEY(cluster_id,source_id,host_name)
);
CREATE TABLE IF NOT EXISTS cluster_redirects (
 old_id TEXT PRIMARY KEY REFERENCES clusters(id),
 new_id TEXT NOT NULL REFERENCES clusters(id),
 source_id TEXT NOT NULL REFERENCES catalogue_sources(id),
 created_at TEXT NOT NULL, reason TEXT NOT NULL,
 CHECK(old_id!=new_id)
);
CREATE TABLE IF NOT EXISTS cluster_identity_events (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
 old_id TEXT NOT NULL, new_id TEXT NOT NULL,
 source_id TEXT NOT NULL, original_json TEXT NOT NULL
);
"""


def normalized_name(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", value.upper().removeprefix("NAME "))


def number(value):
    try:
        val = float(value)
        import math
        return val if math.isfinite(val) else None
    except (TypeError, ValueError):
        return None


class Catalogue:
    def __init__(self, store: Store):
        self.store = store
        with store.connection() as db:
            db.executescript(SCHEMA)

    def search(self, term: str = "", host: str | None = None, limit: int = 100,offset:int=0,gaia_status=None,
               *, with_research: bool = False) -> list[dict]:
        return self.find(term,host,limit,offset,gaia_status,with_research=with_research,decorate=False).rows

    def find(self,term="",host=None,limit=100,offset=0,gaia_status=None,*,with_research=False,decorate=True):
        from .cluster_search import find
        with self.store.connection() as db:
            db.execute("BEGIN")
            return find(db,term,host,limit,offset,gaia_status,with_research=with_research,decorate=decorate)

    def resolve_exact(self,term):
        """For unattended runs, never select a partial match or a spelling suggestion."""
        from .cluster_search import find
        with self.store.connection() as db:
            match=find(db,term,limit=2,exact_only=True)
        if match.total!=1:
            raise ValueError("Cluster name is ambiguous or absent; use a unique catalogue alias")
        return match.rows[0]

    def get(self, cluster_id: str) -> dict:
        with self.store.connection() as db:
            requested_id = cluster_id
            visited = set()
            while True:
                if cluster_id in visited:
                    raise ValueError("Cycle in catalogue identity redirects")
                visited.add(cluster_id)
                redirect = db.execute("SELECT new_id FROM cluster_redirects WHERE old_id=?", (cluster_id,)).fetchone()
                if not redirect: break
                cluster_id = redirect["new_id"]
            row = db.execute("SELECT * FROM clusters WHERE id=?", (cluster_id,)).fetchone()
            if not row:
                raise KeyError(cluster_id)
            result = dict(row)
            result["requested_id"] = requested_id
            result["aliases"] = [r[0] for r in db.execute("SELECT DISTINCT name FROM cluster_aliases WHERE cluster_id=?", (cluster_id,))]
            result["literature"] = [dict(r) for r in db.execute("SELECT * FROM literature_parameters WHERE cluster_id=?", (cluster_id,))]
            result["host_evidence"] = [dict(r) for r in db.execute("SELECT * FROM cluster_host_evidence WHERE cluster_id=?", (cluster_id,))]
            return result


class SimbadImporter:
    """Independent public-catalogue client. Gaia credentials are never reused."""

    def __init__(self, catalogue: Catalogue, endpoint: str = SIMBAD_TAP):
        self.catalogue = catalogue
        self.store = catalogue.store
        self.endpoint = endpoint.rstrip("/")
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["User-Agent"] = "GCRP/0.1 catalogue research"
        self.session.mount("https://", HTTPAdapter(max_retries=Retry(
            total=2, backoff_factor=1, allowed_methods=("GET",), status_forcelist=(429, 502, 503, 504))))
        self.folder = self.store.root / "raw" / "catalogues" / "simbad" / "2026-12-10"
        self.folder.mkdir(parents=True, exist_ok=True)

    def count(self, from_where: str) -> int:
        response = self.session.get(self.endpoint + "/sync", params={"REQUEST": "doQuery",
                   "LANG": "ADQL", "FORMAT": "csv", "QUERY": "SELECT COUNT(*) AS n " + from_where},
                   timeout=(15, 60))
        response.raise_for_status()
        rows = list(csv.DictReader(response.text.splitlines()))
        if len(rows) != 1:
            raise ValueError("Catalogue count query did not return one row")
        return int(next(iter(rows[0].values())))

    def fetch(self, label: str, selection: str, from_where: str) -> tuple[Path, int]:
        query = "SELECT " + selection + " " + from_where
        key = hashlib.sha256((self.endpoint + "\n" + query).encode()).hexdigest()[:16]
        path = self.folder / (label + "-" + key + ".csv")
        manifest = path.with_suffix(".json")
        if path.exists() and manifest.exists():
            metadata = json.loads(manifest.read_text())
            if digest_file(path) != metadata["sha256"]:
                raise ValueError("Cached catalogue snapshot was modified")
            return path, metadata["rows"]
        expected = self.count(from_where)
        partial = path.with_suffix(".csv.part")
        response = self.session.get(self.endpoint + "/sync", params={"REQUEST": "doQuery",
                    "LANG": "ADQL", "FORMAT": "csv", "QUERY": query, "MAXREC": expected + 1},
                    timeout=(15, 120), stream=True)
        response.raise_for_status()
        with partial.open("wb") as out:
            for block in response.iter_content(1024 * 1024):
                if block: out.write(block)
        with partial.open(encoding="utf-8-sig", newline="") as f:
            actual = sum(1 for _ in csv.DictReader(f))
        if actual != expected:
            raise ValueError(f"Catalogue result incomplete or changed: expected {expected}, received {actual}")
        partial.replace(path)
        metadata = {"provider": "SIMBAD", "endpoint": self.endpoint, "query": query,
                    "rows": actual, "retrieved_at": utc_now(), "sha256": digest_file(path),
                    "version": SIMBAD_RELEASE,
                    "scope": "All entries with primary object type GlC or Gl? in this SIMBAD mirror snapshot"}
        atomic_json(manifest, metadata)
        self.store.register(path, "SIMBAD " + label, query, actual, metadata,
                            provider="SIMBAD", release=SIMBAD_RELEASE)
        return path, actual

    def import_all(self) -> dict:
        base = "FROM basic AS b WHERE " + SCOPE
        fields = ("b.oid,b.main_id,b.otype,b.ra,b.dec,b.coo_bibcode,b.coo_qual,b.pmra,b.pmdec,"
                  "b.pm_bibcode,b.pm_qual,b.plx_value,b.plx_err,b.plx_bibcode,b.plx_qual,"
                  "b.rvz_radvel,b.rvz_err,b.rvz_bibcode,b.rvz_qual,b.galdim_majaxis,"
                  "b.galdim_minaxis,b.galdim_bibcode,b.galdim_qual")
        basic, n_basic = self.fetch("basic", fields, base)
        aliases, n_alias = self.fetch("identifiers", "b.oid,i.id",
                          "FROM basic AS b JOIN ident AS i ON i.oidref=b.oid WHERE " + SCOPE)
        hosts, n_hosts = self.fetch("hosts", "b.oid,p.main_id AS host_name,p.otype AS host_type,h.membership,h.link_bibcode",
                          "FROM basic AS b JOIN h_link AS h ON h.child=b.oid JOIN basic AS p ON p.oid=h.parent "
                          "WHERE " + SCOPE + " AND p.otype IN ('G','LSB','bCG','SBG','H2G','EmG','AGN','SyG','Sy1','Sy2','rG','LIN','QSO','Bla','BLL','GiP','GiG','GiC','BiC')")
        source_id = "simbad-" + digest_file(basic)[:16]
        with self.store.connection() as db:
            db.execute("INSERT OR IGNORE INTO catalogue_sources VALUES (?,?,?,?,?)",
                       (source_id, "SIMBAD", SIMBAD_RELEASE, utc_now(), json.dumps({"basic": str(basic),
                        "aliases": str(aliases), "hosts": str(hosts), "expected": n_basic})))
            ids = {}
            with basic.open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    oid = int(row["oid"])
                    identity = str(uuid.uuid5(uuid.NAMESPACE_URL, "https://simbad.u-strasbg.fr/oid/" + str(oid)))
                    ids[oid] = identity
                    db.execute("INSERT OR IGNORE INTO clusters(id,primary_name,status,ra_deg,dec_deg,simbad_oid) VALUES (?,?,?,?,?,?)",
                               (identity, row["main_id"], "confirmed" if row["otype"] == "GlC" else "candidate",
                                number(row["ra"]), number(row["dec"]), oid))
                    db.execute("INSERT OR IGNORE INTO cluster_aliases VALUES (?,?,?,?)",
                               (identity, row["main_id"], normalized_name(row["main_id"]), source_id))
                    db.execute("INSERT OR IGNORE INTO cluster_catalogue_records VALUES (?,?,?,?)",
                               (identity, source_id, str(oid), json.dumps(row, ensure_ascii=False)))
                    parameters = (("pmra","pmra",None,"mas/yr","pm_bibcode","pm_qual"),
                                  ("pmdec","pmdec",None,"mas/yr","pm_bibcode","pm_qual"),
                                  ("parallax","plx_value","plx_err","mas","plx_bibcode","plx_qual"),
                                  ("radial_velocity","rvz_radvel","rvz_err","km/s","rvz_bibcode","rvz_qual"),
                                  ("angular_major_diameter","galdim_majaxis",None,"arcmin","galdim_bibcode","galdim_qual"))
                    for parameter, value, error, unit, bib, qual in parameters:
                        if number(row[value]) is not None:
                            pid = str(uuid.uuid5(uuid.NAMESPACE_URL, source_id + identity + parameter))
                            db.execute("INSERT OR IGNORE INTO literature_parameters VALUES (?,?,?,?,?,?,?,?,?,?)",
                                       (pid, identity, source_id, parameter, number(row[value]), number(row.get(error)),
                                        unit, row[bib], row[qual], json.dumps({"value": row[value],
                                        "error": row.get(error), "adopted_by": "SIMBAD"})))
            with aliases.open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    db.execute("INSERT OR IGNORE INTO cluster_aliases VALUES (?,?,?,?)",
                               (ids[int(row["oid"])], row["id"], normalized_name(row["id"]), source_id))
            with hosts.open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    db.execute("INSERT OR IGNORE INTO cluster_host_evidence VALUES (?,?,?,?,?,?)",
                               (ids[int(row["oid"])], source_id, row["host_name"], row["host_type"],
                                number(row["membership"]), row["link_bibcode"]))
            # Only unambiguous documented galaxy parents become the displayed host.
            db.execute("""UPDATE clusters SET host_galaxy=(SELECT MIN(h.host_name) FROM cluster_host_evidence h
              WHERE h.cluster_id=clusters.id) WHERE id IN (SELECT cluster_id FROM cluster_host_evidence
              GROUP BY cluster_id HAVING COUNT(DISTINCT host_name)=1)""")
            registered = db.execute("SELECT COUNT(*) FROM cluster_catalogue_records WHERE source_id=?", (source_id,)).fetchone()[0]
            if registered != n_basic:
                raise ValueError("Imported cluster count differs from source count")
        report = {"source_id": source_id, "objects": n_basic, "identifiers": n_alias,
                  "host_links": n_hosts, "source_version": SIMBAD_RELEASE,
                  "limitations": ["Complete for selected primary types in this dated mirror; not a claim of a complete universal census.",
                                  "Additional catalogues and classification disagreements remain to be reconciled.",
                                  "Gaia data availability has not been inferred from inclusion in this catalogue."]}
        atomic_json(self.store.root / "catalogue_import.json", report)
        return report
