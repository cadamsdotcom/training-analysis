"""Load and normalize the Garmin and Runalyze exports.

Garmin summarizedActivities units: duration/movingDuration in ms, distance in cm,
avgSpeed * 10 = m/s, startTimeLocal = local wall-clock encoded as a UTC epoch (ms).
Runalyze per-activity summary fields are null in this export, so only the raw
streams are used (best 20-min bike power) plus the Health*.csv files.
"""
import csv
import datetime as dt
import glob
import json
import os

SPORT_MAP = {
    "running": "run", "track_running": "run", "trail_running": "run", "treadmill_running": "run",
    "cycling": "bike", "indoor_cycling": "bike", "road_biking": "bike", "virtual_ride": "bike",
    "lap_swimming": "swim", "open_water_swimming": "swim",
    "strength_training": "strength",
}


def wallclock(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).replace(tzinfo=None)


def load_garmin_sync(out_dir):
    """Activities, stream summaries and wellness pulled by sync.py (Garmin Personal API), if any."""
    cache = os.path.join(out_dir, "cache", "garmin")

    def read(name, default):
        p = os.path.join(cache, name)
        return json.load(open(p)) if os.path.exists(p) else default
    acts = list(read("activities.json", {}).values())
    streams = read("streams.json", {})
    wellness = read("wellness.json", {})
    return acts, streams, wellness


def garmin_stale(out_dir):
    """A sentence saying since when Garmin data is stale, or None if the last sync completed."""
    p = os.path.join(out_dir, "cache", "garmin", "sync.json")
    if not os.path.exists(p):
        return None
    with open(p) as f:
        s = json.load(f)
    if not s.get("redo_from"):
        return None
    return f"Garmin data is stale. Last complete sync: {s.get('last_ok', 'not recorded')[:16].replace('T', ' ')}."


def load_garmin_activities(gdir, extra_raw=()):
    """Export activities, plus API-synced ones (same record format) that the export doesn't have."""
    raw = []
    for f in glob.glob(os.path.join(gdir, "DI-Connect-Fitness", "*_summarizedActivities.json")):
        raw.extend(json.load(open(f))[0]["summarizedActivitiesExport"])
    have = {x["activityId"] for x in raw}
    raw.extend(x for x in extra_raw if x["activityId"] not in have)
    acts = []
    for x in raw:
        atype = x.get("activityType")
        if atype == "multi_sport":
            continue  # children carry the training; races are rebuilt in load_races
        start = wallclock(x["startTimeLocal"])
        dur = (x.get("movingDuration") or x.get("duration") or 0) / 1000
        dist = (x.get("distance") or 0) / 100
        zones = [(x.get(f"hrTimeInZone_{i}") or 0) / 1000 for i in range(7)]
        acts.append({
            "id": x["activityId"],
            "start": start,
            "date": start.date(),
            "type": atype,
            "sport": SPORT_MAP.get(atype, "other"),
            "name": x.get("name") or "",
            "dur_s": dur,
            "dist_m": dist,
            "speed_ms": (x.get("avgSpeed") or 0) * 10,
            "avg_hr": x.get("avgHr"),
            "avg_power": x.get("avgPower"),
            "norm_power": x.get("normPower"),
            "load": x.get("activityTrainingLoad") or 0,
            "aero_te": x.get("aerobicTrainingEffect"),
            "anaero_te": x.get("anaerobicTrainingEffect"),
            "zones_s": zones,
            "has_zones": sum(zones) > 0,
            "vo2max": x.get("vO2MaxValue"),
            "parent_id": x.get("parentId"),
            "elev_gain": (x.get("elevationGain") or 0) / 100,
            "synced": x.get("source") == "garmin-personal-api",
        })
    acts.sort(key=lambda a: a["start"])
    return acts, raw


def race_kind(total_km):
    if total_km >= 200:
        return "Ironman"
    if total_km >= 90:
        return "70.3"
    if total_km >= 40:
        return "Olympic"
    if total_km >= 18:
        return "Sprint"
    return "Short/training"


