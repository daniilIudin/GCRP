import pandas as pd
from gcrp.validation import evaluate


def test_unlabelled_not_negative_and_calibration_not_test():
    predictions=pd.DataFrame({'source_id':['1','2','3','4','5'],'p_member':[.99,.01,.99,.99,.99]})
    reference=pd.DataFrame({'source_id':['1','2','3','4'],'reference_probability':[1,0,0,.5],
                            'split':['test','test','calibration','test']})
    report,matched=evaluate(predictions,reference)
    assert report['confident_test_rows']==2
    assert report['precision_among_labelled_sources']==1
    assert report['recall_among_detected_labelled_sources']==1
    assert report['unmatched_predictions']==1


def test_positive_only_sample_does_not_estimate_precision():
    predictions=pd.DataFrame({'source_id':['1'],'p_member':[.8]})
    reference=pd.DataFrame({'source_id':['1'],'reference_probability':[1.],'split':['test']})
    report,_=evaluate(predictions,reference)
    assert report['precision_among_labelled_sources'] is None
    assert report['recall_among_detected_labelled_sources']==0
    assert 'precision_wilson_68' not in report


def test_missing_probability_reduces_selection_recall_without_becoming_field():
    predictions=pd.DataFrame({'source_id':['1','2','3'],'p_member':[.99,float('nan'),.01]})
    reference=pd.DataFrame({'source_id':['1','2','3'],'reference_probability':[1.,1.,0.],'split':['test']*3})
    report,_=evaluate(predictions,reference)
    assert report['recall_among_scored_labelled_positives']==1
    assert report['selection_recall_including_unscored_positives']==.5
    assert report['scoring_coverage_known_positives']==.5
    assert report['unscored_labelled_test_rows']==1
    assert report['known_negative']==1
