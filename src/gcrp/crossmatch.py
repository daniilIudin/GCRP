from __future__ import annotations

import numpy as np
import pandas as pd
from astropy.coordinates import SkyCoord,search_around_sky
import astropy.units as u
from scipy.optimize import least_squares


def association_probabilities(likelihood_ratio,gaia_indices,prior=.9):
    """Mutually exclusive counterpart hypotheses for each Gaia source."""
    lr=np.asarray(likelihood_ratio,float);indices=np.asarray(gaia_indices,int)
    totals=np.bincount(indices,weights=lr,minlength=int(indices.max())+1) if len(indices) else np.array([])
    return prior*lr/(1-prior+prior*totals[indices])


def match_hugs(reference,gaia,bulk_pm,*,radius_arcsec=.2,minimum_probability=.99):
    """Position/photometry matching without using the tested Gaia PM values.

    Frame and photometric matching calibration use spatial calibration blocks.
    HST membership labels do not enter counterpart selection. A shifted-sky
    control measures the incidence of chance high-reliability associations.
    """
    hst=SkyCoord(reference.ra.to_numpy()*u.deg,reference.dec.to_numpy()*u.deg)
    epoch=np.asarray(gaia.ref_epoch,float)
    base=SkyCoord(gaia.ra.to_numpy()*u.deg,gaia.dec.to_numpy()*u.deg)
    current=base.spherical_offsets_by((2015.-epoch)*bulk_pm[0]*u.mas,(2015.-epoch)*bulk_pm[1]*u.mas)
    g=np.asarray(gaia.phot_g_mean_mag,float);color=np.asarray(gaia.phot_bp_mean_mag-gaia.phot_rp_mean_mag,float)
    hi,gi,sep,_=search_around_sky(hst,current,radius_arcsec*u.arcsec)
    initial=pd.DataFrame({"hst_index":hi,"gaia_index":gi,"separation_arcsec":sep.arcsec})
    f=np.asarray(reference.F606W,float)
    anchors=(np.isfinite(g[gi])&np.isfinite(f[hi])&np.isfinite(color[gi])&(g[gi]<18)&(f[hi]<18)&
             (np.abs(g[gi]-f[hi])<1.2)&(reference.split.iloc[hi].to_numpy()=="calibration"))
    a=initial[anchors]
    a=a[~a.hst_index.duplicated(keep=False)&~a.gaia_index.duplicated(keep=False)]
    ai=a.hst_index.to_numpy();aj=a.gaia_index.to_numpy()
    coefficients=np.array([0.,0.,0.]);offset=np.zeros(2);floor=.03
    median_color=float(np.nanmedian(color)) if np.isfinite(color).any() else 1.
    if len(a)>=50:
        delta_ra,delta_dec=current[aj].spherical_offsets_to(hst[ai])
        residual=np.c_[delta_ra.arcsec,delta_dec.arcsec]
        offset=np.median(residual,axis=0)
        floor=max(.001,float(np.max(1.4826*np.median(abs(residual-offset),axis=0))))
        x=np.c_[np.ones(len(a)),color[aj],color[aj]**2]
        coefficients=least_squares(lambda b:x@b-(g[aj]-f[ai]),[0,0,0],loss="soft_l1",f_scale=.05).x
    corrected=current.spherical_offsets_by(offset[0]*u.arcsec,offset[1]*u.arcsec)
    color_filled=np.where(np.isfinite(color),color,median_color)
    expected_f606=g-(coefficients[0]+coefficients[1]*color_filled+coefficients[2]*color_filled**2)
    tolerance=np.where(np.isfinite(color),.7,1.2)
    # Local density plus a magnitude-compatible fraction. Its limitations are
    # retained; shifted positions provide an empirical chance-match diagnostic.
    _,distance,_=corrected.match_to_catalog_sky(hst,nthneighbor=min(20,len(hst)))
    rho=max(1,min(20,len(hst))-1)/(np.pi*np.maximum(distance.arcsec,.01)**2)
    sorted_magnitude=np.sort(f[np.isfinite(f)])
    lower=np.searchsorted(sorted_magnitude,expected_f606-tolerance)
    upper=np.searchsorted(sorted_magnitude,expected_f606+tolerance)
    fraction=np.maximum((upper-lower)/max(1,len(sorted_magnitude)),1/max(1,len(sorted_magnitude)))
    fraction=np.where(np.isfinite(expected_f606),fraction,1.)
    er=np.asarray(gaia.ra_error,float)/1000;ed=np.asarray(gaia.dec_error,float)/1000
    corr=np.nan_to_num(np.asarray(gaia.ra_dec_corr,float))
    var_ra=np.nan_to_num(er,nan=floor)**2+floor**2
    var_dec=np.nan_to_num(ed,nan=floor)**2+floor**2
    covariance=np.nan_to_num(er*ed*corr)
    determinant=np.maximum(var_ra*var_dec-covariance**2,1e-20)
    def pairs(coordinates):
        hidx,gidx,separation,_=search_around_sky(hst,coordinates,radius_arcsec*u.arcsec)
        dra,ddec=coordinates[gidx].spherical_offsets_to(hst[hidx])
        xx,yy=dra.arcsec,ddec.arcsec
        exponent=(var_dec[gidx]*xx*xx+var_ra[gidx]*yy*yy-2*covariance[gidx]*xx*yy)/determinant[gidx]
        density=np.exp(-.5*exponent)/(2*np.pi*np.sqrt(determinant[gidx]))
        residual=g[gidx]-f[hidx]-(coefficients[0]+coefficients[1]*color_filled[gidx]+coefficients[2]*color_filled[gidx]**2)
        informative=np.isfinite(residual)
        phot_ok=~informative|(np.abs(residual)<=tolerance[gidx])
        local=rho[gidx]*np.where(informative,fraction[gidx],1.)
        lr=np.where(phot_ok,density/np.maximum(local,1e-20),0.)
        p=association_probabilities(lr,gidx)
        candidates=pd.DataFrame({"hst_index":hidx,"gaia_index":gidx,"separation_arcsec":separation.arcsec,
            "photometric_residual":residual,"photometry_compatible":phot_ok,"counterpart_probability":p})
        selected=candidates[candidates.counterpart_probability>=minimum_probability]
        selected=selected[~selected.hst_index.duplicated(keep=False)&~selected.gaia_index.duplicated(keep=False)]
        return selected,candidates
    selected,candidates=pairs(corrected)
    shifted=corrected.spherical_offsets_by(np.full(len(corrected),5.)*u.arcsec,np.zeros(len(corrected))*u.arcsec)
    shift_selected,_=pairs(shifted)
    metadata={"matcher":"position_photometry_likelihood_v2","minimum_counterpart_probability":minimum_probability,
        "counterpart_prior":.9,"calibration_anchors":len(a),"frame_offset_arcsec":offset.tolist(),
        "astrometric_floor_arcsec":floor,"G_minus_F606W_color_polynomial":coefficients.tolist(),
        "bulk_PM_masyr":list(bulk_pm),"individual_Gaia_PM_used_for_matching":False,
        "shift_control_arcsec":5.,"shift_control_matches":len(shift_selected),
        "shift_to_real_match_ratio":len(shift_selected)/len(selected) if len(selected) else None,
        "limitations":["Counterpart probabilities assume the estimated local density, a Gaussian frame floor and prior 0.9.",
          "Colour relation is an empirical matching aid, not a photometric calibration or isochrone.",
          "Shifted-position counts diagnose chance alignments; edge/gradient effects prevent treating the ratio as an exact FDR.",
          "Reliable matches select against blends and poor positions; performance cannot be generalized to unmatched sources."]}
    return selected,candidates,metadata
