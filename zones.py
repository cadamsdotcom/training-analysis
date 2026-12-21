"""Estimate training thresholds from the data and build zones.

Max HR      3rd-highest best-30 s run HR in the last 18 months (drops single spikes).
Run LTHR    median of the 5 highest best-20-min run HRs in the last 18 months
            (Friel: LTHR ~ average HR over the last 20 min of a 30-min all-out effort).
Bike LTHR   same on rides, after dropping rides whose HR is implausible (above max HR, or a
            40-min average above run LTHR: optical sensors lock onto cadence on the bike).
FTP         95% of the median of the 3 best 20-min powers in the last 12 months, or the best
            60-min power if higher.
Run pace    Garmin's 10K race prediction (10K race pace ~ threshold pace for a 40-50 min 10K).
Easy pace   HR-to-pace fit on steady flat-ish runs in the last 6 months, at the Z2 HR bounds.
"""
import datetime as dt
import statistics as st

RUN_HR = [("Z1 Recovery", 0, 0.85), ("Z2 Aerobic", 0.85, 0.90), ("Z3 Tempo", 0.90, 0.95),
          ("Z4 Sub-threshold", 0.95, 1.00), ("Z5 Threshold+", 1.00, None)]          # Friel, run
BIKE_HR = [("Z1 Recovery", 0, 0.81), ("Z2 Aerobic", 0.81, 0.90), ("Z3 Tempo", 0.90, 0.94),
           ("Z4 Sub-threshold", 0.94, 1.00), ("Z5 Threshold+", 1.00, None)]        # Friel, bike
POWER = [("Z1 Active recovery", 0, 0.56), ("Z2 Endurance", 0.56, 0.76), ("Z3 Tempo", 0.76, 0.91),
         ("Z4 Threshold", 0.91, 1.06), ("Z5 VO2max", 1.06, 1.21), ("Z6 Anaerobic", 1.21, 1.51),
         ("Z7 Neuromuscular", 1.51, None)]                                         # Coggan
RUN_PACE = [("Z1 Recovery", 1.29, None), ("Z2 Aerobic", 1.14, 1.29), ("Z3 Tempo", 1.06, 1.14),
            ("Z4 Threshold", 0.99, 1.06), ("Z5 Faster than threshold", None, 0.99)]  # Friel, % of threshold pace time


def _recent(recs, end, days):
    lo = (end - dt.timedelta(days=days)).isoformat()
    return [r for r in recs if lo <= r["date"] <= end.isoformat()]


def _nth_highest(xs, n):
    xs = sorted(x for x in xs if x)
    return xs[-n] if len(xs) >= n else (xs[-1] if xs else None)


def _median_top(xs, n):
    xs = sorted(x for x in xs if x)[-n:]
    return st.median(xs) if xs else None


def ftp_at(streams, end, days=365):
    rides = _recent([r for r in streams if r.get("p20")], end, days)
    p20 = _median_top([r["p20"] for r in rides], 3)
    p60 = max([r["p60"] for r in rides if r.get("p60")], default=None)
    if p20 is None:
        return None
    return round(max(0.95 * p20, p60 or 0))


def run_threshold_pace_at(predictions, end):
    keys = [k for k in sorted(predictions) if k <= end.isoformat() and predictions[k].get("raceTime10K")]
    if not keys:
        return None, None
    k = keys[-1]
    return predictions[k]["raceTime10K"] / 10, k  # s/km


def at_peak(streams, predictions, week):
    pk = dt.date.fromisoformat(week)
    pace, _ = run_threshold_pace_at(predictions, pk)
    return {"week": week, "ftp": ftp_at(streams, pk, 180), "run_threshold_pace": round(pace) if pace else None}


