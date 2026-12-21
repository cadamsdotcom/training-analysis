"""Tiny web server for the report (stdlib only; the only code the web container runs).

Serves TRI_SITE (report.html, weekly/) and a small API:
  GET  /api/ping                                   → {"ok": true}
  GET  /api/plan                                   → TRI_STATE/training-plan.json ({} if none yet)
  PUT  /api/plan  (If-Match: <plan.modified> | *)  → saves it atomically; 409 if it changed since you loaded it
  GET  /api/proposals                              → TRI_STATE/proposals.json
  POST /api/proposals/<id>/approve | dismiss       → appends to TRI_STATE/approvals.json (applied by the job)
  POST /api/replan  {"days": 1-7, "fresh": bool}   → writes TRI_STATE/replan-request.json (handled by the job)
No secrets, no outbound calls. Put it behind a reverse proxy that limits who can reach it.

  python3 -I server.py [--port 8790] [--bind 0.0.0.0]
"""
import datetime as dt
import json
import mimetypes
import os
import re
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SITE = os.path.abspath(os.environ.get("TRI_SITE", "site"))
STATE = os.path.abspath(os.environ.get("TRI_STATE", "state"))
PLAN = os.path.join(STATE, "training-plan.json")
PROPOSALS = os.path.join(STATE, "proposals.json")
APPROVALS = os.path.join(STATE, "approvals.json")
REPLAN = os.path.join(STATE, "replan-request.json")
MAX_BODY = 4 * 1024 * 1024
LOCK = threading.Lock()


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    tmp = f"{path}.tmp{threading.get_ident()}"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


class Handler(BaseHTTPRequestHandler):
    server_version = "tri"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.command, self.path))

    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("too large")
        return self.rfile.read(n)

    # ---- GET
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/ping":
            return self.send_json(200, {"ok": True})
        if path == "/api/plan":
            return self.send_json(200, read_json(PLAN, {}))
        if path == "/api/proposals":
            return self.send_json(200, read_json(PROPOSALS, []))
        if path in ("", "/"):
            self.send_response(302)
            self.send_header("Location", "/report.html")
            self.end_headers()
            return None
        return self.serve_file(path)

    def serve_file(self, path):
        rel = os.path.normpath(path.lstrip("/"))
        full = os.path.abspath(os.path.join(SITE, rel))
        if rel.startswith("..") or any(p.startswith(".") for p in rel.split(os.sep)) or not full.startswith(SITE + os.sep):
            return self.send_json(404, {"error": "not found"})
        if not os.path.isfile(full):
            return self.send_json(404, {"error": "not found"})
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---- PUT /api/plan
    def do_PUT(self):
        if self.path.split("?", 1)[0] != "/api/plan":
            return self.send_json(404, {"error": "not found"})
        try:
            b = json.loads(self.read_body())
        except ValueError as e:
            return self.send_json(400, {"error": f"bad body: {e}"})
        if not isinstance(b, dict) or b.get("format") != "training-analysis-plan" or not isinstance(b.get("plan"), dict) \
                or not isinstance(b["plan"].get("weeks", []), list):
            return self.send_json(400, {"error": "not a training-analysis plan"})
        with LOCK:
            current = read_json(PLAN, {})
            have = (current.get("plan") or {}).get("modified")
            want = self.headers.get("If-Match")
            if have and want != "*" and want != have:
                return self.send_json(409, {"error": "plan changed since you loaded it", "modified": have})
            b["plan"]["modified"] = dt.datetime.now(dt.timezone.utc).isoformat()
            b["saved"] = b["plan"]["modified"]
            os.makedirs(STATE, exist_ok=True)
            write_json(PLAN, b)
        return self.send_json(200, {"ok": True, "modified": b["plan"]["modified"]})

    # ---- POST /api/replan  {days: 1-7, fresh: bool}
    def replan(self):
        try:
            body = json.loads(self.read_body() or b"{}")
            days = int(body.get("days", 7))
            fresh = body.get("fresh", False)
        except (ValueError, TypeError, AttributeError) as e:
            return self.send_json(400, {"error": f"bad body: {e}"})
        if not 1 <= days <= 7 or not isinstance(fresh, bool):
            return self.send_json(400, {"error": "days must be 1-7 and fresh true/false"})
        req = {"id": uuid.uuid4().hex[:12], "days": days, "fresh": fresh, "at": dt.datetime.now(dt.timezone.utc).isoformat()}
        with LOCK:
            os.makedirs(STATE, exist_ok=True)
            write_json(REPLAN, req)
        return self.send_json(202, {"ok": True, **req})

    # ---- POST /api/proposals/<id>/<action>
    def do_POST(self):
        if self.path.split("?", 1)[0] == "/api/replan":
            return self.replan()
        m = re.fullmatch(r"/api/proposals/([A-Za-z0-9._-]{1,80})/(approve|dismiss)", self.path.split("?", 1)[0])
        if not m:
            return self.send_json(404, {"error": "not found"})
        pid, action = m.groups()
        with LOCK:
            if not any(p.get("id") == pid for p in read_json(PROPOSALS, [])):
                return self.send_json(404, {"error": "no such proposal"})
            approvals = read_json(APPROVALS, [])
            approvals.append({"id": pid, "action": action, "at": dt.datetime.now(dt.timezone.utc).isoformat()})
            os.makedirs(STATE, exist_ok=True)
            write_json(APPROVALS, approvals[-500:])
        return self.send_json(200, {"ok": True, "id": pid, "action": action})


def make_server(port=8790, bind="0.0.0.0"):
    return ThreadingHTTPServer((bind, port), Handler)


if __name__ == "__main__":
    args = sys.argv[1:]
    port = int(args[args.index("--port") + 1]) if "--port" in args else int(os.environ.get("PORT", 8790))
    bind = args[args.index("--bind") + 1] if "--bind" in args else "0.0.0.0"
    print(f"serving {SITE} (state {STATE}) on {bind}:{port}", flush=True)
    make_server(port, bind).serve_forever()
