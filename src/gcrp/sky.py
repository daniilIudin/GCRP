"""TAN-projected red DSS2 FITS with Gaia data at the stored positions."""
import hashlib
import json
import os
from pathlib import Path
import uuid

from astropy.io import fits
from astropy.wcs import WCS
from astropy.coordinates import SkyCoord
from astropy import units as u
import numpy as np
import plotly.graph_objects as go
import requests

from .storage import atomic_json,digest_file,utc_now

HOST="https://alasky.cds.unistra.fr/hips-image-services/hips2fits"
SIZE=768
COLORS={"p_member":"Членство, %","phot_g_mean_mag":"Звёздная величина G","teff":"Температура, K",
        "pm_total":"Движение, mas/год","radial_velocity":"Лучевая скорость, км/с"}


def parameters(ra,dec,width):
    if not (0<=ra<360 and -90<=dec<=90 and .01<=width<=10):
        raise ValueError("Выберите меньший участок неба.")
    return dict(hips="CDS/P/DSS2/red",width=SIZE,height=SIZE,fov=round(width,8),
                projection="TAN",coordsys="icrs",ra=round(ra,8),dec=round(dec,8),format="fits")


def location(root,params):
    key=hashlib.sha256(json.dumps(params,sort_keys=True).encode()).hexdigest()
    return Path(root)/"sky"/(key+".fits")


def read_fits(path,params):
    if not 2880<=path.stat().st_size<=6_000_000 or path.stat().st_size%2880:
        raise ValueError("Файл FITS неполный.")
    with fits.open(path,memmap=False,lazy_load_hdus=True) as hdus:
        h=hdus[0].header
        if h.get("NAXIS")!=2 or (h.get("NAXIS1"),h.get("NAXIS2"))!=(SIZE,SIZE):
            raise ValueError("Неверный размер снимка.")
        if hdus[0].fileinfo()["datLoc"]+hdus[0].fileinfo()["datSpan"]>path.stat().st_size:
            raise ValueError("Файл FITS обрезан.")
        wcs=WCS(h).celestial
        pixels=hdus[0].data.astype(float)
    scale=np.rad2deg(np.tan(np.deg2rad(params["fov"]/2)))*2/SIZE
    centre=np.asarray(wcs.world_to_pixel_values(params["ra"],params["dec"]))
    if (not np.isfinite(centre).all() or list(wcs.wcs.ctype)!=["RA---TAN","DEC--TAN"] or not np.allclose(
            wcs.pixel_scale_matrix,[[-scale,0],[0,scale]],rtol=.002,atol=1e-10)
            or np.max(np.abs(centre-(SIZE-1)/2))>1):
        raise ValueError("Проекция или центр FITS расходятся с запросом. Слой Gaia отключён.")
    if not np.isfinite(pixels).any():raise ValueError("В этом поле нет снимка.")
    return pixels,wcs


def fetch(root,params):
    path=location(root,params)
    path.parent.mkdir(exist_ok=True,parents=True)
    temp=path.with_suffix("."+uuid.uuid4().hex+".part")
    try:
        with requests.get(HOST,params=params,allow_redirects=False,timeout=(10,45),stream=True) as resp:
            resp.raise_for_status()
            with temp.open("wb") as dest:
                for chunk in resp.iter_content(65536):
                    if dest.tell()+len(chunk)>6_000_000:raise ValueError("Ответ превышает размер вырезки.")
                    dest.write(chunk)
        read_fits(temp,params)
        sha=digest_file(temp)
        os.replace(temp,path)
        atomic_json(path.with_suffix(".json"),dict(url=HOST,params=params,sha256=sha,retrieved_at=utc_now()))
    finally:
        temp.unlink(missing_ok=True)
    return path


def read_cache(root,params):
    path=location(root,params)
    saved=json.loads(path.with_suffix(".json").read_text())
    if saved["params"]!=params or saved["sha256"]!=digest_file(path):
        raise ValueError("Сохранённый FITS не прошёл проверку.")
    return read_fits(path,params)


def project(frame,wcs):
    valid=frame[np.isfinite(frame.ra)&np.isfinite(frame.dec)].copy()
    x,y=wcs.world_to_pixel_values(valid.ra.to_numpy(),valid.dec.to_numpy())
    valid["x"],valid["y"]=x,y
    valid["pm_total"]=np.hypot(valid.pmra,valid.pmdec)
    return valid[(x>=-.5)&(x<SIZE-.5)&(y>=-.5)&(y<SIZE-.5)]


