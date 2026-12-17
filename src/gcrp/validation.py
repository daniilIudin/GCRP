from __future__ import annotations

import json
import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import precision_score,recall_score,brier_score_loss,roc_auc_score

from .analysis import serializable
from .storage import atomic_json,utc_now,digest_file


VALIDATION_VERSION="labelled-cohorts-v3"


def evaluate(predictions,reference,*,threshold=.9,positive=.95,negative=.05,
             independence="external_catalogue_shared_Gaia_systematics"):
    """Reference probabilities are evidence, not known physical ground truth.

    reference requires source_id, reference_probability, split (calibration or
    test). Ambiguous labels and missing rows are never negative examples.
    """
    if not {"source_id","reference_probability","split"} <= set(reference):
        raise ValueError("Reference needs source_id, reference_probability and split")
    if reference.source_id.duplicated().any() or predictions.source_id.duplicated().any():
        raise ValueError("Resolve ambiguous crossmatches before evaluation")
    reference=reference.copy();predictions=predictions.copy()
    reference["source_id"]=reference.source_id.astype(str)
    predictions["source_id"]=predictions.source_id.astype(str)
    matched=predictions.merge(reference,on="source_id",validate="one_to_one")
    test=matched[matched.split=="test"]
    confident=(test.reference_probability>=positive)|(test.reference_probability<=negative)
    labelled=test[confident]
    scored=labelled[np.isfinite(labelled.p_member)]
    labels=np.array(scored.reference_probability>=positive)
    classified=np.array(scored.p_member>=threshold)
    has_classes=bool(labels.any() and (~labels).any())
    all_positive=int((labelled.reference_probability>=positive).sum())
    true_positive=int(np.sum(labels&classified))
    report={"created_at":utc_now(),"validation_version":VALIDATION_VERSION,"independence":independence,"threshold":threshold,
            "prediction_rows":len(predictions),"reference_rows":len(reference),"matched_rows":len(matched),
            "test_rows":len(test),"confident_test_rows":len(scored),
            "true_positive":true_positive,"selected":int(classified.sum()),"known_positive":int(labels.sum()),"known_negative":int((~labels).sum()),
            "labelled_test_rows_including_unscored":len(labelled),
            "unscored_labelled_test_rows":len(labelled)-len(scored),
            "known_positive_including_unscored":all_positive,
            "scoring_coverage_known_positives":float(labels.sum()/all_positive) if all_positive else None,
            "unmatched_predictions":len(predictions)-len(matched),
            "recall_among_detected_labelled_sources":float(recall_score(labels,classified,zero_division=0)) if labels.any() else None,
            "recall_among_scored_labelled_positives":float(true_positive/labels.sum()) if labels.any() else None,
            "selection_recall_including_unscored_positives":float(true_positive/all_positive) if all_positive else None,
            "precision_among_labelled_sources":float(precision_score(labels,classified,zero_division=0)) if has_classes and classified.any() else None,
            "contamination_among_labelled_sources":float(1-precision_score(labels,classified,zero_division=0)) if has_classes and classified.any() else None,
            "brier_against_reference_labels":float(brier_score_loss(labels,scored.p_member)) if has_classes else None,
            "ROC_AUC":float(roc_auc_score(labels,scored.p_member)) if has_classes else None,
            "mean_absolute_probability_disagreement":float(np.mean(abs(test.p_member-test.reference_probability))) if len(test) else None,
            "limitations":["Metrics apply to matched, detected, confidently labelled test stars only.",
                "The legacy recall_among_detected_labelled_sources field excludes unscored sources; use the explicit scored and all-detected recalls.",
                "Unscored sources remain insufficient_data; selection recall counts them as unselected, not as field stars.",
                "Reference selection and uncertain labels limit precision/recall interpretation.",
                "This is not a measurement of Gaia detection completeness."]}
    if independence.startswith("HST"):
        report["limitations"].append("HST relative-PM labels are instrumentally independent; absolute positions can share a Gaia frame.")
    else:report["limitations"].append("Shared Gaia measurements do not provide independent instrumental validation.")
    if int((~labels).sum())<30:report["limitations"].append("Fewer than 30 confidently labelled field stars: contamination/precision are poorly constrained and sample-specific.")
    for metric,success,total in (("recall",int(np.sum(labels&classified)),int(labels.sum())),
                                 ("precision",int(np.sum(labels&classified)),int(classified.sum()))):
        if total and (metric!="precision" or has_classes):
            ratio=success/total;denominator=1+1/total
            centre=(ratio+.5/total)/denominator;half=np.sqrt(ratio*(1-ratio)/total+.25/total**2)/denominator
            report[metric+"_wilson_68"]= [max(0,centre-half),min(1,centre+half)]
    bins=[]
    for lo,hi in zip(np.linspace(0,1,11)[:-1],np.linspace(0,1,11)[1:]):
        selected=scored[(scored.p_member>=lo)&((scored.p_member<=hi) if hi==1 else (scored.p_member<hi))]
        bins.append({"lower":lo,"upper":hi,"count":len(selected),
                     "mean_probability":float(selected.p_member.mean()) if len(selected) else None,
                     "reference_positive_fraction":float((selected.reference_probability>=positive).mean()) if len(selected) else None})
    report["reliability_bins"]=bins
    return serializable(report),matched


def split_spatial(reference,ra_col="ra",dec_col="dec",block_deg=.02):
    """Stable sky blocks keep neighbours out of calibration/test leakage."""
    frame=reference.copy()
    x=np.floor(frame[ra_col].to_numpy()*np.cos(np.deg2rad(frame[dec_col].to_numpy()))/block_deg).astype(np.int64)
    y=np.floor(frame[dec_col].to_numpy()/block_deg).astype(np.int64)
    frame["split"]=np.where((x*73856093 ^ y*19349663)%5==0,"calibration","test")
    return frame