def make_leg(sport, t_s, d_m, hr_time, pw_time, pw_t, np_):
    """t_s seconds, d_m metres; hr_time / pw_time are HR*seconds and power*seconds sums."""
    leg = {"sport": sport, "min": round(t_s / 60, 2), "km": round(d_m / 1000, 2),
           "avg_hr": round(hr_time / t_s) if t_s and hr_time else None,
           "avg_power": round(pw_time / pw_t) if pw_t else None, "norm_power": np_}
    if sport == "swim" and d_m:
        leg["pace"] = round(t_s / (d_m / 100), 1)  # s/100m
    if sport == "run" and d_m:
        leg["pace"] = round(t_s / (d_m / 1000), 1)  # s/km
    if sport == "bike" and t_s:
        leg["kmh"] = round(d_m / t_s * 3.6, 2)
    return leg


def load_races(raw):
    """Multisport parents with their legs (swim / T1 / bike / T2 / run)."""
    kids = {}
    for x in raw:
        if x.get("parentId"):
            kids.setdefault(x["parentId"], []).append(x)
    races = []
    for x in raw:
        if x.get("activityType") != "multi_sport":
            continue
        legs = sorted(kids.get(x["activityId"], []), key=lambda k: k["startTimeLocal"])
        total_km = sum((k.get("distance") or 0) for k in legs) / 1e5
        race = {
            "id": x["activityId"], "date": wallclock(x["startTimeLocal"]).date().isoformat(),
            "venue": (x.get("name") or "").replace(" Multisport", ""), "kind": race_kind(total_km),
            "total_min": round((x.get("duration") or 0) / 60000, 1), "total_km": round(total_km, 1),
            "source": "Multisport", "legs": [],
        }
        merged = {}  # a leg can be split across several files (e.g. a restarted run): sum them
        for k in legs:
            sport = SPORT_MAP.get(k["activityType"], "transition")
            m = merged.setdefault(sport, {"d": 0.0, "t": 0.0, "hr": 0.0, "pw": 0.0, "pw_t": 0.0, "np": None})
            t = (k.get("duration") or 0) / 1000
            m["d"] += (k.get("distance") or 0) / 100
            m["t"] += t
            m["hr"] += (k.get("avgHr") or 0) * t
            if k.get("avgPower"):
                m["pw"] += k["avgPower"] * t
                m["pw_t"] += t
            m["np"] = k.get("normPower") or m["np"]
        for sport, m in merged.items():
            race["legs"].append(make_leg(sport, m["t"], m["d"], m["hr"], m["pw"], m["pw_t"], m["np"]))
        races.append(race)
    races.sort(key=lambda r: r["date"])
    return races


def assemble_races(acts, known_dates, max_gap_min=20):
    """Races recorded as separate activities (watch not in multisport mode, or the bike on another
    head unit): an open-water swim, then a ride, then a run, each starting within `max_gap_min`
    of the previous one ending, on a day with no multisport file."""
    by_day = {}
    for a in acts:
        if a["sport"] in ("swim", "bike", "run") and not a.get("parent_id"):
            by_day.setdefault(a["date"], []).append(a)
    races = []
    gap = dt.timedelta(minutes=max_gap_min)
    for day, items in sorted(by_day.items()):
        if day.isoformat() in known_dates:
            continue
        items.sort(key=lambda a: a["start"])
        for i, sw in enumerate(items):
            if sw["type"] != "open_water_swimming" or sw["dist_m"] < 400:
                continue
            chain, end = [sw], sw["start"] + dt.timedelta(seconds=sw["dur_s"])
            for want in ("bike", "run"):
                nxt = next((a for a in items if a["sport"] == want and end - dt.timedelta(minutes=5) <= a["start"] <= end + gap), None)
                if not nxt:
                    break
                chain.append(nxt)
                end = nxt["start"] + dt.timedelta(seconds=nxt["dur_s"])
            if len(chain) < 3:
                continue
            total_km = sum(a["dist_m"] for a in chain) / 1000
            if chain[1]["dist_m"] < 15000 or chain[2]["dist_m"] < 4000:
                continue  # too short to be a race bike/run: likely a brick session
            name = next((a["name"] for a in chain if a.get("name") and " - " in a["name"]), chain[0].get("name", ""))
            venue = name.split(" - ")[0].replace(" Open Water Swimming", "").strip() or "Unknown"
            race = {"id": f"assembled-{day.isoformat()}", "date": day.isoformat(), "venue": venue,
                    "kind": race_kind(total_km), "total_km": round(total_km, 1),
                    "total_min": round((end - sw["start"]).total_seconds() / 60, 1),
                    "source": "Separate" + (" + Runalyze" if any(a.get("estimated") for a in chain) else ""),
                    "legs": []}
            for a in chain:
                race["legs"].append(make_leg(a["sport"], a["dur_s"], a["dist_m"], (a["avg_hr"] or 0) * a["dur_s"],
                                             (a["avg_power"] or 0) * a["dur_s"], a["dur_s"] if a["avg_power"] else 0,
                                             a.get("norm_power")))
            races.append(race)
            break
    return races


