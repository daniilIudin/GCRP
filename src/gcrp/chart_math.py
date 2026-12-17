"""Strict column filtering and descriptive quantities for the chart editor."""
import numpy as np
from scipy.stats import rankdata

DERIVED={"BP−RP":("phot_bp_mean_mag","phot_rp_mean_mag"),"pm_total":("pmra","pmdec")}
ERRORS={k:(k+"_error",) for k in ("parallax","pmra","pmdec","radial_velocity",
        "phot_g_mean_mag","phot_bp_mean_mag","phot_rp_mean_mag","dec")}
ERRORS.update({"ra":("ra_error","dec"),"BP−RP":("phot_bp_mean_mag_error","phot_rp_mean_mag_error"),
               "pm_total":("pmra_error","pmdec_error","pmra_pmdec_corr")})


def uncertainty(data,key):
    """First-order error propagation, in plotted units. Missing sigmas remain missing."""
    dependencies=ERRORS.get(key,())
    if not dependencies or not all(k in data for k in dependencies):return None
    values=[data[k].to_numpy(float) for k in dependencies]
    err=values[0]
    valid=np.isfinite(err)&(err>=0)
    if key=="ra":
        cos=np.cos(np.radians(values[1]))
        valid &= cos>1e-8
        err=err/(3600000*np.where(valid,cos,np.nan))
    elif key=="dec":err=err/3600000
    elif key=="BP−RP":
        valid &= values[1]>=0
        err=np.hypot(*values)
    elif key=="pm_total":
        u,v,corr=values
        a,b=data.pmra.to_numpy(float),data.pmdec.to_numpy(float)
        valid &= (v>=0)&(np.abs(corr)<=1)&(np.hypot(a,b)>0)
        with np.errstate(divide="ignore",invalid="ignore"):
            err=np.sqrt(np.maximum(0,(a*u)**2+(b*v)**2+2*a*b*corr*u*v))/np.hypot(a,b)
    return np.where(valid & np.isfinite(err),err,np.nan)


def prepare_chart(frame,spec,cols,scores):
    mask=np.ones(len(frame),dtype=bool)
    if spec["cutoff"]:mask &= frame.p_member.between(spec["cutoff"]/100,1).to_numpy()
    values=frame.copy(deep=False)
    if "BP−RP" in cols:values["BP−RP"]=values.phot_bp_mean_mag-values.phot_rp_mean_mag
    if "pm_total" in cols:values["pm_total"]=np.hypot(values.pmra,values.pmdec)
    for col in scores:
        if col in values:values[col]=values[col]*100
    for rule in spec.get("filters",[]):
        col=values[rule["key"]].to_numpy(float)
        mask &= np.isfinite(col)
        if rule["lo"] is not None:mask &= col>=rule["lo"]
        if rule["hi"] is not None:mask &= col<=rule["hi"]
    eligible=int(mask.sum())
    for field in cols:
        mask &= np.isfinite(values[field].to_numpy(float))
    measured=int(mask.sum())
    for axis in ("x","y"):
        field=spec.get(axis)
        if spec.get("log_"+axis) and field:
            mask &= values[field].to_numpy(float)>0
    out=values.loc[mask,["source_id",*cols]].copy()
    if spec.get("errors"):
        for axis in ("x","y"):
            name=spec.get(axis)
            error=uncertainty(values,name)
            if error is not None:out["_err_"+axis]=error[mask]
    return out,{"eligible":eligible,"missing":eligible-measured,"nonpositive":measured-len(out),"total":len(frame)}


def trend(data,spec):
    """Unweighted OLS of displayed coordinates. Pearson and Spearman use every pair."""
    if len(data)<3:return None
    x,y=[data[spec[k]].to_numpy(float) for k in ("x","y")]
    if spec.get("log_x"):x=np.log10(x)
    if spec.get("log_y"):y=np.log10(y)
    if np.ptp(x)==0 or np.ptp(y)==0:return None
    dx=x-x.mean()
    slope=float(np.sum(dx*(y-y.mean()))/np.sum(dx*dx))
    intercept=float(y.mean()-x.mean()*slope)
    line_x=np.array([x.min(),x.max()])
    line_y=slope*line_x+intercept
    with np.errstate(over="ignore"):
        if spec.get("log_x"):line_x=10**line_x
        if spec.get("log_y"):line_y=10**line_y
    return dict(n=len(data),slope=slope,intercept=intercept,
                pearson=float(np.corrcoef(x,y)[0,1]),spearman=float(np.corrcoef(rankdata(x),rankdata(y))[0,1]),
                line_x=line_x.tolist(),line_y=line_y.tolist())


def bin_edges(values,bins,log=False):
    low,high=min(float(a.min()) for a in values),max(float(a.max()) for a in values)
    if log:
        if low==high:low,high=low/1.1,high*1.1
        return np.geomspace(low,high,bins+1)
    return np.histogram_bin_edges([low,high],bins=bins)
