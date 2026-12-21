"""Session library from the Garmin workout export (mostly a past coach's TrainingPeaks sessions).

Each workout becomes a device-neutral session:
  {name, sport, kind, created, est_s, hard_s, steps: [...]}
with steps  {label, role, dur_s | dist_m, target: {type: hr|power|pace|none, lo, hi}}  or
            {repeat: n, steps: [...]}.
Targets are converted from the coach's absolute numbers to fractions of your threshold at the time
the workout was written (threshold HR, FTP, threshold speed), so they re-scale to current zones.
"""
import datetime as dt
import json
import os
import re

SPORT = {"running": "run", "cycling": "bike", "swimming": "swim"}
ROLE = {"warmup": "warmup", "cooldown": "cooldown", "interval": "work", "recovery": "rest", "rest": "rest",
        "other": "work", "main": "work"}
TYPICAL_SPEED = {"run": 1000 / 330, "bike": 30 / 3.6, "swim": 100 / 115}  # m/s when a step has no pace target


def _thresholds(thr_at, created, sport, current):
    """HR targets scale against current threshold HR (LTHR is stable across fitness levels);
    power and pace scale against FTP / threshold pace when the workout was written."""
    t = thr_at(created)
    return {"lthr": current["run_lthr"] if sport == "run" else current["bike_lthr"], "ftp": t["ftp"],
            "speed": 1000 / t["run_threshold_pace"] if t.get("run_threshold_pace") else None}


def _target(step, sport, thr):
    key = (step.get("targetType") or {}).get("workoutTargetTypeKey")
    lo, hi = step.get("targetValueOne"), step.get("targetValueTwo")
    if key == "heart.rate.zone" and lo and hi and thr["lthr"]:
        return {"type": "hr", "lo": round(lo / thr["lthr"], 3), "hi": round(hi / thr["lthr"], 3)}
    if key in ("power.3s", "power.zone", "power.10s", "power.30s", "power.lap") and lo and hi and thr["ftp"]:
        return {"type": "power", "lo": round(lo / thr["ftp"], 3), "hi": round(hi / thr["ftp"], 3)}
    if key == "pace.zone" and lo and hi and sport == "run" and thr["speed"]:
        a, b = sorted((lo, hi))
        return {"type": "pace", "lo": round(a / thr["speed"], 3), "hi": round(b / thr["speed"], 3)}
    return {"type": "none"}


def _step(s, sport, thr):
    if s["type"] == "RepeatGroupDTO":
        return {"repeat": int(s.get("numberOfIterations") or 1),
                "steps": [_step(c, sport, thr) for c in s["workoutSteps"]]}
    cond = (s.get("endCondition") or {}).get("conditionTypeKey")
    val = s.get("endConditionValue") or 0
    role = ROLE.get((s.get("stepType") or {}).get("stepTypeKey"), "work")
    out = {"role": role, "label": (s.get("description") or "").split("\n")[0][:60], "target": _target(s, sport, thr)}
    if cond == "distance" and val:
        out["dist_m"] = round(val)
    elif cond in ("time", "fixed.rest") and val:
        out["dur_s"] = round(val)
        if cond == "fixed.rest":
            out["role"] = "rest"
    else:  # lap button / open step: give it a nominal length so it can be scheduled
        out["dur_s"] = 600 if role in ("warmup", "cooldown") else 300
        out["open"] = True
    return out


def _flat(steps, mult=1):
    for s in steps:
        if "repeat" in s:
            yield from _flat(s["steps"], mult * s["repeat"])
        else:
            yield s, mult


INTENSITY_CUTS = {  # (tempo, threshold, vo2) lower bounds as fraction of threshold
    "hr": (0.90, 0.95, 1.00), "power": (0.76, 0.91, 1.06), "pace": (0.88, 0.95, 1.01)}


def _rel(t):
    return (t["lo"] + t["hi"]) / 2 if t["type"] != "none" else None


