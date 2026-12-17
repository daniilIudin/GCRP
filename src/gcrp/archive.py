from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import time
import uuid
from contextlib import ExitStack
import re
from urllib.parse import urljoin, urlparse
import xml.etree.ElementTree as ET

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from . import __version__
from .config import PRIMARY_ACCOUNT, Settings, legacy_account_token
from .storage import Store, digest_file, atomic_json, utc_now, replace_file
from .tap_attempts import MANUAL_RETRY_REASON, claim_tap_submission, tap_resubmission


class ArchiveError(RuntimeError):
    pass


class Cancelled(RuntimeError):
    """Local stop requested. Archive requests already sent retain their identities."""


class ArchiveHTTPError(ArchiveError):
    def __init__(self,status,path):
        self.status_code=status
        super().__init__(f"Gaia@AIP HTTP {status} at {path}")


class ArchiveJobError(ArchiveError):
    def __init__(self, phase, reason=None):
        self.phase=phase
        self.reason=reason
        super().__init__(f"Remote job entered {phase}" + (f" ({reason})" if reason else ""))


class IncompleteResult(ArchiveError):
    pass


def temporary_archive_error(error):
    return (getattr(error,"status_code",None) in (408, 429, 500, 502, 503, 504)
            or isinstance(error,(requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError,
                                 requests.exceptions.ContentDecodingError, ET.ParseError)))


