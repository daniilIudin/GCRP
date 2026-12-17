from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import time
from urllib.parse import urlparse

import requests

from .storage import atomic_json,digest_file,utc_now


def download_public(url,path,*,session=None,attempts=5,expected_sha256=None,expected_size=None):
    """Resume public reference files only with a stable HTTP validator."""
    if urlparse(url).scheme!="https":raise ValueError("HTTPS reference URL required")
    path=Path(path).resolve();path.parent.mkdir(parents=True,exist_ok=True)
    manifest_path=path.with_suffix(path.suffix+".download.json")
    manifest=json.loads(manifest_path.read_text()) if manifest_path.exists() else {"url":url,"created_at":utc_now()}
    if manifest["url"]!=url:raise ValueError("Reference URL differs from retained download")
    if path.exists():
        checksum=expected_sha256 or manifest.get("sha256")
        if checksum and digest_file(path)!=checksum:raise ValueError("Контрольная сумма каталога не совпала.")
        return path
    partial=path.with_suffix(".part")
    client=session or requests.Session()
    if session is None:client.trust_env=False
    for attempt in range(attempts):
        size=partial.stat().st_size if partial.exists() else 0
        validator=manifest.get("etag") or manifest.get("last_modified")
        headers={"Range":f"bytes={size}-","If-Range":validator} if size and validator else {}
        try:
            response=client.get(url,headers=headers,stream=True,timeout=(30,120))
            response.raise_for_status()
            if urlparse(response.url).scheme!="https":raise ValueError("Reference redirected away from HTTPS")
            start=0;expected=None
            if response.status_code==206:
                match=re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)",response.headers.get("Content-Range",""))
                if not match or int(match[1])!=size or not headers:raise ValueError("Invalid resumable Content-Range")
                start=size;expected=int(match[3])
                if manifest.get("expected_bytes") not in (None,expected):raise ValueError("Reference size changed")
            elif response.status_code==200:
                expected=int(response.headers["Content-Length"]) if response.headers.get("Content-Length") else None
            else:raise ValueError("Unexpected public download status")
            if expected_size is not None and expected not in (None,expected_size):
                raise ValueError("Размер опубликованного каталога изменился.")
            if expected is not None and expected-start>shutil.disk_usage(path.parent).free-64*1024**2:
                raise OSError("Insufficient space for reference file")
            manifest.update(etag=response.headers.get("ETag"),last_modified=response.headers.get("Last-Modified"),
                            expected_bytes=expected,status="downloading",attempt=attempt+1)
            atomic_json(manifest_path,manifest)
            with partial.open("ab" if start else "wb") as output:
                for block in response.iter_content(1024*1024):
                    if block:output.write(block)
                    if expected_size is not None and output.tell()>expected_size:
                        raise ValueError("Размер опубликованного каталога изменился.")
            if expected is not None and partial.stat().st_size!=expected:raise requests.ConnectionError("Incomplete reference transfer")
            if expected_sha256 and digest_file(partial)!=expected_sha256:
                partial.unlink()
                raise ValueError("Не удалось подтвердить версию скачанного каталога. Попробуйте ещё раз.")
            partial.replace(path)
            manifest.update(status="complete",completed_at=utc_now(),sha256=digest_file(path),bytes=path.stat().st_size)
            atomic_json(manifest_path,manifest);return path
        except requests.RequestException as error:
            manifest.update(status="interrupted",error_type=type(error).__name__)
            atomic_json(manifest_path,manifest)
            if attempt+1==attempts:raise
            time.sleep(min(2**attempt,8))
    raise RuntimeError("Download did not complete")