def motions(points,wcs):
    valid=points[(points.pm_total>0)&np.isfinite(points.pm_total)].sort_values("phot_g_mean_mag").head(65)
    if not len(valid):return [],[],None,0
    # Short spherical offsets scaled for readability. Same angular scale for all vectors.
    scale=abs(wcs.pixel_scale_matrix[0,0])
    reference=float(np.percentile(valid.pm_total,90))
    arrow_x=[];arrow_y=[]
    coords=SkyCoord(valid.ra.to_numpy(),valid.dec.to_numpy(),unit="deg")
    step=coords.directional_offset_by(np.arctan2(valid.pmra.to_numpy(),valid.pmdec.to_numpy())*u.rad,
                                    (valid.pm_total.to_numpy()/reference*28*scale)*u.deg)
    tx,ty=wcs.world_to_pixel_values(step.ra.deg,step.dec.deg)
    drawn=0
    for x,y,x2,y2 in zip(valid.x,valid.y,tx,ty):
        length=np.hypot(x2-x,y2-y)
        if not 2<length<110:continue
        ang=np.arctan2(y2-y,x2-x)
        head=min(6,length*.4)
        arrow_x.extend([x,x2,x2-head*np.cos(ang+.5),x2,x2-head*np.cos(ang-.5),None])
        arrow_y.extend([y,y2,y2-head*np.sin(ang+.5),y2,y2-head*np.sin(ang-.5),None])
        drawn+=1
    return arrow_x,arrow_y,reference,drawn


def sky_figure(pixels,wcs,points,field,selected,arrows):
    lo,hi=np.nanpercentile(pixels,[4,99.95])
    image=np.arcsinh(4*np.clip((pixels-lo)/max(hi-lo,1e-12),0,1))/np.arcsinh(4)
    image=np.rint(255*np.nan_to_num(image)).astype("uint8")
    fig=go.Figure(go.Heatmap(z=image,colorscale=[[0,"#050a15"],[.28,"#3a465b"],[.65,"#a6acb8"],[1,"#fffdf5"]],
                             zmin=0,zmax=255,showscale=False,hoverinfo="skip"))
    info=""
    if len(points):
        values=points[field].to_numpy(float)
        palette="Turbo"
        low,high=np.percentile(values,[2,98])
        if field=="p_member":
            values=values*100
            low,high,palette=0,100,"Tealrose"
        elif field=="teff":palette="RdYlBu"
        elif field=="phot_g_mean_mag":palette="Viridis_r"
        fig.add_scattergl(x=points.x,y=points.y,mode="markers",
            customdata=points[["source_id","ra","dec"]].to_numpy(dtype=object),
            marker=dict(size=7,symbol="circle-open",line=dict(width=1.6),color=values,
                        colorscale=palette,cmin=low,cmax=high if high>low else low+.01,
                        colorbar=dict(orientation="h",title=dict(text=COLORS[field],side="top"),y=-.1,thickness=10)),
            hovertemplate="Gaia %{customdata[0]}<br>RA %{customdata[1]:.6f}° · Dec %{customdata[2]:.6f}°<br>"
                          +COLORS[field]+" · %{marker.color:.4g}<extra></extra>")
        if arrows:
            x,y,ref,n=motions(points,wcs)
            if n:
                fig.add_scatter(x=x,y=y,mode="lines",line=dict(width=1.6,color="#ffd35d"),hoverinfo="skip")
                info=f"Стрелки · {n} звёзд. Длина в 28 пикселей исходного снимка соответствует {ref:.2f} mas/год. Показано видимое движение по небу."
            else:info="Нет подходящих измерений движения для стрелок."
        match=points[points.source_id==selected]
        if len(match):
            fig.add_scattergl(x=match.x,y=match.y,mode="markers",marker=dict(symbol="circle-open",size=18,
                line=dict(width=3),color="#ffcf54"),customdata=match[["source_id"]].to_numpy(),hoverinfo="skip")
    fig.update_layout(height=680,template="plotly_dark",margin=dict(l=4,r=4,t=8,b=4),showlegend=False,
                      dragmode="pan",clickmode="event+select",plot_bgcolor="#050a15",paper_bgcolor="rgba(0,0,0,0)")
    fig.update_xaxes(visible=False,range=[-.5,SIZE-.5],constrain="domain")
    fig.update_yaxes(visible=False,range=[-.5,SIZE-.5],scaleanchor="x",scaleratio=1,constrain="domain")
    return fig,info
