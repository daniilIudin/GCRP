"""Train once offline. Needs CatBoost and the verified VB2021 catalogue."""
import argparse
import io
import json
import sqlite3
import tempfile
from pathlib import Path
import zipfile

import catboost
import numpy as np
import pandas as pd
import sklearn
from sklearn.ensemble import RandomForestRegressor

from gcrp.cluster_identity import select_references
from gcrp.fast_models import BUNDLE, FEATURES, design, references_available, score
from gcrp.geometry import offsets
from gcrp.reference import VB_COLUMNS, VB_SHA256, catalogue_match
from gcrp.storage import digest_file

HOLDOUT = ("Arp_2","NGC_5466","NGC_104_47Tuc","NGC_5139_oCen","NGC_6205_M_13","NGC_5272_M_3")
SEED = 42


def training_fields(db,archive):
    seen = set()
    query = """SELECT DISTINCT c.id,c.primary_name,c.ra_deg,c.dec_deg FROM clusters c
      JOIN literature_parameters p ON p.cluster_id=c.id WHERE p.parameter='half_light_radius'
      AND c.status!='merged' ORDER BY c.id"""
    for row in db.execute(query):
        cluster = dict(row)
        cid,_,ra,dec = row
        cluster["aliases"] = [r[0] for r in db.execute("SELECT name FROM cluster_aliases WHERE cluster_id=?",(cid,))]
        try:
            name = catalogue_match(archive.namelist(),cluster)
        except ValueError:
            continue
        if Path(name).stem in HOLDOUT or name in seen:
            continue
        refs = select_references([dict(r) for r in db.execute("SELECT * FROM literature_parameters WHERE cluster_id=?",(cid,))])
        if not references_available(refs) or ra is None or dec is None:
            continue
        seen.add(name)
        data = pd.read_csv(io.BytesIO(archive.read(name)),sep=r"\s+",comment="#",header=None,
                           names=VB_COLUMNS,dtype={"source_id":str})
        data["parallax"] = data.parallax_corrected
        data["radius_deg"] = offsets(data.ra,data.dec,ra,dec)[2]
        ix,x = design(data,refs,np.ones(len(data),bool))
        y = data.reference_probability.to_numpy()[ix]
        valid = np.flatnonzero(np.isfinite(y)&(y>=0)&(y<=1))
        if len(valid)<100:
            continue
        sampled = np.random.default_rng(SEED).choice(valid,min(len(valid),2200),replace=False)
        meta = {"name":name,"cone":[ra,dec,float(data.radius_deg.max())],"refs":refs,"rows":len(sampled)}
        yield meta,x[sampled],y[sampled]


def train(x,y):
    cb = catboost.CatBoostClassifier(loss_function="CrossEntropy",iterations=72,depth=6,
        learning_rate=.12,random_seed=SEED,thread_count=2,verbose=False,allow_writing_files=False)
    cb.fit(x,y)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/"trees.json"
        cb.save_model(str(path),format="json")
        raw = json.loads(path.read_text())
    trees = raw["oblivious_trees"]
    f = np.full((len(trees),6),-1,np.int8)
    t = np.zeros(f.shape,dtype=np.float32)
    v = np.zeros((len(trees),64))
    for i,tree in enumerate(trees):
        for j,split in enumerate(tree["splits"] or []):
            f[i,j],t[i,j] = split["float_feature_index"],split["border"]
        v[i,:len(tree["leaf_values"])] = tree["leaf_values"]
    scale,bias = raw["scale_and_bias"]
    weights = dict(cb_f=f,cb_t=t,cb_v=v,cb_transform=[scale,bias[0]])
    rf = RandomForestRegressor(n_estimators=24,max_depth=10,min_samples_leaf=10,
                               max_features=.8,random_state=SEED,n_jobs=2).fit(x,y)
    roots,arrays,offset = [],[],0
    for estimator in rf.estimators_:
        tree = estimator.tree_
        roots.append((offset,tree.max_depth))
        indices = np.arange(tree.node_count)
        arrays.append([np.maximum(tree.feature,0).astype(np.int8),tree.threshold,
            *[(offset+np.where(c<0,indices,c)).astype(np.int32) for c in (tree.children_left,tree.children_right)],
            tree.value[:,0,0]])
        offset += tree.node_count
    weights.update({"rf_"+k:np.concatenate(a) for k,a in zip("ftlrv",zip(*arrays))})
    weights["rf_roots"] = np.array(roots,np.int32)
    for name,expected in [("catboost",cb.predict_proba(x)[:,1]),("random_forest",rf.predict(x))]:
        np.testing.assert_allclose(score(x,weights,name),expected,atol=1e-10,rtol=0)
    return weights


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database",type=Path,default=Path("data/gcrp.sqlite"))
    parser.add_argument("--catalogue",type=Path,default=Path("data/raw/validation/vb2021-v2/clusters.zip"))
    parser.add_argument("--output",type=Path,default=BUNDLE)
    args = parser.parse_args()
    if digest_file(args.catalogue)!=VB_SHA256:
        raise ValueError("VB2021 v2 archive checksum mismatch")
    db = sqlite3.connect(args.database.absolute().as_uri()+"?mode=ro",uri=True)
    db.row_factory = sqlite3.Row
    with zipfile.ZipFile(args.catalogue) as z:
        fields = list(training_fields(db,z))
    db.close()
    print("Matched fields",len(fields),flush=True)
    manifest = {"features":FEATURES,"training":{"source":"Vasiliev & Baumgardt (2021), v2",
        "doi":"10.5281/zenodo.4891252","license":"CC BY 4.0","sha256":VB_SHA256,"holdout":HOLDOUT,
        "seed":SEED,"catboost":catboost.__version__,"sklearn":sklearn.__version__},"folds":[]}
    weights = {}
    for i in range(3):
        included = [(m,x,y) for m,x,y in fields if int(m["cone"][0]//10)%3!=i]
        assert len(included)>=45
        meta,x,y = zip(*included)
        print(i,len(meta),sum(map(len,y)),flush=True)
        weights.update({f"{i}_{k}":a for k,a in train(np.vstack(x),np.concatenate(y)).items()})
        manifest["folds"].append({"fields":meta})
    np.savez_compressed(args.output,manifest=json.dumps(manifest),**weights)
    print(args.output,digest_file(args.output))


if __name__=="__main__":
    main()