class ArrowResult:
    """Native nullable Arrow columns; avoid coercing 64-bit IDs via float."""
    def __init__(self,table):
        self.table=table
        self.meta={}

    def __len__(self):return self.table.num_rows

    def __getitem__(self,name):return self.table[name].to_pylist()


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class Archive:
    """AIP UWS client, with PyVO compatibility and persisted job URLs.

    Only safe GET/HEAD requests are automatically retried. An uncertain POST
    submission is recorded and never silently resubmitted as a duplicate job.
    """

    def __init__(self, settings: Settings, store: Store, *, before_request=None):
        self.settings = settings
        self.store = store
        self.before_request = before_request
        token = settings.token
        self.phase_reason = None
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["User-Agent"] = f"GCRP/{__version__} (local scientific research)"
        if token:
            token = token.removeprefix("Token ").strip()
            self.session.headers["Authorization"] = f"Token {token}"
        retry = Retry(total=3, connect=2, read=2, backoff_factor=1,
                      status_forcelist=(429, 502, 503, 504),
                      allowed_methods=frozenset(("GET", "HEAD")),
                      respect_retry_after_header=True, raise_on_status=False)
        self.session.mount("https://", HTTPAdapter(max_retries=retry))

    def independent_session(self, settings=None):
        return Archive(settings or self.settings, self.store, before_request=self.before_request)

    def check_active(self):
        if self.before_request is not None:
            self.before_request()

    def pause(self, seconds):
        self.check_active()
        while seconds>1 and self.before_request:
            time.sleep(1)
            seconds-=1
            self.check_active()
        time.sleep(seconds)
        self.check_active()

    def record_failure(self, identity, stage, error):
        entry={"stage":stage,"type":type(error).__name__,"at":utc_now()}
        for field in ("status_code","phase","reason"):
            if (value:=getattr(error,field,None)) is not None:
                entry[field]=value
        with self.store.connection() as db:
            db.execute("UPDATE tasks SET detail_json=json_set(detail_json,'$.last_archive_error',json(?)) WHERE id=?",
                       (json.dumps(entry),identity))

    def request(self, method: str, url: str, **kwargs) -> requests.Response:
        self.check_active()
        # Never send an archive token to a returned URL on another host.
        if (urlparse(url).scheme != "https" or
                urlparse(url).hostname != urlparse(self.settings.tap_url).hostname):
            raise ArchiveError("Unexpected external archive host")
        kwargs.setdefault("timeout", (self.settings.connect_timeout, self.settings.read_timeout))
        kwargs.setdefault("allow_redirects", False)
        r = self.session.request(method, url, **kwargs)
        if r.status_code >= 400:
            r.close()
            raise ArchiveHTTPError(r.status_code,urlparse(url).path)
        return r

    def download(self, url: str, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        from .transfer import BrokenStream, download_once, TransferInterrupted
        partial_failures = 0
        for attempt in range(4):
            try:
                return download_once(self,url,path)
            except (ArchiveError,requests.RequestException) as exc:
                partial_failures = partial_failures + 1 if isinstance(exc, BrokenStream) else 0
                if partial_failures >= 2 and (exc.received >= 512 * 1024 or attempt == 3):
                    exc.repeated = True
                    raise
                if attempt==3 or not (temporary_archive_error(exc) or isinstance(exc,TransferInterrupted)):
                    raise
                self.pause(min(2**attempt,self.settings.poll_interval))

    def pyvo_service(self):
        import pyvo
        return pyvo.dal.TAPService(self.settings.tap_url, session=self.session)

    def job_metadata(self,job_url):
        """Provider extension for column units, source DOIs and DataLink paths.

        Private account/schema and actual SQL are deliberately not retained.
        UWS and independent count checks remain the transport baseline.
        """
        if not job_url.startswith(self.settings.tap_url+"/async/"):raise ValueError("Not an AIP TAP job")
        identity=job_url.rstrip("/").rsplit("/",1)[-1]
        url=self.settings.tap_url.rsplit("/tap",1)[0]+"/query/api/jobs/"+identity+"/"
        value=self.request("GET",url).json()
        keys=("id","run_id","phase","creation_time","start_time","end_time","time_queue","time_query",
              "query_language","query","queue","result_status","nrows","size","sources","columns")
        return {key:value[key] for key in keys if key in value}

    def recover_tap_job(self, identity):
        """Recover an acknowledged-by-server submission by its unique RUNID."""
        for attempt in range(3):
            if attempt:
                self.pause(min(2**attempt,self.settings.poll_interval))
            try:
                root=ET.fromstring(self.request("GET",self.settings.tap_url+"/async?LAST=200").content)
            except (ArchiveError,requests.RequestException,ET.ParseError) as exc:
                if attempt==2 or not temporary_archive_error(exc):
                    self.record_failure(identity,"recovery",exc)
                    raise
                continue
            found=[]
            for ref in root.iter():
                if local_name(ref.tag)!="jobref":continue
                runid=next((e.text for e in ref if local_name(e.tag)=="runId"),None)
                if runid=="GCRP-"+identity:
                    href=ref.get("{http://www.w3.org/1999/xlink}href")
                    if href:found.append(urljoin(self.settings.tap_url+"/async/",href))
            if len(found)==1:
                self.store.update_task(identity,"recovered",remote_url=found[0])
                return found[0]
            if len(found)>1:
                break
        # A process may have exited after reserving the POST and before
        # receiving the job URL. Only change the unresolved claim we checked.
        with self.store.connection() as db:
            db.execute("""UPDATE tasks SET state='submission_uncertain',updated_at=?
                WHERE id=? AND kind='tap' AND state='submitting' AND remote_url IS NULL""",(utc_now(),identity))
        raise ArchiveError("Cannot uniquely recover uncertain submission from server RUNID list")

    def phase(self, job_url: str) -> str:
        # The UWS job document contains the phase as well as the result links.
        # This also works for AIP's non-TAP Data Delivery UWS implementation.
        r = self.request("GET", job_url)
        root = ET.fromstring(r.content)
        self.phase_reason = None
        phase = next((e.text for e in root.iter() if local_name(e.tag) == "phase"), None)
        if phase is None:
            raise ArchiveError("UWS job document has no phase")
        if phase.strip()=="ERROR":
            summary=next((e for e in root.iter() if local_name(e.tag)=="errorSummary"),None)
            message=" ".join(summary.itertext()).lower() if summary is not None else ""
            if "tap_upload" in message and "does not exist" in message:
                self.phase_reason="upload_missing"
            elif "statement timeout" in message or "execution duration" in message:
                self.phase_reason="server_timeout"
        return phase.strip()

    def wait(self, job_url: str, identity: str) -> None:
        deadline = time.monotonic() + self.settings.job_timeout
        failures, starts = 0, 0
        next_start = 0.0
        previous_state = None
        while True:
            try:
                state = self.phase(job_url)
            except (ArchiveError,requests.RequestException,ET.ParseError) as exc:
                failures += 1
                if failures>=3 or time.monotonic()>=deadline or not temporary_archive_error(exc):
                    raise
                self.pause(min(30, self.settings.poll_interval * 2**(failures-1)))
                continue
            failures = 0
            if state!=previous_state:
                self.store.update_task(identity, state.lower())
                previous_state=state
            if state == "COMPLETED":
                return
            if state in ("ERROR", "ABORTED", "UNKNOWN", "HELD", "SUSPENDED"):
                raise ArchiveJobError(state,self.phase_reason)
            if time.monotonic() >= deadline:
                raise ArchiveError("Job deadline reached; URL saved for resumption")
            if state=="PENDING" and time.monotonic()>=next_start:
                if starts>=3:
                    raise ArchiveError("Gaia did not start the saved job after three attempts")
                starts+=1
                next_start=time.monotonic()+max(10,2*self.settings.poll_interval)*2**(starts-1)
                try:
                    self.request("POST",job_url+"/phase",data={"PHASE":"RUN"})
                except (ArchiveError,requests.RequestException) as exc:
                    self.record_failure(identity,"start",exc)
                    if not temporary_archive_error(exc) and getattr(exc,"status_code",None) not in (400,409):
                        raise
            self.pause(self.settings.poll_interval)

    def result_links(self, job_url: str) -> dict[str, str]:
        # Use result links in the UWS job document, as PyVO does. AIP also
        # advertises format-specific products there; do not guess download URLs.
        for attempt in range(3):
            try:
                root = ET.fromstring(self.request("GET", job_url).content)
                break
            except (ArchiveError,requests.RequestException,ET.ParseError) as exc:
                if attempt==2 or not temporary_archive_error(exc):
                    raise
                self.pause(min(2**attempt,self.settings.poll_interval))
        options = [e for e in root.iter() if local_name(e.tag) == "result"]
        if not options:
            raise ArchiveError("Completed job has no published result")
        links = {}
        for result in options:
            href = result.get("{http://www.w3.org/1999/xlink}href") or result.get("href")
            if href:
                links[result.get("id", "result").lower()] = urljoin(job_url + "/", href)
        if not links:
            raise ArchiveError("Result has no access URL")
        return links

    def result_url(self, job_url: str, preferred_format: str = "votable") -> str:
        links = self.result_links(job_url)
        if preferred_format in links:
            return links[preferred_format]
        if preferred_format != "votable":
            raise ArchiveError(f"Archive did not advertise a {preferred_format} result")
        return links.get("result", next(iter(links.values())))

    @staticmethod
    def validate_votable(path: Path) -> None:
        found_ok = False
        for _, element in ET.iterparse(path, events=("end",)):
            if local_name(element.tag) == "INFO" and element.get("name") == "QUERY_STATUS":
                status = element.get("value", "").upper()
                if status == "OVERFLOW":
                    raise IncompleteResult("TAP returned QUERY_STATUS=OVERFLOW")
                if status == "ERROR":
                    raise ArchiveError("TAP returned QUERY_STATUS=ERROR")
                found_ok |= status == "OK"
            element.clear()
        if not found_ok:
            raise IncompleteResult("Missing TAP QUERY_STATUS=OK")

    def query(self, adql: str, *, maxrec: int | None = None,
              queue: str = "2h", cache: bool = True,
              format: str = "votable", expected_rows: int | None = None,
              uploads: dict[str,Path] | None = None,language="ADQL"):
        self.check_active()
        if format not in ("votable", "parquet"):
            raise ValueError("Unsupported TAP result format")
        if format == "parquet" and expected_rows is None:
            raise ValueError("Parquet requires an independent expected row count")
        nonce = "" if cache else "\nrefresh:" + str(uuid.uuid4())
        suffix = "" if format == "votable" else "\nparquet:" + str(expected_rows)
        if language not in ("ADQL","PostgreSQL"):raise ValueError("Unsupported provider query language")
        if language!="ADQL":suffix+="\nlanguage:"+language
        if self.settings.cache_namespace:suffix+="\nsnapshot:"+self.settings.cache_namespace
        if uploads:
            for name,file in uploads.items():
                if not re.fullmatch(r"[a-z][a-z0-9_]*",name) or Path(file).stat().st_size>10000000:
                    raise ValueError("Invalid or oversized TAP upload")
            suffix+="\nuploads:"+";".join(name+":"+digest_file(Path(file)) for name,file in sorted(uploads.items()))
        key = hashlib.sha256((self.settings.tap_url + "\n" + adql + "\n" + str(maxrec) + suffix + nonce).encode()).hexdigest()
        task = self.store.task("tap", key, {"adql": adql, "maxrec": maxrec,
                                            "endpoint": self.settings.tap_url,
                                            "account_ref": PRIMARY_ACCOUNT,
                                            "format": format, "expected_rows": expected_rows,
                                            "language":language, "queue":queue,
                                            "uploads":{n:{"path":str(p),"sha256":digest_file(Path(p))} for n,p in (uploads or {}).items()}})
        # Follow explicit replacements first. Terminal retries are only valid
        # after the server has confirmed that execution failed.
        attempt = 0
        terminal_root = key
        while True:
            replacement = tap_resubmission(self.store, task)
            if replacement is not None:
                task = replacement
                terminal_root = task["fingerprint"]
                attempt = 0
                continue
            saved_error=json.loads(task["detail_json"]).get("last_archive_error",{})
            if task["state"]=="error" and saved_error.get("reason")=="upload_missing":
                raise ArchiveJobError("ERROR","upload_missing")
            if task["state"] != "error" or attempt >= self.settings.terminal_query_retries:
                break
            self.check_active()
            attempt += 1
            detail = json.loads(task["detail_json"])
            detail.update(retry_of=task["id"], attempt=attempt, reason="confirmed_terminal_server_ERROR",
                          account_ref=PRIMARY_ACCOUNT)
            fingerprint = hashlib.sha256(f"{terminal_root}:attempt:{attempt}".encode()).hexdigest()
            task = self.store.task("tap", fingerprint, detail)
        detail = json.loads(task["detail_json"])
        cache_key = task["fingerprint"] if "first_manual_retry_of" in detail else key
        return self._execute_tap_task(task, cache_key, adql, maxrec=maxrec, queue=queue, cache=cache,
                                      format=format, expected_rows=expected_rows, uploads=uploads,
                                      language=language)

    def _execute_tap_task(self, task, cache_key, adql, *, maxrec, queue, cache, format,
                          expected_rows, uploads, language):
        import pyarrow.parquet as pq
        from pyarrow import ArrowInvalid
        from astropy.io.votable import parse_single_table

        path = self.store.root / "raw" / "tap" / (cache_key + (".vot" if format == "votable" else ".parquet"))
        detail = json.loads(task["detail_json"])

        def provenance(remote_url):
            result = {"job_url": remote_url, "task_id": task["id"]}
            if detail.get("retry_of"):
                result.update(retry_of=detail["retry_of"], retry_reason=detail.get("reason"))
            if detail.get("first_manual_retry_of"):
                result["first_manual_retry_of"] = detail["first_manual_retry_of"]
            return result

        def read_result(source):
            if format == "votable":
                self.validate_votable(source)
                result = parse_single_table(source).to_table(use_names_over_ids=True)
            else:
                result = ArrowResult(pq.read_table(source))
            if expected_rows is not None and len(result) != expected_rows:
                raise IncompleteResult(f"Expected {expected_rows} rows, received {len(result)}")
            return result
        with self.store.connection() as db:
            known=db.execute("SELECT sha256 FROM datasets WHERE path=?", (str(path.resolve()),)).fetchone()
        if cache and path.exists():
            try:
                if known and digest_file(path)!=known[0]:
                    raise IncompleteResult("Registered immutable input was modified")
                result=read_result(path)
            except (ArchiveError,ArrowInvalid,ET.ParseError,ValueError) as exc:
                self.record_failure(task["id"],"cached_result",exc)
                if not task["remote_url"]:
                    raise
            else:
                self.store.register(path, "TAP result", adql, len(result), provenance(task["remote_url"]))
                result.meta["gcrp_remote_job_url"] = task["remote_url"]
                result.meta["gcrp_raw_path"] = str(path)
                self.store.update_task(task["id"],"complete",result_path=str(path))
                return result
        owner = detail.get("account_ref", PRIMARY_ACCOUNT)
        legacy_remote_job = owner != PRIMARY_ACCOUNT and (
            task["remote_url"] or task["state"] in ("submitting", "submission_uncertain")
        )
        client = self
        if legacy_remote_job:
            try:
                token = None if self.settings.keyring_unavailable else legacy_account_token(owner)
            except Exception as exc:
                raise ArchiveError("Не удалось открыть ключ ранее отправленного задания Gaia") from exc
            if not token:
                raise ArchiveError("В системном хранилище нет ключа ранее отправленного задания Gaia")
            client = self.independent_session(replace(self.settings, token=token))
        try:
            if legacy_remote_job:
                job_url = task["remote_url"] or client.recover_tap_job(task["id"])
            else:
                job_url = self._start_tap_job(task, adql, maxrec, queue, format, uploads, language)
            try:
                client.wait(job_url,task["id"])
            except (ArchiveError,requests.RequestException,ET.ParseError) as exc:
                self.record_failure(task["id"],"wait",exc)
                raise
            staging=path.with_suffix(path.suffix+".incoming")
            try:
                client.download(client.result_url(job_url,format),staging)
                try:
                    table=read_result(staging)
                except (ArrowInvalid,ET.ParseError):
                    # A chunked response can end cleanly before the file footer.
                    client.download(client.result_url(job_url,format),staging)
                    table=read_result(staging)
                if known and digest_file(staging)!=known[0]:
                    raise ValueError("Restored result differs from registered input")
                replace_file(staging, path)
            except (ArchiveError,requests.RequestException,ArrowInvalid,ET.ParseError,ValueError) as exc:
                self.record_failure(task["id"],"download",exc)
                from .transfer import BrokenStream, SplitPage, PAGE_FLOOR
                if (isinstance(exc, BrokenStream) and exc.repeated
                        and not known and format == "parquet" and expected_rows > PAGE_FLOOR):
                    # Only discard a prefix that has no validated resume point.
                    orphan = staging.with_name(staging.name + ".part")
                    if not orphan.with_name(orphan.name + ".json").exists():
                        try:
                            orphan.unlink(missing_ok=True)
                        except OSError:
                            pass
                    raise SplitPage(task["display_id"]) from exc
                raise
            finally:
                staging.unlink(missing_ok=True)
        finally:
            if client is not self:
                client.session.close()
        self.store.register(path, "TAP result", adql, len(table),
                            {**provenance(job_url), "sha256": digest_file(path)})
        self.store.update_task(task["id"], "complete", result_path=str(path))
        table.meta["gcrp_remote_job_url"] = job_url
        table.meta["gcrp_raw_path"] = str(path)
        return table

    def _start_tap_job(self, task, adql, maxrec, queue, format, uploads, language):
        self.check_active()
        job_url = task["remote_url"]
        if not job_url and task["state"] in ("submitting", "submission_uncertain"):
            job_url=self.recover_tap_job(task["id"])
        claimed = False
        if not job_url:
            claimed, current = claim_tap_submission(self.store, task["id"])
            if not claimed:
                job_url = current["remote_url"] or self.recover_tap_job(current["id"])
        if claimed:
            payload = {"REQUEST": "doQuery", "LANG": language, "QUERY": adql,
                       "FORMAT": format, "queue": queue, "RUNID": "GCRP-" + task["id"]}
            if maxrec is not None:
                payload["MAXREC"] = str(maxrec)
            r=None
            try:
                with ExitStack() as opened:
                    files=None
                    if uploads:
                        payload["UPLOAD"]=";".join(name+",param:"+name for name in uploads)
                        files={name:(Path(file).name,opened.enter_context(Path(file).open("rb")),"application/x-votable+xml")
                               for name,file in uploads.items()}
                    r = self.request("POST", self.settings.tap_url + "/async", data=payload,**({"files":files} if files else {}))
            except Cancelled:
                self.store.release_unsent_claim(task["id"])
                raise
            except ArchiveError as exc:
                self.record_failure(task["id"],"submit",exc)
                status=getattr(exc,"status_code",0)
                ambiguous=status>=500 or status==408
                self.store.update_task(task["id"], "submission_uncertain" if ambiguous else "failed")
                if not ambiguous:raise
                try:job_url=self.recover_tap_job(task["id"])
                except (ArchiveError,requests.RequestException):raise exc
            except requests.RequestException as exc:
                self.record_failure(task["id"],"submit",exc)
                self.store.update_task(task["id"], "submission_uncertain")
                try:job_url=self.recover_tap_job(task["id"])
                except (ArchiveError,requests.RequestException):raise exc
            if r is not None:
                location = r.headers.get("Location")
                if not location:
                    self.store.update_task(task["id"], "submission_uncertain")
                    job_url = self.recover_tap_job(task["id"])
                else:
                    job_url = urljoin(self.settings.tap_url + "/async/", location)
                    self.store.update_task(task["id"], "submitted", remote_url=job_url)
        return job_url


def process_planned_tap_resubmission(settings, store):
    """Process one journal action through the existing single local worker."""
    with store.connection() as db:
        row = db.execute(
            "SELECT * FROM tasks WHERE kind='tap' AND "
            "json_extract(detail_json,'$.reason')=? AND "
            "json_extract(detail_json,'$.manual_worker_error') IS NULL AND "
            "state IN ('planned','submitting','recovered','submitted','pending','queued','executing','completed') "
            "ORDER BY created_at LIMIT 1", (MANUAL_RETRY_REASON,),
        ).fetchone()
    if row is None:
        return False
    task = dict(row)
    detail = json.loads(task["detail_json"])
    client=Archive(settings,store)
    try:
        if detail.get("endpoint", settings.tap_url) != settings.tap_url:
            raise ArchiveError("Saved query belongs to a different TAP service")
        uploads = {}
        for name, source in detail.get("uploads", {}).items():
            path = Path(source["path"])
            if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or path.stat().st_size > 10000000:
                raise ValueError("Invalid or oversized saved TAP upload")
            if digest_file(path) != source["sha256"]:
                raise ValueError("Saved TAP upload was modified")
            uploads[name] = path
        client._execute_tap_task(
            task, task["fingerprint"], detail["adql"], maxrec=detail.get("maxrec"),
            queue=detail.get("queue", "2h"), cache=True, format=detail.get("format", "votable"),
            expected_rows=detail.get("expected_rows"), uploads=uploads,
            language=detail.get("language", "ADQL"),
        )
    except Exception as exc:
        with store.connection() as db:
            current = db.execute("SELECT state,detail_json FROM tasks WHERE id=?", (task["id"],)).fetchone()
        detail = json.loads(current["detail_json"])
        detail["manual_worker_error"] = {"type": type(exc).__name__, "at": utc_now()}
        state = current["state"]
        if state == "submitting":
            state = "submission_uncertain"
        store.update_task(task["id"], state, detail_json=json.dumps(detail, ensure_ascii=False))
    finally:
        client.session.close()
    return True

