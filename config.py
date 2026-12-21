"""Where things live. Set in the environment or .env (see .env.example); defaults suit running from the repo.

TRI_GARMIN_EXPORT    Garmin GDPR export's DI_CONNECT folder (history; optional once sync.py has run)
TRI_RUNALYZE_EXPORT  Runalyze GDPR backup folder (history; optional)
TRI_DATA             caches + data.json (rebuildable)                        default: ./out
TRI_SITE             files served to the browser (report.html, weekly/)     default: TRI_DATA
TRI_STATE            training-plan.json, pushed.json, races.json, proposals,
                     approvals, PAUSE (the only part to back up)             default: ./state
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from envfile import load_dotenv  # noqa: E402

load_dotenv()


def _path(var, default):
    v = os.environ.get(var)
    return os.path.abspath(os.path.expanduser(v)) if v else default


GARMIN_EXPORT = _path("TRI_GARMIN_EXPORT", None)
RUNALYZE_EXPORT = _path("TRI_RUNALYZE_EXPORT", None)
DATA = _path("TRI_DATA", os.path.join(HERE, "out"))
SITE = _path("TRI_SITE", DATA)
STATE = _path("TRI_STATE", os.path.join(HERE, "state"))

PLAN_FILE = os.path.join(STATE, "training-plan.json")
PUSHED_FILE = os.path.join(STATE, "pushed.json")
RACES_FILE = os.path.join(STATE, "races.json")
PROPOSALS_FILE = os.path.join(STATE, "proposals.json")
APPROVALS_FILE = os.path.join(STATE, "approvals.json")
PAUSE_FILE = os.path.join(STATE, "PAUSE")
REPLAN_REQUEST_FILE = os.path.join(STATE, "replan-request.json")
REPLAN_DONE_FILE = os.path.join(STATE, "replan-done.json")


def ensure_dirs():
    for d in (DATA, SITE, STATE):
        os.makedirs(d, exist_ok=True)
