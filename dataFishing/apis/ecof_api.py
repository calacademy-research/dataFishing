"""Client for the ECoF Data API, the California Academy of Sciences' keyed JSON
interface to Eschmeyer's Catalog of Fishes.
https://collections.calacademy.org/ecof/data/

The Eschmeyer module reads the catalog only through this client. There is no
other source and no fallback to the catalog's web pages.

Setup:
    1. Fill in the form at https://collections.calacademy.org/ecof/data/ ;
       a code is emailed, and entering it on the page that follows the form
       shows the key.
    2. Put the key in the environment variable ECOF_API_KEY, or in apikeys.env
       as ECOF_API_KEY=ecof_...

ECOF_API_URL overrides the base URL (for a test instance of the API).

Limits are per key; GET /v1/me shows them and what has been used. The client
paces itself to the per-minute limit, from the X-RateLimit headers and, when
the API still answers 429 for the minute, its retry_after. Any other refusal,
including a 429 for the daily or 30-day limit, raises EcofApiError with the
API's own message.
"""

import logging
import os
import time
from typing import Dict, List, Optional

import requests

from .. import __version__

DEFAULT_API_URL = "https://collections.calacademy.org/ecof/data"
USER_AGENT = f"dataFishing-ecof/{__version__} (ECoF Data API)"
RECORDS_BATCH = 200  # names per POST /v1/names/match?include=records (the API's maximum)
TIMEOUT = 60         # seconds per request


class EcofApiError(Exception):
    """The API refused a request or could not be reached. The message says why."""


class EcofClient:
    """One API key's session, sequential requests. Counts .requests and .records."""

    def __init__(self, key: Optional[str] = None, url: Optional[str] = None,
                 max_retries: int = 3, retry_delay: float = 5,
                 session: Optional[requests.Session] = None):
        self.url = (url or os.environ.get("ECOF_API_URL") or DEFAULT_API_URL).rstrip("/")
        key = key or os.environ.get("ECOF_API_KEY")
        if not key:
            raise EcofApiError(
                "ECOF_API_KEY is not set. Eschmeyer's Catalog is read through the "
                f"ECoF Data API, which needs a key: apply at {self.url}/ and set "
                "ECOF_API_KEY in the environment or in apikeys.env.")
        self.session = session or requests.Session()
        self.session.headers.update({"X-API-Key": key, "User-Agent": USER_AGENT})
        self.max_retries = max(1, int(max_retries))
        self.retry_delay = retry_delay
        self.requests = 0
        self.records = 0           # sum of X-Records-Counted
        self._minute_left = None   # X-RateLimit-Remaining of the last response
        self._minute_reset = 0.0   # X-RateLimit-Reset, Unix time

    def _request(self, method: str, path: str, **kwargs) -> dict:
        if self._minute_left == 0:
            wait = max(0.0, self._minute_reset - time.time()) + 1
            logging.info(f"🐟 Eschmeyer - per-minute request limit reached, waiting {wait:.0f} s")
            time.sleep(wait)
        url = f"{self.url}/v1/{path}"
        delay = self.retry_delay
        for attempt in range(1, self.max_retries + 1):
            try:
                r = self.session.request(method, url, timeout=TIMEOUT, **kwargs)
                break
            except (requests.ConnectionError, requests.Timeout) as e:
                if attempt == self.max_retries:
                    raise EcofApiError(f"could not reach {url}: {e}") from e
                logging.warning(f"🐟 Eschmeyer - {e}; retry {attempt}/{self.max_retries - 1} in {delay} s")
                time.sleep(delay)
                delay *= 2
        if path != "me":
            self.requests += 1
        if not r.ok:
            error = _error(r)
            if error.get("code") == "requests_per_minute":
                wait = float(error.get("retry_after") or r.headers.get("Retry-After") or 60) + 1
                logging.info(f"🐟 Eschmeyer - per-minute request limit reached, waiting {wait:.0f} s")
                time.sleep(wait)
                return self._request(method, path, **kwargs)
            raise EcofApiError(_explain(r, error, self.url))
        if "X-RateLimit-Remaining" in r.headers:
            self._minute_left = int(r.headers["X-RateLimit-Remaining"])
            self._minute_reset = float(r.headers["X-RateLimit-Reset"])
        self.records += int(r.headers.get("X-Records-Counted", 0))
        return r.json()

    def me(self) -> dict:
        """GET /v1/me: the key's access level, limits and use. Not counted as a request."""
        return self._request("GET", "me")

    def match_records(self, names: List[str]) -> Dict[str, dict]:
        """POST /v1/names/match?include=records, RECORDS_BATCH names a request.

        Returns {name sent: result row}. row["records"] holds the full record
        of every catalog name whose current name is the input, whatever its
        status, and of every name described as the input. These are the entries
        the catalog's own species search (fishcatget.asp?tbl=species) lists.
        """
        out: Dict[str, dict] = {}
        for i in range(0, len(names), RECORDS_BATCH):
            body = self._request("POST", "names/match", params={"include": "records"},
                                 json={"names": names[i:i + RECORDS_BATCH]})
            batch = names[i:i + RECORDS_BATCH]
            if len(body["results"]) != len(batch):
                raise EcofApiError(f"sent {len(batch)} names to names/match and got "
                                   f"{len(body['results'])} results back")
            for name, row in zip(batch, body["results"]):
                out[name] = row
        return out


def _error(r: requests.Response) -> dict:
    """The API's error object: {"code": ..., "message": ..., and more by code}."""
    try:
        return r.json()["error"]
    except (ValueError, KeyError, TypeError):
        return {"code": "", "message": r.text[:200]}


def _explain(r: requests.Response, error: dict, base: str) -> str:
    """One message for a refused request, built from what the API returned."""
    msg = f"ECoF Data API: HTTP {r.status_code} ({error.get('code') or 'no code'}): {error.get('message')}"
    if r.status_code == 401:
        msg += f"\nApply for a key at {base}/ and set ECOF_API_KEY."
    elif r.status_code == 429:
        if error.get("available_on"):
            msg += f"\nRecords are available again on {error['available_on']} (UTC)."
        if "records_remaining" in error:
            msg += (f" The request needed {error.get('records_requested')} records;"
                    f" {error['records_remaining']} are left.")
        elif error.get("retry_after") is not None and not error.get("available_on"):
            at = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + float(error["retry_after"])))
            msg += f"\nRetry after {at} ({error['retry_after']} s from now)."
        msg += f"\nGET {base}/v1/me shows the key's limits and use."
    return msg
