import numpy as np
from gcrp.crossmatch import association_probabilities


def test_counterparts_compete_instead_of_each_getting_probability_one():
    p=association_probabilities([100,100,100],[0,0,1],prior=.9)
    assert np.all(p[:2]<.5) and p[2]>.99
    assert p[:2].sum()<1


def test_no_photometrically_compatible_candidate_has_zero_probability():
    p=association_probabilities([0.,100.],[0,1])
    assert p[0]==0 and p[1]>.99
