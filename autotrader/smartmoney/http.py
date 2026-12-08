"""Small HTTP helper for SEC and FINRA, with SEC's rate limit and user-agent rule."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import requests

DEFAULT_UA = "auto-trader/1.0 (personal research tool)"
_lock = threading.Lock()
_last = [0.0]
SEC_MIN_INTERVAL = 0.12  # SEC allows at most 10 requests per second


class DataError(RuntimeError):
    pass


def user_agent(cfg: dict | None = None) -> str:
    ua = os.environ.get("SEC_USER_AGENT") or ((cfg or {}).get("smart_money") or {}).get("sec_user_agent")
    return ua or DEFAULT_UA


class Http:
    def __init__(self, ua: str = DEFAULT_UA, timeout: float = 30):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": ua, "Accept-Encoding": "gzip, deflate"})
        self.timeout = timeout

    def _sec_wait(self, url: str) -> None:
        if "sec.gov" not in url:
            return
        with _lock:
            wait = _last[0] + SEC_MIN_INTERVAL - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            _last[0] = time.monotonic()

    def request(self, method: str, url: str, stream: bool = False, **kw) -> requests.Response:
        for attempt in range(4):
            self._sec_wait(url)
            try:
                r = self.s.request(method, url, timeout=self.timeout, stream=stream, **kw)
            except requests.RequestException as e:
                if attempt == 3:
                    raise DataError(f"Could not reach {url.split('/')[2]}: {e}") from e
                time.sleep(1 + attempt * 2)
                continue
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(1 + attempt * 2)
                continue
            if r.status_code == 403 and "sec.gov" in url:
                raise DataError("The SEC refused the request (403). Set SEC_USER_AGENT in .env to your "
                                "name and email, e.g. SEC_USER_AGENT=\"Jane Doe jane@example.com\".")
            if r.status_code >= 400:
                raise DataError(f"{url.split('/')[2]} returned {r.status_code}: {r.text[:200]}")
            return r
        raise DataError(f"Could not reach {url.split('/')[2]}")

    def get_json(self, url: str, **kw):
        try:
            return self.request("GET", url, **kw).json()
        except ValueError as e:
            raise DataError(f"{url.split('/')[2]} sent an unreadable reply") from e

    def get_text(self, url: str, **kw) -> str:
        return self.request("GET", url, **kw).text

    def post_json(self, url: str, body: dict):
        r = self.request("POST", url, json=body, headers={"Accept": "application/json"})
        if r.status_code == 204 or not r.content.strip():
            return []  # FINRA answers "no data" with an empty body
        try:
            return r.json()
        except ValueError as e:
            raise DataError(f"{url.split('/')[2]} sent an unreadable reply") from e

    def download(self, url: str, dest: Path, progress=None) -> Path:
        r = self.request("GET", url, stream=True)
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        tmp = dest.with_suffix(dest.suffix + ".part")
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        tmp.replace(dest)
        return dest


def cached_json(path: Path, max_age_s: float, fetch):
    """Return JSON from `path` if fresher than max_age_s, else call fetch() and save it."""
    if path.exists() and time.time() - path.stat().st_mtime < max_age_s:
        try:
            return json.loads(path.read_text())
        except ValueError:
            pass
    data = fetch()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return data
