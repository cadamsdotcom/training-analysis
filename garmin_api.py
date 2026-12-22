"""Minimal client for Garmin's official Personal API (read-only), stdlib only.

Auth (developer.garmin.com/gc-developer-program/personal/personal-api/):
  POST /personalapitoken-service/personal-api/personal-api-key/token  with  Authorization: ApiKey <key>
  returns an access token, sent as a Bearer token on data requests.
Endpoints: docs/garmin-personal-api.openapi.json (extracted from Garmin's Swagger page).
The key comes from GARMIN_PERSONAL_API_KEY in .env; neither the key nor tokens are printed.
Temporary failures (429, 5xx, network trouble) are retried a few times before raising GarminError.
"""
import datetime as dt
import email.utils
import html
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from envfile import load_dotenv  # noqa: E402

load_dotenv()
BASE = "https://personal.connectapi.garmin.com"
UA = "training-analysis-sync/1.0"
RETRY_WAITS = (5, 15, 45)   # seconds before each retry
RETRY_AFTER_CAP = 120       # longest Retry-After we sit through
_token = None


class GarminError(Exception):
    """status: HTTP status, or None. temporary: an outage worth waiting out (429, 5xx, network), as opposed to
    something you need to fix (missing key, 401/403, other 4xx)."""
    def __init__(self, msg, status=None, temporary=False, retry_after=0):
        super().__init__(msg)
        self.status = status
        self.temporary = temporary
        self.retry_after = retry_after   # seconds Garmin asked us to wait


def _redact(text, headers):
    """Drop the API key and token from text that will be printed (an error body could echo them)."""
    for secret in (os.environ.get("GARMIN_PERSONAL_API_KEY"), _token, headers.get("Authorization", "").partition(" ")[2]):
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def _is_html(body):
    return bool(re.match(rb"(\xef\xbb\xbf)?\s*<(!doctype html|html|head|!--)", body[:2000], re.I))


def _describe(body, resp_headers, headers):
    """What to show of an error response: a short text/JSON body, or just the title and cf-ray of an HTML page."""
    parts = []
    if _is_html(body) or "html" in (resp_headers.get("Content-Type") or "").lower():
        m = re.search(r"<title[^>]*>(.*?)</title>", body.decode(errors="replace"), re.I | re.S)
        title = " ".join(html.unescape(m.group(1)).split()) if m else ""
        if title:
            parts.append(f'"{_redact(title, headers)[:120]}"')
    else:
        parts.append(_redact(body.decode(errors="replace").strip(), headers)[:300])
    if resp_headers.get("cf-ray"):
        parts.append(f"(cf-ray {resp_headers['cf-ray'][:60]})")
    return " ".join(p for p in parts if p)


def _retry_after(value):
    """Seconds asked for by a Retry-After header (a number or an HTTP date); 0 if absent or unreadable."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
        return max(0, (when - dt.datetime.now(dt.timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return 0


def _request(method, path, headers, params=None, raw=False):
    """One API call. Temporary failures are retried after each of RETRY_WAITS, or later if Garmin asks for it."""
    for wait in (*RETRY_WAITS, None):
        try:
            return _attempt(method, path, headers, params, raw)
        except GarminError as e:
            if not e.temporary or wait is None:
                raise
            wait = max(wait, min(e.retry_after, RETRY_AFTER_CAP))
            print(f"{e}; retrying in {wait:.0f} s", file=sys.stderr)
        time.sleep(wait)


def _attempt(method, path, headers, params, raw):
    def error(what, status=None, temporary=False, retry_after=0):
        return GarminError(f"Garmin {method} {path} failed: {what}".rstrip(), status, temporary, retry_after)
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, method=method, headers={"User-Agent": UA, "Accept": "*/*", **headers},
                                 data=b"" if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body, status, resp_headers = r.read(), r.status, r.headers
    except urllib.error.HTTPError as e:
        try:
            body = e.read(65536)
        except (OSError, http.client.HTTPException):
            body = b""   # the status is what matters
        raise error(f"HTTP {e.code} {_describe(body, e.headers, headers)}", e.code, e.code == 429 or e.code >= 500,
                    _retry_after(e.headers.get("Retry-After"))) from None
    except (OSError, http.client.HTTPException) as e:   # URLError, timeouts, dropped connections, short bodies
        reason = getattr(e, "reason", None) or e
        raise error(_redact(str(reason) or type(reason).__name__, headers), temporary=True) from None
    except ValueError:   # http.client quotes the offending header in its message, so don't repeat it
        raise error("the API key or token contains characters that can't be sent") from None
    if _is_html(body):   # an error or maintenance page served as a success
        raise error(f"HTTP {status} but an HTML page instead of data {_describe(body, resp_headers, headers)}", status, True)
    if raw:
        return body
    if not body:
        return None
    try:
        return json.loads(body)
    except ValueError:
        return body.decode(errors="replace").strip()  # e.g. a plain-text token


def token():
    """Exchange the personal API key for an access token (kept in memory only)."""
    global _token
    if _token:
        return _token
    key = os.environ.get("GARMIN_PERSONAL_API_KEY")
    if not key:
        raise GarminError("Set GARMIN_PERSONAL_API_KEY in .env (Garmin Connect web → Personal API Key).", None)
    res = _request("POST", "/personalapitoken-service/personal-api/personal-api-key/token", {"Authorization": f"ApiKey {key}"})
    if isinstance(res, dict):
        _token = res.get("access_token") or res.get("accessToken") or res.get("token")
        if not _token:
            raise GarminError(f"Unexpected token response; fields: {sorted(res)}", None)
    elif isinstance(res, str):
        _token = res
    else:
        raise GarminError("Unexpected token response type", None)
    return _token


def get(path, params=None, raw=False):
    return _request("GET", path, {"Authorization": f"Bearer {token()}"}, params, raw)