def validate_run(research,run_id,reference_path,independence,diagnostics_path=None):
    run=research.get(run_id);folder=Path(run["folder"])
    predictions=pd.read_parquet(folder/"membership.parquet")
    if diagnostics_path:
        diagnostic=pd.read_parquet(diagnostics_path)
        predictions=predictions.drop(columns=[c for c in ("p_gmm","hdbscan_label") if c in predictions])
        predictions=predictions.merge(diagnostic,on="source_id",how="left",validate="one_to_one")
    reference=pd.read_parquet(reference_path) if str(reference_path).endswith(".parquet") else pd.read_csv(reference_path,dtype={"source_id":str})
    report,matched=evaluate(predictions,reference,independence=independence)
    provenance={"reference_sha256":digest_file(Path(reference_path)),
        "prediction_sha256":digest_file(folder/"membership.parquet"),
        "diagnostic_sha256":digest_file(Path(diagnostics_path)) if diagnostics_path else None,
        "validation_source_sha256":digest_file(Path(__file__)),"validation_version":VALIDATION_VERSION,
        "independence":independence}
    key=hashlib.sha256(json.dumps(provenance,sort_keys=True).encode()).hexdigest()[:20]
    report.update(run_id=run_id,reference_path=str(reference_path),**provenance)
    destination=folder/"validation"/key;destination.mkdir(parents=True,exist_ok=True)
    if (destination/"metrics.json").exists():return json.loads((destination/"metrics.json").read_text())
    matched.to_parquet(destination/"matched.parquet",index=False)
    # Compare probabilistic methods on exactly the same scored reference rows.
    if "p_gmm" in predictions:
        common=np.isfinite(predictions.p_member)&np.isfinite(predictions.p_gmm)
        primary,_=evaluate(predictions[common],reference,independence=independence)
        baseline=predictions[common].copy();baseline["p_member"]=baseline.p_gmm
        baseline_report,_=evaluate(baseline,reference,independence=independence)
        report["common_cohort_method_comparison"]={"prediction_rows":int(common.sum()),
            "error_aware_mixture":primary,"ordinary_GMM":baseline_report,
            "limitations":["Both methods are compared only on their common finite-prediction cohort.",
                "The GMM component is identified by its astrometric proximity to the primary cluster component."]}
    if "hdbscan_label" in matched:
        report["HDBSCAN_label_diagnostic"]={"status":"no_group_identifiable_on_calibration_blocks",
            "prediction_label_counts":{str(k):int(v) for k,v in predictions.hdbscan_label.value_counts().items()},
            "limitations":["Noise and group labels are not membership probabilities; no group is forced when the algorithm finds none."]}
        calibration=matched[(matched.split=="calibration")&matched.reference_probability.notna()&(matched.hdbscan_label>=0)]
        choices=[]
        for label,group in calibration.groupby("hdbscan_label"):
            confident=group[(group.reference_probability>=.95)|(group.reference_probability<=.05)]
            if len(confident)>=20:
                tp=int((confident.reference_probability>=.95).sum())
                positives=int((calibration.reference_probability>=.95).sum())
                choices.append((2*tp/max(len(confident)+positives,1),int(label)))
        if choices:
            label=max(choices)[1]
            baseline=predictions.copy()
            baseline["p_member"]=np.where(baseline.hdbscan_label>=-1,(baseline.hdbscan_label==label).astype(float),np.nan)
            diagnostic,_=evaluate(baseline,reference,independence=independence)
            for field in ("brier_against_reference_labels","ROC_AUC","reliability_bins","mean_absolute_probability_disagreement"):
                diagnostic.pop(field,None)
            report["HDBSCAN_label_diagnostic"]={"status":"calibration_group_identified","selected_label":label,"test_classification_metrics":diagnostic,
                "mapping":"One group chosen by calibration-block F1 only; test-block labels excluded from group mapping.",
                "limitations":["Binary group membership is not a posterior probability.","This comparison uses calibration labels only for group identification; the primary fit does not use individual reference labels."]}
    normalized=pd.read_parquet(folder/"normalized.parquet",columns=["source_id","radius_deg","phot_g_mean_mag"])
    stratified=predictions.merge(normalized,on="source_id",validate="one_to_one")
    strata=[]
    radius=run["config"]["region"]["radius_deg"]
    for feature,edges in (("radius_deg",[0,.05*radius,.2*radius,.5*radius,radius]),
                           ("phot_g_mean_mag",[-np.inf,16,18,20,np.inf])):
        for i,(lo,hi) in enumerate(zip(edges[:-1],edges[1:])):
            select=(stratified[feature]>=lo)&((stratified[feature]<=hi) if i==len(edges)-2 else (stratified[feature]<hi))
            check,_=evaluate(stratified[select],reference,independence=independence)
            fields=("matched_rows","known_positive","known_negative","known_positive_including_unscored",
                    "scoring_coverage_known_positives","recall_among_scored_labelled_positives",
                    "selection_recall_including_unscored_positives","precision_among_labelled_sources")
            strata.append({"feature":feature,"lower":lo if np.isfinite(lo) else None,"upper":hi if np.isfinite(hi) else None,
                           **{k:check[k] for k in fields}})
    report["stratified_metrics"]=strata
    atomic_json(destination/"metrics.json",report)
    # A metrics file is evidence, not automatic permission to mark all scientific
    # and product-integration requirements validated.
    return report