def estimate(streams, acts, predictions, end):
    runs = [r for r in streams if r.get("sport") == "Running" and r.get("hr30s")]
    rides = [r for r in streams if r.get("sport") in ("Cycling", "Indoor cycling") and r.get("hr30s")]
    recent_runs = _recent(runs, end, 548)
    max_hr = _nth_highest([r["hr30s"] for r in recent_runs], 3)
    run_lthr = _median_top([r["hr20"] for r in recent_runs], 5)
    ok_rides = [r for r in _recent(rides, end, 548)
                if r["hr30s"] <= max_hr and (r.get("hr40") or 0) <= run_lthr]
    bike_lthr = _median_top([r["hr20"] for r in ok_rides], 5)
    bad_rides = [r for r in _recent(rides, end, 548) if r not in ok_rides]

    pace, pace_date = run_threshold_pace_at(predictions, end)
    out = {
        "as_of": end.isoformat(),
        "max_hr": round(max_hr) if max_hr else None,
        "run_lthr": round(run_lthr) if run_lthr else None,
        "bike_lthr": round(bike_lthr) if bike_lthr else None,
        "ftp": ftp_at(streams, end),
        "run_threshold_pace": round(pace) if pace else None,
        "run_threshold_pace_source": f"Garmin 10K prediction {pace_date}" if pace_date else None,
        "bike_hr_artifact_rides": len(bad_rides),
        "bike_rides_checked": len(_recent(rides, end, 548)),
    }
    # easy pace from the HR->pace relationship on recent steady runs
    since = end - dt.timedelta(days=182)
    pts = [(a["avg_hr"], a["speed_ms"]) for a in acts
           if a["sport"] == "run" and a["type"] == "running" and a["avg_hr"] and a["date"] >= since
           and 25 * 60 <= a["dur_s"] <= 100 * 60 and a["speed_ms"] > 2 and a.get("elev_gain", 0) < 120]
    if len(pts) >= 8 and out["run_lthr"]:
        mx = st.mean(p[0] for p in pts)
        my = st.mean(p[1] for p in pts)
        b = sum((x - mx) * (y - my) for x, y in pts) / sum((x - mx) ** 2 for x, _ in pts)
        a0 = my - b * mx
        lo_hr, hi_hr = round(0.85 * out["run_lthr"]), round(0.90 * out["run_lthr"]) - 1
        out["easy_run"] = {"n_runs": len(pts), "hr_lo": lo_hr, "hr_hi": hi_hr,
                           "pace_at_lo": round(1000 / (a0 + b * lo_hr)), "pace_at_hi": round(1000 / (a0 + b * hi_hr))}
    out["tables"] = tables(out)
    return out


def tables(z):
    t = {}
    if z["run_lthr"]:
        t["run_hr"] = {"title": f"Run heart rate (threshold {z['run_lthr']} bpm)", "unit": "bpm",
                       "rows": [{"zone": n, "lo": None if lo == 0 else round(lo * z["run_lthr"]),
                                 "hi": None if hi is None else round(hi * z["run_lthr"]) - 1} for n, lo, hi in RUN_HR]}
    if z["bike_lthr"]:
        t["bike_hr"] = {"title": f"Bike heart rate (threshold {z['bike_lthr']} bpm)", "unit": "bpm",
                        "rows": [{"zone": n, "lo": None if lo == 0 else round(lo * z["bike_lthr"]),
                                  "hi": None if hi is None else round(hi * z["bike_lthr"]) - 1} for n, lo, hi in BIKE_HR]}
    if z["ftp"]:
        t["power"] = {"title": f"Bike power (FTP {z['ftp']} W)", "unit": "W",
                      "rows": [{"zone": n, "lo": None if lo == 0 else round(lo * z["ftp"]),
                                "hi": None if hi is None else round(hi * z["ftp"]) - 1} for n, lo, hi in POWER]}
    if z["run_threshold_pace"]:
        p = z["run_threshold_pace"]
        t["run_pace"] = {"title": "Run pace (threshold " + f"{p // 60}:{p % 60:02d}/km)", "unit": "pace",
                         "rows": [{"zone": n, "slow": None if hi is None else round(hi * p),
                                   "fast": None if lo is None else round(lo * p)} for n, lo, hi in RUN_PACE]}
    return t


def intensity_split(rec, sport, z):
    """(low, mid, high) seconds from an HR histogram: Z1-2 / Z3-4 / Z5 of the sport's HR zones.
    Returns None when the HR trace looks like an artifact."""
    hist = rec.get("hr_hist")
    if not hist:
        return None
    lthr = z["run_lthr"] if sport == "run" else z["bike_lthr"]
    if not lthr:
        return None
    if (rec.get("hr30s") or 0) > z["max_hr"] + (3 if sport == "bike" else 8):
        return None
    if sport == "bike" and (rec.get("hr40") or 0) > z["run_lthr"]:
        return None
    lt1 = 0.90 * lthr  # top of Z2 in both Friel models used here
    lo = mid = hi = 0.0
    for bpm, sec in hist.items():
        b = int(bpm)
        if b < lt1:
            lo += sec
        elif b < lthr:
            mid += sec
        else:
            hi += sec
    return lo, mid, hi
