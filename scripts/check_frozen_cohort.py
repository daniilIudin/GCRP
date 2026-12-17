"""Re-evaluate three membership models against existing, local crossmatches."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from gcrp import __version__
from gcrp.analysis import serializable
from gcrp.cluster_identity import select_references
from gcrp.fast_models import COLUMNS
from gcrp.membership import MembershipConfig, determine
from gcrp.storage import digest_file
from gcrp.validation import evaluate


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def check(run):
    inputs = run / "normalized.parquet"
    checksum = digest_file(inputs)
    original = read_json(run / "report.json")
    if original.get("inputs", {}).get("normalized_sha256") != checksum:
        raise ValueError("Missing or inconsistent normalized input checksum")
    config = read_json(run / "config.json")
    cluster = read_json(run / "catalogue_snapshot.json")
    refs = select_references(cluster["literature"])
    model = MembershipConfig(**{**config["model"], "models": ["xd", "catboost", "random_forest"]})
    data = pd.read_parquet(inputs)
    results = determine(data, config["region"], model, references=refs)
    members = results["model"]["ensemble"]
    if members["trees"]["fold"] is None:
        raise ValueError("No suitable non-overlapping training fold for the tree models")
    scores = pd.DataFrame({COLUMNS[k]: results[COLUMNS[k]] for k in model.models})
    np.testing.assert_allclose(scores.mean(axis=1), results["p_member"], rtol=1e-13, equal_nan=True)
    np.testing.assert_array_equal(scores.count(axis=1), results["models_scored"])
    if ((scores < 0) | (scores > 1)).any().any():
        raise ValueError("Membership score outside [0, 1]")

    comparisons = []
    for cohort, origin in (("hugs-v1", "HST_relative_PM"),
                           ("vb2021-v2", "external_catalogue_shared_Gaia_systematics")):
        folder = run / "references" / cohort
        labels = folder / "matched_reference.parquet"
        if not labels.is_file():
            continue
        manifest = read_json(folder / "manifest.json")
        reference = pd.read_parquet(labels)
        fingerprint = digest_file(labels)
        for column in [*scores.columns, "p_member"]:
            predictions = pd.DataFrame({"source_id": data.source_id, "p_member": results[column]})
            metrics, _ = evaluate(predictions, reference, threshold=model.high, independence=origin)
            comparisons.append({"cohort": cohort, "label_sha256": fingerprint, "doi": manifest["doi"],
                                "estimate": column, **metrics})
    if not comparisons:
        raise ValueError("No frozen HUGS or VB2021 crossmatch available")
    return serializable({"version": __version__, "cluster": cluster["primary_name"],
                         "input_sha256": checksum, "coverage": members, "comparisons": comparisons})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="GCRP research folder with saved references")
    args = parser.parse_args()
    print(json.dumps(check(args.run), ensure_ascii=False, indent=2, allow_nan=False))
