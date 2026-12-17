from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

import requests

from .config import Settings
from .storage import atomic_json, utc_now


# Test the UWS entry points without creating work or downloading result data.
SERVICES = {
    "TAP": "https://gaia.aip.de/tap/async?LAST=1",
    "Data Delivery": "https://gaia.aip.de/uws/data-delivery?LAST=1",
}


def classify_access(status: int, detail: str = "") -> str:
    message = detail.lower()
    quota = any(term in message for term in (
        "quota exceeded", "quota has been exceeded", "exceeded your quota",
        "too many requests", "maximum number of jobs", "rate limit exceeded",
    ))
    if status == 401:
        return "unauthorized"
    if status == 429 or (status in (400, 403, 503) and quota):
        return "quota"
    if status == 403:
        return "forbidden"
    if 200 <= status < 300:
        return "available"
    return "http_error"


def _probe(label: str, url: str, token: str) -> dict:
    result = {"service": label, "url": url, "http_status": None}
    try:
        with requests.Session() as session:
            session.trust_env = False
            if token:
                session.headers["Authorization"] = f"Token {token}"
            with session.get(url, stream=True, timeout=(8, 10), allow_redirects=False) as response:
                result["http_status"] = response.status_code
                detail = ""
                if response.status_code in (400, 403, 503):
                    chunk = next(response.iter_content(chunk_size=1024), b"")
                    detail = chunk.decode("utf-8", errors="replace")
                result["state"] = classify_access(response.status_code, detail)
    except (requests.Timeout, requests.ConnectionError) as error:
        result["state"] = "timeout" if isinstance(error, requests.Timeout) else "unreachable"
    except requests.RequestException:
        result["state"] = "transport_error"
    return result


def _check_path(root: Path) -> Path:
    return root / "audit" / "access_check.json"


def check_access(settings: Settings) -> dict:
    with ThreadPoolExecutor(max_workers=len(SERVICES)) as pool:
        checks = [pool.submit(_probe, label, url, settings.token) for label, url in SERVICES.items()]
        result = {"checked_at": utc_now(), "mode": settings.access_mode,
                  "source": settings.credential_source, "checks": [check.result() for check in checks]}
    atomic_json(_check_path(settings.data_dir), result)
    return result


def latest_access_check(root: Path) -> dict | None:
    try:
        return json.loads(_check_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
