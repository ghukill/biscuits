"""Read-only OpenProject API v3 client for biscuits.

SAFETY: this module can only issue HTTP GET. There is deliberately no generic
`request(method, ...)` helper here. Writes live in writes.py, which is gated by
the [writes] section of the config (default: preview, i.e. nothing is sent).

An OP is one person's connection, and always needs that person's key: there is
no default key to fall back on. The server's own admin token is only used by
opadmin.py.
"""

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import config as _config

# Pages of a collection fetched side by side (see OP.get_all).
PAGE_WORKERS = 6


class OPError(RuntimeError):
    def __init__(self, msg, status=None, body=None):
        super().__init__(msg)
        self.status = status
        self.body = body


def base_url():
    return _config.load().op_url


def auth_header(key):
    return "Basic " + base64.b64encode(f"apikey:{key}".encode()).decode()


def web_url(path=""):
    """Link into OP's own web UI (e.g. web_url('/work_packages/12'))."""
    return base_url() + path


class _KeepKeyHome(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but drop the key when one leaves OpenProject's host
    (urllib would otherwise copy the Authorization header to wherever it goes)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl)[:2] != urllib.parse.urlsplit(req.full_url)[:2]:
            new.remove_header("Authorization")
        return new


_download_opener = urllib.request.build_opener(_KeepKeyHome)


class OP:
    def __init__(self, key, actor=None):
        if not key:
            raise ValueError("An OpenProject connection needs a key")
        self.key = key
        self.actor = actor  # who this is, for the write log

    def get(self, path, params=None, timeout=30):
        """GET /api/v3{path}. The only way this module talks to OpenProject."""
        url = f"{base_url()}/api/v3{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url, method="GET",
            headers={"Authorization": auth_header(self.key), "Accept": "application/hal+json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            raise OPError(f"GET {path} -> HTTP {e.code}", status=e.code) from e
        except urllib.error.URLError as e:
            raise OPError(f"GET {path} -> {e.reason}") from e

    def download(self, href, timeout=60):
        """GET a file (an attachment's downloadLocation) and return the open response,
        for the caller to stream and close.

        The person's key only goes to OpenProject itself: a download location
        elsewhere (e.g. a signed link to external storage) is fetched without it.
        """
        url = urllib.parse.urljoin(base_url() + "/", str(href))
        op = urllib.parse.urlsplit(base_url())
        own = urllib.parse.urlsplit(url)[:2] == op[:2]
        req = urllib.request.Request(url, method="GET",
                                     headers={"Authorization": auth_header(self.key)} if own else {})
        try:
            return _download_opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            raise OPError(f"GET {urllib.parse.urlsplit(url).path} -> HTTP {e.code}", status=e.code) from e
        except urllib.error.URLError as e:
            raise OPError(f"GET {urllib.parse.urlsplit(url).path} -> {e.reason}") from e

    def get_all(self, path, params=None, page_size=100, workers=PAGE_WORKERS):
        """Fetch every element of a collection.

        The first page gives the total, then the rest are fetched in parallel
        (#3473): one after another, a full pull of ~23 pages took 13–28 s.

        OP quirk: `offset` is a 1-based PAGE NUMBER, not a row offset. Also note
        /work_packages applies a default open-only filter unless `filters` is
        passed explicitly (pass filters='[]' for everything). Pass a stable
        `sortBy` (e.g. by id) so pages fetched side by side don't overlap.
        """
        def page(n):
            d = self.get(path, dict(params or {}, pageSize=page_size, offset=n))
            return d.get("_embedded", {}).get("elements", []), d.get("total", 0)

        out, total = page(1)
        pages = -(-total // page_size) if out else 1
        if pages > 1:
            with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
                for els, _ in ex.map(page, range(2, pages + 1)):
                    out += els
        # Rows shift between pages if something changes mid-pull: keep each once.
        seen, unique = set(), []
        for e in out:
            key = e.get("id") if isinstance(e, dict) else None
            if key is not None:
                if key in seen:
                    continue
                seen.add(key)
            unique.append(e)
        return unique


def capable(op, action, context, principal_id):
    """Does OpenProject say this person may do `action` (e.g. "projects/create")
    in `context` ("g" for global, "p<id>" for a project)? True or False, or None
    when OpenProject can't say (an older build, or no permission to ask), and
    then the caller shows the control and lets OpenProject decide when it's used.

    A read through /capabilities, so it's still a GET."""
    if principal_id is None:
        return None
    filters = json.dumps([{"action": {"operator": "=", "values": [action]}},
                          {"principal": {"operator": "=", "values": [str(principal_id)]}},
                          {"context": {"operator": "=", "values": [context]}}])
    try:
        d = op.get("/capabilities", {"filters": filters, "pageSize": 1})
    except OPError as e:
        if e.status == 401:
            raise
        return None
    if not isinstance(d.get("total"), int):
        return None
    return d["total"] > 0