def load_vo2max(gdir):
    """Daily Garmin VO2max by category (GENERIC = running, CYCLING)."""
    out = {}
    for f in glob.glob(os.path.join(gdir, "DI-Connect-Metrics", "MetricsMaxMetData_*.json")):
        for x in json.load(open(f)):
            cat = "run" if x.get("maxMetCategory") == "GENERIC" else "bike"
            out.setdefault(cat, {})[x["calendarDate"]] = x["vo2MaxValue"]
    return out


def load_race_predictions(gdir):
    out = {}
    for f in glob.glob(os.path.join(gdir, "DI-Connect-Metrics", "RunRacePredictions_*.json")):
        for x in json.load(open(f)):
            out[x["calendarDate"]] = {k: x.get(k) for k in ("raceTime5K", "raceTime10K", "raceTimeHalf")}
    return out


def best_window_avg(dur, power, window=1200):
    """Best average of a stream (power or HR) over `window` seconds from irregular samples (smart recording)."""
    if not dur or not power or len(dur) != len(power):
        return None
    t = []
    e = []  # cumulative energy, each sample holds its power until the next timestamp
    acc = 0.0
    for i in range(len(dur)):
        if i:
            gap = dur[i] - dur[i - 1]
            if gap > 0:
                acc += (power[i] or 0) * min(gap, 5)  # cap gaps so pauses don't count as riding
        t.append(dur[i])
        e.append(acc)
    if not t or t[-1] - t[0] < window:
        return None
    best = 0.0
    j = 0
    for i in range(len(t)):
        while j < len(t) and t[j] - t[i] < window:
            j += 1
        if j >= len(t):
            break
        best = max(best, (e[j] - e[i]) / (t[j] - t[i]))
    return round(best, 1) if best > 0 else None


CACHE_VERSION = 2


def hr_histogram(dur, hr):
    """Seconds spent at each whole bpm (gaps capped at 5 s, implausible values dropped)."""
    hist = {}
    for i in range(1, min(len(dur), len(hr))):
        h = hr[i]
        if not h or not 60 < h < 215:
            continue
        gap = min(dur[i] - dur[i - 1], 5)
        if gap > 0:
            hist[int(h)] = hist.get(int(h), 0) + gap
    return hist


