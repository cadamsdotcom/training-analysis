"""Minimal client for Garmin's official Personal API (read-only), stdlib only.

Auth (developer.garmin.com/gc-developer-program/personal/personal-api/):
  POST /personalapitoken-service/personal-api/personal-api-key/token  with  Authorization: ApiKey <key>
  returns an access token, sent as a Bearer token on data requests.
Endpoints: docs/garmin-personal-api.openapi.json (extracted from Garmin's Swagger page).
The key comes from GARMIN_PERSONAL_API_KEY in .env; neither the key nor tokens are printed.
"""
import http.client
import json
import os
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from envfile import load_dotenv  # noqa: E402

load_dotenv()
BASE = "https://personal.connectapi.garmin.com"
UA = "training-analysis-sync/1.0"
_token = None


class GarminError(Exception):
    def __init__(self, msg, status):
        super().__init__(msg)
        self.status = status


def _request(method, path, headers, params=None, raw=False):
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, method=method, headers={"User-Agent": UA, "Accept": "*/*", **headers},
                                 data=b"" if method == "POST" else None)
    for wait in (5, 15, 45, None):   # seconds before each retry of a 429, 5xx or network error
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
                if raw:
                    return body
                if not body:
                    return None
                try:
                    return json.loads(body)
                except ValueError:
                    return body.decode(errors="replace").strip()  # e.g. a plain-text token
        except (OSError, http.client.HTTPException) as e:   # includes HTTPError, URLError and timeouts
            code = getattr(e, "code", None)
            if wait is None or (code and code != 429 and code < 500):
                raise GarminError(f"Garmin {method} {path} failed: {f'HTTP {code}' if code else getattr(e, 'reason', e)}", code) from None
            time.sleep(wait)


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