def classify(name, sport, steps):
    n = name.lower()
    if "test" in n:
        return "test"
    if any(k in n for k in ("brick", "rotb", "off the bike")):
        return "brick"
    if sport == "swim":
        if any(k in n for k in ("technique", "drill", "rhythm", "paddles")):
            return "technique"
        if any(k in n for k in ("vo2", "speed", "sprint", "race start", "punchy", "short", "50m")):
            return "vo2"
        if any(k in n for k in ("threshold", "css", "broken", "descending", "stepped", "pace work", "100s", "200s", "unders")):
            return "threshold"
        return "endurance"
    secs = [0.0, 0.0, 0.0, 0.0]  # time-weighted work seconds per level
    for st_, m in _flat(steps):
        if st_["role"] != "work":
            continue
        r = _rel(st_["target"])
        if r is None:
            continue
        cuts = INTENSITY_CUTS[st_["target"]["type"]]
        level = 3 if r >= cuts[2] else 2 if r >= cuts[1] else 1 if r >= cuts[0] else 0
        if "dur_s" in st_:
            sec = st_["dur_s"]
        else:
            speed = TYPICAL_SPEED[sport] * (r if st_["target"]["type"] == "pace" else 1)
            sec = st_["dist_m"] / speed
        secs[level] += m * sec
    work = sum(secs)
    if work == 0:
        if any(k in n for k in ("threshold", "lt2", "z4", "ftp")):
            return "threshold"
        if any(k in n for k in ("tempo", "z3", "progressive")):
            return "tempo"
        return "endurance"
    # highest level that holds at least 25% of work time (a short opener doesn't define the session)
    best, acc = 0, 0.0
    for lvl in (3, 2, 1):
        acc += secs[lvl]
        if secs[lvl] >= 0.25 * work or acc >= 0.4 * work:
            best = lvl
            break
    return ["endurance", "tempo", "threshold", "vo2"][best]


def summarize(steps, sport, thr_speed=None):
    """Estimated total seconds and seconds above Z2 (relative target at/above tempo)."""
    tot = hard = 0.0
    for s, m in _flat(steps):
        if "dur_s" in s:
            sec = s["dur_s"]
        else:
            speed = TYPICAL_SPEED[sport]
            if s["target"]["type"] == "pace" and thr_speed:
                speed = thr_speed * _rel(s["target"])
            sec = s["dist_m"] / speed
        tot += m * sec
        r = _rel(s["target"])
        if r is not None and r >= INTENSITY_CUTS[s["target"]["type"]][0]:
            hard += m * sec
    return round(tot), round(hard)


def load_library(gdir, thr_at, current_thr):
    path = os.path.join(gdir, "DI-Connect-Fitness")
    files = [f for f in os.listdir(path) if f.endswith("_workout.json")]
    if not files:
        return []
    raw = json.load(open(os.path.join(path, files[0])))[0]["workoutList"]
    latest = {}
    for w in raw:
        sport = SPORT.get(w["sportType"]["sportTypeKey"])
        if not sport:
            continue
        name = re.sub(r"\s+", " ", w["workoutName"]).strip()
        key = (sport, re.sub(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*\s*\d{4}\b", "", name.lower()).strip(" -"))
        if key not in latest or w["createdDate"] > latest[key]["createdDate"]:
            latest[key] = w
    out = []
    for (sport, _), w in latest.items():
        created = dt.date.fromisoformat(w["createdDate"][:10])
        thr = _thresholds(thr_at, created, sport, current_thr)
        steps = [_step(s, sport, thr) for s in w["workoutSteps"]]
        kind = classify(w["workoutName"], sport, steps)
        cur_speed = 1000 / current_thr["run_threshold_pace"] if current_thr.get("run_threshold_pace") else None
        est, hard = summarize(steps, sport, cur_speed)
        if est < 600:
            continue
        out.append({"id": w["workoutId"], "name": w["workoutName"].strip(), "sport": sport, "kind": kind,
                    "created": created.isoformat(), "source": w.get("workoutProvider") or "Garmin",
                    "est_s": est, "hard_s": hard, "steps": steps})
    out.sort(key=lambda x: (x["sport"], x["kind"], x["created"]))
    return out


def mark_eligible(lib, since="", source="", run_sessions="curated"):
    """Flag which library sessions the planner may use (bike/swim by date and source; run only if
    run_sessions == "library", otherwise the curated run sessions are used instead)."""
    for w in lib:
        ok = (not since or w["created"] >= since) and (not source or w.get("source") == source)
        if w["sport"] == "run":
            ok = ok and run_sessions == "library"
        w["eligible"] = ok
    return lib
