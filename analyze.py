"""Fitness components, composite index, training load, peak detection and driver analysis."""
import datetime as dt
import math
import statistics as st
from collections import defaultdict

SPORTS = ["swim", "bike", "run", "strength"]
BLOCK_WEEKS = 12


def monday(d):
    return d - dt.timedelta(days=d.weekday())


def daterange(a, b):
    d = a
    while d <= b:
        yield d
        d += dt.timedelta(days=1)


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def median(xs):
    xs = [x for x in xs if x is not None]
    return st.median(xs) if xs else None


# ---------------------------------------------------------------- training load

def daily_load(acts, start, end):
    load = defaultdict(float)
    for a in acts:
        load[a["date"]] += a["load"]
    days, ctl, atl, tsb = [], [], [], []
    c = a_ = 0.0
    for d in daterange(start, end):
        tsb.append(round(c - a_, 1))  # form going into the day
        c += (load[d] - c) / 42
        a_ += (load[d] - a_) / 7
        days.append(d)
        ctl.append(round(c, 1))
        atl.append(round(a_, 1))
    return {"days": days, "load": [round(load[d], 1) for d in days], "ctl": ctl, "atl": atl, "tsb": tsb}


# ---------------------------------------------------------------- weekly training features

def weekly_features(acts, health, weeks):
    idx = {w: i for i, w in enumerate(weeks)}
    rows = [{"week": w, **{f"{s}_h": 0.0 for s in SPORTS}, "other_h": 0.0, "load": 0.0,
             "swim_km": 0.0, "bike_km": 0.0, "run_km": 0.0, "sessions": 0, "strength_n": 0,
             "long_run_n": 0, "long_ride_n": 0, "max_run_min": 0.0, "max_ride_min": 0.0,
             "z_low": 0.0, "z_mid": 0.0, "z_high": 0.0, "hi_sessions": 0}
            for w in weeks]
    for a in acts:
        i = idx.get(monday(a["date"]))
        if i is None:
            continue
        r = rows[i]
        h = a["dur_s"] / 3600
        key = f"{a['sport']}_h" if a["sport"] in SPORTS else "other_h"
        r[key] += h
        r["load"] += a["load"]
        r["sessions"] += 1
        if a["sport"] in ("swim", "bike", "run"):
            r[f"{a['sport']}_km"] += a["dist_m"] / 1000
        if a["sport"] == "strength":
            r["strength_n"] += 1
        if a["sport"] == "run":
            r["max_run_min"] = max(r["max_run_min"], a["dur_s"] / 60)
            if a["dur_s"] >= 75 * 60:
                r["long_run_n"] += 1
        if a["sport"] == "bike":
            r["max_ride_min"] = max(r["max_ride_min"], a["dur_s"] / 60)
            if a["dur_s"] >= 150 * 60:
                r["long_ride_n"] += 1
        if a.get("zones3"):  # run/bike time in your own HR zones: Z1-2 / Z3-4 / Z5
            lo, mid, hi = a["zones3"]
            r["z_low"] += lo / 3600
            r["z_mid"] += mid / 3600
            r["z_high"] += hi / 3600
        if (a["anaero_te"] or 0) >= 2.0 or (a["aero_te"] or 0) >= 4.0:
            r["hi_sessions"] += 1
    for r in rows:
        r["total_h"] = sum(r[f"{s}_h"] for s in SPORTS) + r["other_h"]
        w = r["week"]
        days = [(w + dt.timedelta(days=k)).isoformat() for k in range(7)]
        r["rhr"] = mean([health["rhr"].get(d) for d in days])
        r["hrv"] = mean([health["hrv"].get(d) for d in days])
        r["sleep_h"] = mean([health["sleep_h"].get(d) for d in days])
    return rows


# ---------------------------------------------------------------- fitness components