def load_runalyze_streams(rdir, cache_path):
    """Per-activity summaries from Runalyze streams (cached; the first run parses ~1.6 GB):
    duration, distance, avg HR, an HR histogram, best 30 s / 20 / 40 min HR, best 5/20/60 min power."""
    cache = {}
    if os.path.exists(cache_path):
        cache = json.load(open(cache_path))
        if cache.get("_version") != CACHE_VERSION:
            cache = {}
    cache["_version"] = CACHE_VERSION
    files = sorted(glob.glob(os.path.join(rdir, "activities", "*", "*.json")))
    changed = False
    for f in files:
        key = os.path.basename(f)
        if key in cache:
            continue
        d = json.load(open(f))
        start = dt.datetime.fromtimestamp(d["time"], dt.timezone.utc).replace(tzinfo=None)
        rec = {"sport": d.get("sport"), "date": start.date().isoformat(), "start": start.isoformat()}
        s = d["stream"][0] if d.get("stream") else {}
        durs = s.get("Duration") or []
        dists = [x for x in (s.get("Distance") or []) if x is not None]
        hrs = [x for x in (s.get("HeartRate") or []) if x]
        rec["dur_s"] = (durs[-1] - durs[0]) if len(durs) > 1 else 0
        rec["dist_km"] = max(dists) if dists else 0
        rec["avg_hr"] = round(sum(hrs) / len(hrs), 1) if hrs else None
        hr_raw = s.get("HeartRate") or []
        if hrs and len(durs) == len(hr_raw):
            clean, last = [], None
            for h in hr_raw:
                last = h if h and 60 < h < 215 else last
                clean.append(last or 0)
            rec["hr_hist"] = hr_histogram(durs, hr_raw)
            rec["hr30s"] = best_window_avg(durs, clean, 30)
            rec["hr20"] = best_window_avg(durs, clean, 1200)
            rec["hr40"] = best_window_avg(durs, clean, 2400)
        if d.get("sport") in ("Cycling", "Indoor cycling") and s:
            p = s.get("PowerOriginal")
            if isinstance(p, list) and any(p):
                rec["p20"] = best_window_avg(s.get("Duration"), p, 1200)
                rec["p5"] = best_window_avg(s.get("Duration"), p, 300)
                rec["p60"] = best_window_avg(s.get("Duration"), p, 3600)
        cache[key] = rec
        changed = True
    if changed:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        json.dump(cache, open(cache_path, "w"))
    return [v for k, v in cache.items() if k != "_version"]


RUNALYZE_SPORT = {"Running": "run", "Cycling": "bike", "Indoor cycling": "bike", "Swimming": "swim",
                  "Strength training": "strength"}


def runalyze_only_activities(runalyze, garmin_acts, tolerance_min=10):
    """Runalyze activities that aren't in Garmin: no Garmin activity starting within the tolerance and
    none overlapping in time (the other head unit sometimes splits one ride into several files)."""
    import bisect
    spans = sorted((a["start"], a["start"] + dt.timedelta(seconds=a["dur_s"])) for a in garmin_acts)
    starts = [s for s, _ in spans]
    longest = max((e - s for s, e in spans), default=dt.timedelta(0))
    tol = dt.timedelta(minutes=tolerance_min)
    out = []
    for r in runalyze:
        if not r.get("start") or not r.get("dur_s"):
            continue
        t = dt.datetime.fromisoformat(r["start"])
        end = t + dt.timedelta(seconds=r["dur_s"])
        i = bisect.bisect_left(starts, t - tol)
        if i < len(starts) and starts[i] <= t + tol:
            continue
        lo = bisect.bisect_left(starts, t - longest)
        if any(s < end and e > t for s, e in spans[lo:bisect.bisect_right(starts, end)]):
            continue  # overlaps a Garmin activity: same session recorded twice
        sport = RUNALYZE_SPORT.get(r["sport"], "other")
        out.append({
            "id": "runalyze-" + r["start"], "start": t, "date": t.date(), "type": "runalyze_" + sport,
            "sport": sport, "name": "(Runalyze only)", "dur_s": r["dur_s"], "dist_m": r["dist_km"] * 1000,
            "speed_ms": r["dist_km"] * 1000 / r["dur_s"], "avg_hr": r.get("avg_hr"), "avg_power": None,
            "norm_power": None, "load": None, "aero_te": None, "anaero_te": None, "zones_s": [0] * 7,
            "has_zones": False, "vo2max": None, "parent_id": None, "elev_gain": 0, "estimated": True,
        })
    return out


def load_health(rdir):
    def rows(name):
        p = os.path.join(rdir, name)
        return list(csv.DictReader(open(p))) if os.path.exists(p) else []

    rhr = {r["date"]: float(r["heartRate"]) for r in rows("HealthHeartRateRest.csv") if r["heartRate"]}
    hrv = {}
    for r in rows("HealthHrv.csv"):
        if r["hrv"] and r["metric"] == "2":  # RMSSD ms
            hrv[r["date"]] = float(r["hrv"])
    sleep = {}
    for r in rows("HealthSleep.csv"):
        if r["duration"] and r.get("isNap") != "1":
            sleep[r["date"]] = float(r["duration"]) / 60
    return {"rhr": rhr, "hrv": hrv, "sleep_h": sleep}
