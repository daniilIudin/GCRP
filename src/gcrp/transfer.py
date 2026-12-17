"""Verified checkpoints for idempotent archive downloads."""
import hashlib
import json
import re
import shutil
from urllib.parse import urljoin

import requests

from .archive import ArchiveError, ArchiveHTTPError, IncompleteResult
from .storage import atomic_json, replace_file

RESERVE = 64 * 1024**2
CHECKPOINT = 16 * 1024**2
PAGE_FLOOR = 5000


class TransferInterrupted(IncompleteResult):
    """Only a transport failure. Distinct from a failed scientific row count."""


class BrokenStream(TransferInterrupted):
    """A response body started, then broke without a validated byte checkpoint."""

    def __init__(self, received):
        self.received = received
        self.repeated = False
        super().__init__("Download interrupted before a complete file was received")


class SplitPage(TransferInterrupted):
    """Two interrupted downloads of a completed, uncached TAP data page."""

    def __init__(self, task_id):
        self.task_id = task_id
        super().__init__("Completed TAP result needs smaller pages")


def _prefix(part, meta, key):
    digest = hashlib.sha256()
    try:
        saved = json.loads(meta.read_text(encoding="utf-8"))
        if (isinstance(saved, dict) and saved.get("key") == key
                and isinstance(saved.get("etag"), str)
                and re.fullmatch(r'"[^"\r\n]*"', saved["etag"])
                and type(saved.get("size")) is int and type(saved.get("total")) is int
                and 0 < saved["size"] < saved["total"] and part.stat().st_size >= saved["size"]):
            with part.open("rb") as stream:
                remaining = saved["size"]
                while remaining:
                    block = stream.read(min(remaining, 1024**2))
                    if not block:
                        break
                    digest.update(block)
                    remaining -= len(block)
            if remaining == 0 and digest.hexdigest() == saved.get("sha256"):
                return saved, digest
    except (FileNotFoundError, ValueError):
        pass
    meta.unlink(missing_ok=True)
    return {}, hashlib.sha256()


def _space(length):
    if length < 0:
        raise TransferInterrupted("Invalid download size")
    return RESERVE + length


def download_once(client, url, path):
    """Resume only the identical representation, otherwise safely start at zero."""
    part = path.with_name(path.name + ".part")
    meta = part.with_name(part.name + ".json")
    key = hashlib.sha256(url.encode()).hexdigest()
    saved, digest = _prefix(part, meta, key)
    offset = saved.get("size", 0)
    headers = {"Accept-Encoding": "identity"}
    if offset:
        headers.update({"Range": f"bytes={offset}-", "If-Range": saved["etag"]})
    for _ in range(6):
        try:
            response = client.request("GET", url, stream=True, headers=headers)
        except ArchiveHTTPError as exc:
            if offset and exc.status_code in (400, 412, 416):
                meta.unlink(missing_ok=True)
                raise TransferInterrupted("Range declined, restart from zero") from exc
            raise
        with response:
            h = response.headers
            if response.status_code in (301, 302, 303, 307, 308) and h.get("Location"):
                url = urljoin(url, h["Location"])
                continue
            plain = h.get("Content-Encoding", "identity").lower() == "identity"
            length = h.get("Content-Length") if plain else None
            if length is not None and not str(length).isdigit():
                raise TransferInterrupted("Invalid Content-Length")
            total = int(length) if length is not None else None
            etag = h.get("ETag", "")
            if response.status_code == 206:
                span = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", h.get("Content-Range", ""))
                if not (offset and plain and etag == saved["etag"] and span
                        and tuple(map(int, span.groups())) == (offset, saved["total"]-1, saved["total"])
                        and total in (None, saved["total"]-offset)):
                    meta.unlink(missing_ok=True)
                    raise TransferInterrupted("Unverified partial response")
                total = saved["total"]
            elif response.status_code == 200 and "Content-Range" not in h:
                offset = 0
                digest = hashlib.sha256()
                meta.unlink(missing_ok=True)
            else:
                raise TransferInterrupted("Unexpected response to download")
            if total is not None and shutil.disk_usage(path.parent).free < _space(total-offset):
                raise ArchiveError("Insufficient local disk space")
            resumable = total is not None and re.fullmatch(r'"[^"\r\n]*"', etag)
            written = checkpoint = offset
            with part.open("r+b" if offset else "wb") as stream:
                if offset:
                    stream.seek(offset)
                    stream.truncate()

                def save():
                    stream.flush()
                    atomic_json(meta, dict(key=key, etag=etag, total=total, size=written,
                                           sha256=digest.hexdigest()))

                try:
                    for block in response.iter_content(128*1024):
                        if not block:
                            continue
                        if written == offset or written // 1048576 != (written+len(block)) // 1048576:
                            client.check_active()
                            if shutil.disk_usage(path.parent).free < _space(max(1048576, len(block))):
                                raise ArchiveError("Insufficient local disk space")
                        if total is not None and written+len(block)>total:
                            raise TransferInterrupted("Download exceeds Content-Length")
                        stream.write(block)
                        written += len(block)
                        if resumable:
                            digest.update(block)
                            if written-checkpoint >= CHECKPOINT and written < total:
                                save()
                                checkpoint = written
                except (requests.exceptions.ChunkedEncodingError, requests.ConnectionError,
                        requests.Timeout, requests.exceptions.ContentDecodingError) as exc:
                    if written > 0 and not resumable:
                        raise BrokenStream(written) from exc
                    raise
                finally:
                    if resumable and checkpoint < written < total:
                        save()
            if not written or (total is not None and written != total):
                raise TransferInterrupted("Incomplete download")
            client.check_active()
            replace_file(part, path)
            meta.unlink(missing_ok=True)
            return path
    raise ArchiveError("Too many archive redirects")