def fitness_components(acts, vo2, bike_power, weeks):
    """Weekly fitness markers. All are trailing measures ending that week."""
    run_v = sorted(vo2.get("run", {}).items())
    bike_v = sorted(vo2.get("bike", {}).items())

    def last_value(series, day):
        v = None
        for d, x in series:
            if d <= day:
                v = x
            else:
                break
        return v

    runs = [(a["date"], a["speed_ms"] * 60 / a["avg_hr"]) for a in acts
            if a["sport"] == "run" and a["type"] == "running" and a["avg_hr"]
            and 20 * 60 <= a["dur_s"] <= 100 * 60 and 115 <= a["avg_hr"] <= 172 and a["speed_ms"] > 2.0]
    pool = [(a["date"], a["dur_s"] / (a["dist_m"] / 100)) for a in acts
            if a["type"] == "lap_swimming" and a["dist_m"] >= 1000 and a["dur_s"] > 0]
    ows = [(a["date"], a["dur_s"] / (a["dist_m"] / 100)) for a in acts
           if a["type"] == "open_water_swimming" and a["dist_m"] >= 1000 and a["dur_s"] > 0
           and not a["parent_id"]]
    rides = [(dt.date.fromisoformat(r["date"]), r["p20"]) for r in bike_power]

    out = []
    for w in weeks:
        end = w + dt.timedelta(days=6)

        def window(series, days):
            lo = end - dt.timedelta(days=days)
            return [v for d, v in series if lo < d <= end]

        ef = window(runs, 42)
        p20 = window(rides, 42)
        sp = window(pool, 56)
        so = window(ows, 42)
        out.append({
            "week": w,
            "run_vo2": last_value([(dt.date.fromisoformat(d), v) for d, v in run_v], end) if run_v else None,
            "bike_vo2": last_value([(dt.date.fromisoformat(d), v) for d, v in bike_v], end) if bike_v else None,
            "run_ef": round(median(ef), 4) if len(ef) >= 3 else None,
            "bike_p20": round(sum(sorted(p20)[-2:]) / len(sorted(p20)[-2:]), 1) if p20 else None,  # mean of top 2
            "swim_pace": round(sorted(sp)[len(sp) // 4], 1) if len(sp) >= 2 else None,  # faster quartile
            "ows_pace": round(median(so), 1) if len(so) >= 2 else None,
        })
    return out


COMPONENTS = [  # key, label, higher_is_better
    ("run_vo2", "Run VO2max", True),
    ("run_ef", "Run efficiency (m/min per bpm)", True),
    ("bike_p20", "Bike best 20-min power", True),
    ("swim_pace", "Pool swim pace", False),
]


def composite(comp):
    stats = {}
    for key, _, _ in COMPONENTS:
        vals = [r[key] for r in comp if r[key] is not None]
        if len(vals) > 5:
            stats[key] = (st.mean(vals), st.pstdev(vals) or 1)
    for r in comp:
        zs = {}
        for key, _, hib in COMPONENTS:
            if r[key] is not None and key in stats:
                m, s = stats[key]
                z = (r[key] - m) / s
                zs[key] = round(z if hib else -z, 2)
        r["z"] = zs
        r["index"] = round(sum(zs.values()) / len(zs), 2) if len(zs) >= 2 else None
    # 3-week centred smoothing for peak picking
    for i, r in enumerate(comp):
        vals = [comp[j]["index"] for j in range(max(0, i - 1), min(len(comp), i + 2)) if comp[j]["index"] is not None]
        r["index_s"] = round(sum(vals) / len(vals), 2) if vals and r["index"] is not None else None
    return stats


def pick_extremes(comp, n=4, sep_weeks=20, highest=True, min_start=BLOCK_WEEKS, ctl_by_week=None):
    """Top/bottom non-overlapping weeks by smoothed index. Peaks must also carry at least median CTL:
    sticky markers (Garmin VO2max moves in whole units) can stay high through a lay-off, and a
    race-fit peak needs endurance as well as a high ceiling."""
    ctl_floor = st.median(ctl_by_week) if (ctl_by_week and highest) else None
    cand = [(r["index_s"], i) for i, r in enumerate(comp) if r["index_s"] is not None and i >= min_start
            and (ctl_floor is None or ctl_by_week[i] >= ctl_floor)]
    cand.sort(reverse=highest)
    chosen = []
    for v, i in cand:
        if all(abs(i - j) >= sep_weeks for _, j in chosen):
            chosen.append((v, i))
        if len(chosen) == n:
            break
    return sorted(chosen, key=lambda t: t[1])


# ---------------------------------------------------------------- block analysis

BLOCK_METRICS = [  # key, label, unit, fmt
    ("total_h", "Weekly hours", "h", 1),
    ("swim_h", "Swim hours / wk", "h", 1),
    ("bike_h", "Bike hours / wk", "h", 1),
    ("run_h", "Run hours / wk", "h", 1),
    ("strength_n", "Strength sessions / wk", "", 1),
    ("load", "Training load / wk", "", 0),
    ("sessions", "Sessions / wk", "", 1),
    ("long_run_n", "Long runs (75 min+) / wk", "", 2),
    ("long_ride_n", "Long rides (2.5 h+) / wk", "", 2),
    ("max_run_min", "Longest run (avg of wks)", "min", 0),
    ("max_ride_min", "Longest ride (avg of wks)", "min", 0),
    ("hi_sessions", "Hard sessions / wk", "", 1),
    ("pct_low", "Run+bike time in HR Z1-2", "%", 0),
    ("pct_mid", "Run+bike time in HR Z3-4", "%", 0),
    ("pct_high", "Run+bike time at/above threshold HR", "%", 0),
    ("cv_hours", "Week-to-week variability (CV)", "%", 0),
    ("missed_weeks", "Weeks under half the block avg", "", 0),
    ("ctl_ramp", "Fitness (CTL) ramp / wk", "", 1),
    ("ctl_end", "CTL at end of block", "", 0),
    ("sleep_h", "Sleep / night", "h", 1),
    ("rhr", "Resting HR", "bpm", 0),
    ("hrv", "HRV (RMSSD)", "ms", 0),
]


def block_summary(feat, ctl_by_week, i_end, weeks=BLOCK_WEEKS):
    """Summarise the `weeks` weeks ending before week i_end (exclusive)."""
    lo = max(0, i_end - weeks)
    rows = feat[lo:i_end]
    if not rows:
        return None
    s = {}
    for key in ("total_h", "swim_h", "bike_h", "run_h", "strength_n", "load", "sessions", "long_run_n",
                "long_ride_n", "max_run_min", "max_ride_min", "hi_sessions"):
        s[key] = mean([r[key] for r in rows])
    for key in ("sleep_h", "rhr", "hrv"):
        s[key] = mean([r[key] for r in rows])
    zt = sum(r["z_low"] + r["z_mid"] + r["z_high"] for r in rows)
    if zt > 0:
        s["pct_low"] = 100 * sum(r["z_low"] for r in rows) / zt
        s["pct_mid"] = 100 * sum(r["z_mid"] for r in rows) / zt
        s["pct_high"] = 100 * sum(r["z_high"] for r in rows) / zt
    hrs = [r["total_h"] for r in rows]
    m = st.mean(hrs)
    s["cv_hours"] = 100 * st.pstdev(hrs) / m if m else None
    s["missed_weeks"] = sum(1 for h in hrs if h < 0.5 * m)
    s["ctl_end"] = ctl_by_week[i_end - 1] if i_end - 1 < len(ctl_by_week) else None
    s["ctl_ramp"] = (ctl_by_week[i_end - 1] - ctl_by_week[lo]) / max(1, i_end - 1 - lo)
    s["weekly_hours"] = [{s_: round(r[f"{s_}_h"], 2) for s_ in SPORTS + ["other"]} for r in rows]
    return s


def spearman(xs, ys):
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    n = len(pairs)
    if n < 10:
        return None, n

    def rank(v):
        order = sorted(range(len(v)), key=lambda k: v[k])
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r

    rx = rank([p[0] for p in pairs])
    ry = rank([p[1] for p in pairs])
    mx, my = st.mean(rx), st.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return (num / den if den else None), n


def driver_scan(feat, comp, ctl_by_week):
    """Association between 12-week block traits and the change in fitness index over that block."""
    keys = [k for k, *_ in BLOCK_METRICS if k not in ("ctl_end",)]
    xs = defaultdict(list)
    ys = []
    for i in range(BLOCK_WEEKS, len(comp)):
        a, b = comp[i - BLOCK_WEEKS]["index"], comp[i]["index"]
        if a is None or b is None:
            continue
        s = block_summary(feat, ctl_by_week, i)
        ys.append(b - a)
        for k in keys:
            xs[k].append(s.get(k))
    out = []
    for k in keys:
        r, n = spearman(xs[k], ys)
        if r is not None:
            out.append({"key": k, "r": round(r, 2), "n": n})
    out.sort(key=lambda d: -abs(d["r"]))
    return out


# ---------------------------------------------------------------- planning helpers

def load_per_hour(acts, since):
    out = {}
    for s in SPORTS:
        xs = [a["load"] / (a["dur_s"] / 3600) for a in acts
              if a["sport"] == s and a["date"] >= since and a["dur_s"] > 600 and a["load"]]
        out[s] = round(median(xs), 1) if xs else 0
    return out


def estimate_next_races(races, today):
    """Next likely date for each recurring venue: same weekday, stepped by 52 weeks."""
    last = {}
    for r in races:
        if r["kind"] in ("Olympic", "70.3", "Ironman", "Sprint"):
            last[(r["venue"], r["kind"])] = r
    out = []
    for (venue, kind), r in last.items():
        d = dt.date.fromisoformat(r["date"])
        if (today - d).days > 3 * 365:
            continue
        while d <= today:
            d += dt.timedelta(days=364)
        out.append({"venue": venue, "kind": kind, "date": d.isoformat(), "last": r["date"]})
    return sorted(out, key=lambda x: x["date"])


# ---------------------------------------------------------------- planner load model & taper history

def load_model(acts, since):
    """Load per hour = a + b * hard_fraction, fitted per sport on activities with your-zone HR data.
    hard_fraction = share of run/bike time above Z2 (Z3 and up). Swim/strength: a = median, b = 0."""
    out = {}
    for s in ("run", "bike"):
        pts = [((a["zones3"][1] + a["zones3"][2]) / sum(a["zones3"]), a["load"] / (a["dur_s"] / 3600))
               for a in acts if a["sport"] == s and a.get("zones3") and sum(a["zones3"]) > 0
               and a["dur_s"] >= 1200 and a["load"] and a["date"] >= since]
        if len(pts) >= 20:
            mx = st.mean(p[0] for p in pts)
            my = st.mean(p[1] for p in pts)
            b = sum((x - mx) * (y - my) for x, y in pts) / sum((x - mx) ** 2 for x, _ in pts)
            out[s] = {"a": round(my - b * mx, 1), "b": round(b, 1), "n": len(pts),
                      "typical_hard": round(st.median(p[0] for p in pts), 2)}
    lph = load_per_hour(acts, since)
    for s in ("swim", "bike", "run", "strength"):
        out.setdefault(s, {"a": lph.get(s, 0), "b": 0.0, "n": 0, "typical_hard": 0})
    return out


STANDARD_KM = {"Olympic": {"run": 10, "bike": 40, "swim": 1.5}, "70.3": {"run": 21.1, "bike": 90, "swim": 1.9},
               "Ironman": {"run": 42.2, "bike": 180, "swim": 3.8}}


def taper_history(race_blocks, daily, predictions, z_run_lthr, ftp_fn):
    """Per race: what the taper looked like and how the day went relative to fitness at the time.
    Taper: load in the race week and the week before, relative to the average of weeks -5..-3;
    days >= 150 load in the last 10 days ('hard days'); TSB. Outcome: run pace / Garmin prediction
    the day before (lower = better), run HR / threshold HR (higher = could drive the engine),
    bike power / FTP over the prior 90 days."""
    days, load, tsb = daily["days"], daily["load"], daily["tsb"]
    pred_key = {"Olympic": ("raceTime10K", 10), "70.3": ("raceTimeHalf", 21.0975)}
    rows = []
    for b in race_blocks:
        r = b["race"]
        if r["date"] not in days:
            continue
        i = days.index(r["date"])
        if i < 35:
            continue
        base = sum(load[i - 35:i - 14]) / 3
        legs = {l["sport"]: l for l in r["legs"]}
        std = STANDARD_KM.get(r["kind"])
        changed = bool(std) and ("swim" not in legs or abs(legs.get("run", {}).get("km", 0) - std["run"]) > 0.15 * std["run"])
        row = {"date": r["date"], "venue": r["venue"], "kind": r["kind"], "format_changed": changed,
               "tsb": tsb[i], "ctl": b["ctl"],
               "wk2": round(sum(load[i - 14:i - 7]) / base, 2) if base else None,
               "wk1": round(sum(load[i - 7:i]) / base, 2) if base else None,
               "hard_days10": sum(1 for x in load[i - 10:i] if x >= 150)}
        run, bike = legs.get("run"), legs.get("bike")
        pk = pred_key.get(r["kind"])
        if pk and run and run.get("pace") and not changed:
            ks = [k for k in sorted(predictions) if k < r["date"] and predictions[k].get(pk[0])]
            if ks:
                row["run_vs_pred"] = round(run["pace"] / (predictions[ks[-1]][pk[0]] / pk[1]), 3)
        if run and run.get("avg_hr") and z_run_lthr and not changed:
            row["run_hr_frac"] = round(run["avg_hr"] / z_run_lthr, 3)
        if bike and bike.get("avg_power"):
            ftp = ftp_fn(dt.date.fromisoformat(r["date"]) - dt.timedelta(days=1))
            row["bike_w"] = bike["avg_power"]
            row["bike_if"] = round(bike["avg_power"] / ftp, 3) if ftp else None
        rows.append(row)
    return rows


def taper_summary(rows):
    """Which taper conditions went with your better-executed races.
    Score each race (format unchanged, run data present) on run pace vs prediction (lower is better)
    and run HR vs threshold (higher is better), z-scored within race type; compare the top half
    with the rest."""
    scored = [r for r in rows if not r["format_changed"] and r.get("run_vs_pred") and r.get("run_hr_frac")]
    by_kind = {}
    for r in scored:
        by_kind.setdefault(r["kind"], []).append(r)
    for kind, rs in by_kind.items():
        if len(rs) < 2:
            for r in rs:
                r["score"] = None
            continue
        for key, sign in (("run_vs_pred", -1), ("run_hr_frac", 1)):
            m, s = st.mean(r[key] for r in rs), st.pstdev(r[key] for r in rs) or 1
            for r in rs:
                r.setdefault("_z", []).append(sign * (r[key] - m) / s)
        for r in rs:
            r["score"] = round(sum(r.pop("_z")) / 2, 2)
    scored = [r for r in scored if r.get("score") is not None]
    if len(scored) < 6:
        return None
    scored.sort(key=lambda r: -r["score"])
    top, rest = scored[: len(scored) // 2], scored[len(scored) // 2:]

    def summ(rs):
        return {"n": len(rs), "tsb_median": round(median([r["tsb"] for r in rs]), 1),
                "tsb_lo": round(min(r["tsb"] for r in rs)), "tsb_hi": round(max(r["tsb"] for r in rs)),
                "wk1_median": median([r["wk1"] for r in rs if r["wk1"] is not None]),
                "wk2_median": median([r["wk2"] for r in rs if r["wk2"] is not None]),
                "ctl_lo": round(min(r["ctl"] for r in rs)), "ctl_hi": round(max(r["ctl"] for r in rs)),
                "hard_days_median": median([r["hard_days10"] for r in rs])}
    return {"better": summ(top), "worse": summ(rest),
            "better_races": [f"{r['venue']} {r['date'][:4]}" for r in top],
            "worse_races": [f"{r['venue']} {r['date'][:4]}" for r in rest]}


def race_day_load(races, daily):
    """Median training load of a race day, by race type (used to project B races)."""
    idx = {d: i for i, d in enumerate(daily["days"])}
    by = {}
    for r in races:
        i = idx.get(dt.date.fromisoformat(r["date"]))
        if i is not None and r["kind"] in ("Sprint", "Olympic", "70.3", "Ironman"):
            by.setdefault(r["kind"], []).append(daily["load"][i])
    out = {k: round(median(v)) for k, v in by.items()}
    defaults = {"Sprint": 450, "Olympic": 650, "70.3": 800, "Ironman": 1000}
    return {k: out.get(k, v) for k, v in defaults.items()}


DOW = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def default_template(acts, block_end_week, weeks=BLOCK_WEEKS):
    """Weekly template from the best block: which days each sport happened, the long-ride / long-run
    days, strength days and run-off-the-bike days; then place one quality session per sport so hard
    days are spread out (no quality the day before a long session, avoid back-to-back hard days)."""
    end = dt.date.fromisoformat(block_end_week)
    start = end - dt.timedelta(weeks=weeks)
    blk = [a for a in acts if start <= a["date"] < end]
    freq = {s: [0] * 7 for s in SPORTS}   # days on which the sport happened (not files: rides get split)
    long_days = {"bike": [0] * 7, "run": [0] * 7}
    for sport, day in {(a["sport"], a["date"]) for a in blk if a["sport"] in freq}:
        freq[sport][day.weekday()] += 1
    for a in blk:
        if a["sport"] == "bike" and a["dur_s"] >= 150 * 60:
            long_days["bike"][a["date"].weekday()] += 1
        if a["sport"] == "run" and a["dur_s"] >= 70 * 60:
            long_days["run"][a["date"].weekday()] += 1
    # runs starting within 15 min of a ride ending = run off the bike
    rides = [a for a in blk if a["sport"] == "bike"]
    brick = [0] * 7
    for r in [a for a in blk if a["sport"] == "run"]:
        if any(0 <= (r["start"] - (b["start"] + dt.timedelta(seconds=b["dur_s"]))).total_seconds() <= 900 for b in rides):
            brick[r["date"].weekday()] += 1
    active = {s: [freq[s][d] >= 0.35 * weeks for d in range(7)] for s in SPORTS}
    tmpl = {s: [""] * 7 for s in SPORTS}
    long_ride = max(range(7), key=lambda d: (long_days["bike"][d], freq["bike"][d]))
    long_run = max([d for d in range(7) if d != long_ride] or range(7), key=lambda d: (long_days["run"][d], freq["run"][d]))
    tmpl["bike"][long_ride] = "long"
    tmpl["run"][long_run] = "long"
    brick_day = long_ride if sum(brick) < 2 else max(range(7), key=lambda d: brick[d])
    if brick_day != long_run:
        tmpl["run"][brick_day] = "brick"

    hard = [0.0] * 7  # stress already placed on each day (long sessions count)
    hard[long_ride] += 1
    hard[long_run] += 1

    def place(sport, weight):
        def score(d):
            nxt = (d + 1) % 7
            s = hard[(d - 1) % 7] + hard[nxt]                       # neighbouring hard days
            if tmpl["bike"][nxt] == "long" or tmpl["run"][nxt] == "long":
                s += 1.0                                            # day before a long session
            if not active[sport][d]:
                s += 1.5 if sport == "swim" else 0.5                # new day for this sport (pool days are usually fixed)
            s += 0.1 * abs(d - 2.5)                                 # mild preference for midweek
            return s
        cands = [d for d in range(7) if not tmpl[sport][d] and not (sport != "swim" and hard[d] >= 1)]
        if sport == "swim" and any(active["swim"][d] for d in cands):
            cands = [d for d in cands if active["swim"][d]]  # keep swims on your pool days
        if not cands:
            return None
        d = min(cands, key=score)
        tmpl[sport][d] = "quality"
        hard[d] += weight
        return d

    q = {"bike": place("bike", 1), "run": place("run", 1), "swim": place("swim", 0.5)}
    for s in ("swim", "bike", "run"):
        for d in range(7):
            if active[s][d] and not tmpl[s][d]:
                tmpl[s][d] = "easy"
    # no run the day after the long run: move that easy run to a day that doesn't make three running
    # days in a row, preferring a day that is already hard for another sport (keep easy days easy)
    moved = None
    after_long = (long_run + 1) % 7
    if tmpl["run"][after_long] == "easy":
        tmpl["run"][after_long] = ""

        def streak(d):
            runs = [bool(tmpl["run"][k % 7]) or k % 7 == d for k in range(d - 2, d + 3)]
            return max(sum(runs[i:i + 3]) for i in range(3))
        free = [d for d in range(7) if not tmpl["run"][d] and abs(((d - long_run + 3) % 7) - 3) > 1 and streak(d) < 3]
        if free:
            d = min(free, key=lambda d: (-(tmpl["bike"][d] == "quality" or tmpl["swim"][d] == "quality"), abs(d - 2.5)))
            tmpl["run"][d] = "easy"
            moved = (DOW[after_long], DOW[d])
        else:
            moved = (DOW[after_long], None)  # nowhere without three running days in a row: drop it
    swim_easy = [d for d in range(7) if tmpl["swim"][d] == "easy"]
    if swim_easy:
        tmpl["swim"][swim_easy[0]] = "technique"
    for d in range(7):
        if active["strength"][d] or (freq["strength"][d] >= 0.25 * weeks):
            tmpl["strength"][d] = "strength"
    evidence = {s: {DOW[d]: freq[s][d] for d in range(7) if freq[s][d]} for s in SPORTS}
    return {"template": tmpl, "block": f"{start.isoformat()} to {(end - dt.timedelta(days=1)).isoformat()}",
            "sessions_by_day": evidence, "long_ride_day": DOW[long_ride], "long_run_day": DOW[long_run],
            "brick_day": DOW[brick_day], "bricks_found": sum(brick),
            "quality_days": {s: DOW[d] for s, d in q.items() if d is not None},
            "moved_run": moved}
