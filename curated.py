"""Curated sessions: standard, time-efficient structures, stored as data in sessions/*.toml.

Steps use the library's structure and relative targets (run: threshold pace or threshold HR; bike: FTP;
swim: CSS), so they follow your zones like the library sessions do. The kinds the planner uses are listed
at the top of each file.
"""
import glob
import os
import tomllib

import library

SESSIONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sessions")


def sessions(current_thr):
    """All curated sessions as library entries (est_s / hard_s filled in, eligible)."""
    speed = 1000 / current_thr["run_threshold_pace"] if current_thr.get("run_threshold_pace") else None
    out = []
    for path in sorted(glob.glob(os.path.join(SESSIONS_DIR, "*.toml"))):
        with open(path, "rb") as f:
            data = tomllib.load(f)
        sport = data["sport"]
        for s in data["session"]:
            est, hard = library.summarize(s["steps"], sport, speed if sport == "run" else None)
            out.append({"id": f"curated-{sport}-{s['id']}", "name": s["name"], "sport": sport, "kind": s["kind"],
                        "created": "2026-12-22", "source": "curated", "eligible": True,
                        "est_s": est, "hard_s": hard, "steps": s["steps"]})
    return out
