from __future__ import annotations

from io import BytesIO
from pathlib import Path
import hashlib
import xml.etree.ElementTree as ET
from urllib.parse import urljoin,urlparse

from .archive import ArchiveError,local_name
from .products import product_metadata
from .storage import atomic_json,digest_file,utc_now


def download_for_job(archive,job_url,ids,column="image_id"):
    """Discover a service path from actual AIP job columns, then VOSI.

    The root /datalink/ service does not serve image IDs. This is why a plain
    numeric ID at that root must not be interpreted as an unavailable image.
    """
    metadata=archive.job_metadata(job_url)
    info=next((c for c in metadata.get("columns",[]) if c["name"]==column),None)
    if not info or not info.get("datalink_path"):
        raise ArchiveError("Archive column has no published DataLink service path")
    base=archive.settings.tap_url.rsplit("/tap",1)[0]
    service=base+"/datalink"+info["datalink_path"]
    capabilities=archive.request("GET",service+"capabilities")
    root=ET.fromstring(capabilities.content)
    endpoints=[e.text for e in root.iter() if local_name(e.tag)=="accessURL" and e.text]
    if len(endpoints)!=1:raise ArchiveError("Ambiguous DataLink service capability")
    endpoint=endpoints[0]
    requested=[str(int(value)) for value in ids]
    key=hashlib.sha256((endpoint+"\n"+"\n".join(requested)).encode()).hexdigest()
    if archive.settings.cache_namespace:key=hashlib.sha256((key+archive.settings.cache_namespace).encode()).hexdigest()
    folder=archive.store.root/"raw"/"datalink"/key
    folder.mkdir(parents=True,exist_ok=True)
    (folder/"capabilities.xml").write_bytes(capabilities.content)
    atomic_json(folder/"job_metadata.json",metadata)
    link_path=folder/"links.vot"
    if not link_path.exists():
        response=archive.request("GET",endpoint,params=[("ID",value) for value in requested])
        link_path.write_bytes(response.content)
    # PyVO parses the standard DataLink VOTable. Data files are streamed by our
    # checked client so archive credentials cannot follow an external URL.
    from astropy.io.votable import parse
    from pyvo.dal.adhoc import DatalinkResults
    links=DatalinkResults(parse(link_path),session=archive.session)
    files=[]
    for link in links.bysemantics("#this"):
        identity=str(link.id)
        if identity not in requested:raise ArchiveError("DataLink returned an unexpected ID")
        suffix=".fits" if "fits" in (link.content_type or "").lower() else ".product"
        path=folder/(hashlib.sha256(identity.encode()).hexdigest()+suffix)
        if not path.exists():archive.download(link.access_url,path)
        length=link.content_length
        if length is not None and path.stat().st_size!=int(length):
            raise ArchiveError("DataLink file size differs from its independent description")
        facts=product_metadata(path)
        dataset=archive.store.register(path,"gaiadr4.crowded_field_image",None,facts["rows"],
            {"image_id":identity,"datalink_service":endpoint,"access_url":link.access_url,
             "metadata":metadata.get("sources",[]),"job_url":job_url})
        files.append({"image_id":identity,"path":str(path),"sha256":digest_file(path),
            "bytes":path.stat().st_size,"dataset_id":dataset,**facts})
    manifest={"created_at":utc_now(),"status":"complete_for_returned_links","requested_ids":requested,
              "service_url":endpoint,"job_url":job_url,"files":files,"links_path":str(link_path),
              "limitations":["No #this link is an archive response, not proof that the sky has no image coverage."]}
    atomic_json(folder/"manifest.json",manifest)
    archive.store.register(link_path,"DataLink response",None,len(links),provider="Gaia@AIP",release="Gaia DR4")
    return manifest
