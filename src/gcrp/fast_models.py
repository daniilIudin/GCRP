"""Portable inference for membership estimates trained on other sky fields."""
import json
from pathlib import Path
import numpy as np
from scipy.special import expit
from .geometry import offsets
from .storage import digest_file

BUNDLE = Path(__file__).with_name("membership_trees.npz")
NAMES = {"xd":"GCRP · XD", "catboost":"CatBoost", "random_forest":"Случайный лес"}
COLUMNS = {"xd":"p_astrometry","catboost":"p_catboost","random_forest":"p_random_forest"}
REQUIRED = ("pmra","pmdec","distance","half_light_radius")
FEATURES = ("r_rh","pm_z","pm_absolute","plx_z","pm_error","plx_error","pm_sigma","contrast")


def references_available(refs):
    values=[(refs or {}).get(k,{}).get("value") for k in REQUIRED]
    return all(isinstance(v,(float,int)) and np.isfinite(v) for v in values) and all(
        refs[k]["value"]>0 for k in REQUIRED[2:])


def design(data, refs, usable):
    """Identical transformations for the catalogue and the data under study."""
    def column(key):
        return np.asarray(data[key],float)
    distance = refs["distance"]["value"]
    sigma = np.clip(refs.get("central_velocity_dispersion",{}).get("value",6.)/(4.74047*distance),.035,1.5)
    r = 60*column("radius_deg")/refs["half_light_radius"]["value"]
    u,v = column("pmra")-refs["pmra"]["value"],column("pmdec")-refs["pmdec"]["value"]
    eu,ev,ep = (column(k+"_error") for k in REQUIRED[:2]+("parallax",))
    corr = np.nan_to_num(np.asarray(data.get("pmra_pmdec_corr",0.),float))
    a,b,c = eu**2+sigma**2+.05**2,ev**2+sigma**2+.05**2,eu*ev*corr
    with np.errstate(invalid="ignore",divide="ignore",over="ignore"):
        z = np.sqrt((b*u*u-2*c*u*v+a*v*v)/(a*b-c*c))
        plx = abs(column("parallax")-1/distance)/np.hypot(ep,.06)
        err = np.hypot(eu,ev)
        mask = usable & np.isfinite(r+z+plx+err) & (r>=0) & (ep>0) & (eu>0) & (ev>0) & (abs(corr)<=1)
    # Surface density ratio for kinematically similar sources in two annuli.
    edge = min(10.,float(np.max(r[mask],initial=0)))
    near = mask & (z<3) & (plx<3) & (err<1)
    core = min(2.,edge/3)
    inner = np.count_nonzero(near & (r<core))
    outer = np.count_nonzero(near & (r>=edge/2) & (r<=edge))
    contrast = (inner+1)/(outer+1)*.75*edge**2/max(core**2,1e-10)
    ix = np.flatnonzero(mask)
    x = np.column_stack([r[ix],z[ix],np.hypot(u[ix],v[ix]),plx[ix],err[ix],ep[ix],
                         np.full(len(ix),sigma),np.full(len(ix),contrast)]).astype(np.float32)
    return ix,x


def score(x, weights, name):
    """Only numerical splits. Input floats rounded as in the native estimators."""
    out = np.zeros(len(x))
    if name=="catboost":
        for features,borders,values in zip(weights["cb_f"],weights["cb_t"],weights["cb_v"],strict=True):
            index = np.zeros(len(x),dtype=np.int32)
            for i,feature in enumerate(features):
                if feature>=0:
                    index += (x[:,feature]>borders[i]).astype(np.int32) << i
            out += values[index]
        scale,bias = weights["cb_transform"]
        return expit(scale*out+bias)
    if name!="random_forest":
        raise ValueError(name)
    f,t,left,right,val = (weights["rf_"+k] for k in ("f","t","l","r","v"))
    rows = np.arange(len(x))
    for root,depth in weights["rf_roots"]:
        node = np.full(len(x),root,dtype=np.int32)
        for _ in range(depth):
            node = np.where(x[rows,f[node]]>t[node],right[node],left[node])
        out += val[node]
    return out/len(weights["rf_roots"])


def fold_for(region,manifest):
    # Never use labels from a field overlapping the query, even under another name.
    for i,fold in enumerate(manifest["folds"]):
        ra,dec,radius = np.array([f["cone"] for f in fold["fields"]]).T
        separation = offsets(ra,dec,region["ra"],region["dec"])[2]
        if np.all(separation>radius+region["radius_deg"]+.01):
            return i
    return None


def predict(data,region,refs,usable,names,config):
    from time import perf_counter
    predictions,details = {},{}
    with np.load(BUNDLE,allow_pickle=False) as bundle:
        manifest = json.loads(str(bundle["manifest"]))
        if manifest["features"]!=list(FEATURES):
            raise ValueError("Набор признаков не совпадает с версией моделей.")
        fold = fold_for(region,manifest) if references_available(refs) else None
        info = {"sha256":digest_file(BUNDLE),"training":manifest["training"],"fold":fold}
        if fold is None or not references_available(refs):
            problem = "missing_references" if not references_available(refs) else "training_overlap"
            return {},{name:{"errors":[problem]} for name in names},info
        ix,x = design(data,refs,usable)
        for name in names:
            start = perf_counter()
            prefix = f"{fold}_" + ("cb_" if name=="catboost" else "rf_")
            weights = {key[2:]:bundle[key] for key in bundle.files if key.startswith(prefix)}
            p = np.full(len(data),np.nan)
            for j in range(0,len(ix),32768):
                p[ix[j:j+32768]] = score(x[j:j+32768],weights,name)
            errors = []
            if not np.isfinite(p[ix]).all() or ((p[ix]<0)|(p[ix]>1)).any():
                raise ValueError("Некорректная оценка модели "+name)
            if np.nansum(p)<config.minimum_member_weight or not np.any(p>=config.probable):
                errors.append("weak_support")
            else:
                centre = np.asarray(data["radius_deg"])[p>=config.probable]
                if np.median(centre)>=region["radius_deg"]*min(config.tree_max_median_radius_fraction,config.max_scale_ratio):
                    errors.append("diffuse_profile")
            if not errors:
                predictions[name] = p
            details[name] = {"seconds":perf_counter()-start,"errors":errors,"complete":len(ix)}
    return predictions,details,info


def describe(ensemble):
    if not ensemble:
        return ""
    names = ensemble["selected"]
    entries = [f'{NAMES.get(k,k)} ({ensemble["models"].get(k,{}).get("scored",0):,} оценок)' for k in names]
    text = "В исследовании выбраны " + ", ".join(entries) + "."
    if len(names)>1:
        text += " Итог для каждой звезды равен среднему доступных оценок с одинаковым весом."
    if set(names)-{"xd"}:
        text += " Деревья обучены на оценках других областей Gaia EDR3 из каталога Васильева и Баумгардта (2021, DOI 10.5281/zenodo.4891252)."
    return text
