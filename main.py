"""Rebuild data.json and report.html.

Usage: python3 -I main.py                      (paths from config: TRI_GARMIN_EXPORT, TRI_RUNALYZE_EXPORT, TRI_DATA, ...)
       python3 -I main.py <garmin_DI_CONNECT_dir> <runalyze_backup_dir> <out_dir> [--plan training-plan.json]

The plan file (TRI_STATE/training-plan.json, or --plan) and the race calendar fetched from intervals.icu
(TRI_STATE/races.json) are embedded in the report. The report is also copied to TRI_SITE if that differs."""
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analyze as an  # noqa: E402
import load  # noqa: E402
import report  # noqa: E402
import zones  # noqa: E402
import library  # noqa: E402
import config  # noqa: E402
import curated  # noqa: E402


def attach_streams(acts, streams, tolerance_min=10):
    """Link each run/ride to its Runalyze stream summary by start time."""
    import bisect
    sport_of = {"Running": "run", "Cycling": "bike", "Indoor cycling": "bike", "Swimming": "swim"}
    recs = sorted(((dt.datetime.fromisoformat(r["start"]), sport_of[r["sport"]], r) for r in streams
                   if r.get("start") and r.get("sport") in sport_of), key=lambda t: t[0])
    times = [t for t, _, _ in recs]
    tol = dt.timedelta(minutes=tolerance_min)
    for a in acts:
        if a["sport"] not in ("run", "bike", "swim"):
            continue
        i = bisect.bisect_left(times, a["start"] - tol)
        while i < len(recs) and recs[i][0] <= a["start"] + tol:
            if recs[i][1] == a["sport"]:
                a["stream"] = recs[i][2]
                break
            i += 1


def load_saved_plan(path):
    """training-plan.json saved from the report's planner, embedded so a regenerated report keeps your plan."""
    if not path or not os.path.exists(path):
        return None
    try:
        b = json.load(open(path))
    except ValueError:
        print(f"warning: {path} is not valid JSON; ignoring it")
        return None
    if b.get("format") != "training-analysis-plan":
        print(f"warning: {path} is not a planner file; ignoring it")
        return None
    print(f"embedded saved plan from {path} (saved {b.get('saved', '?')[:16]})")
    return b


def build(gdir, rdir, out, plan_path=None, races_path=None, site=None):
    sync_acts, sync_streams, sync_well = load.load_garmin_sync(out)  # from sync.py, if it has been run
    acts, raw = load.load_garmin_activities(gdir, sync_acts)
    export_ids = {x["activityId"] for x in raw if x.get("source") != "garmin-personal-api"}
    races = load.load_races(raw)
    vo2 = load.load_vo2max(gdir)
    for sport in ("run", "bike"):
        for d, v in (sync_well.get("vo2", {}).get(sport) or {}).items():
            vo2.setdefault(sport, {}).setdefault(d, v)
    preds = load.load_race_predictions(gdir)
    streams = load.load_runalyze_streams(rdir, os.path.join(out, "cache", "streams.json"))
    # file summaries for synced activities the exports don't already cover
    synced_new = {str(x["activityId"]) for x in sync_acts if x["activityId"] not in export_ids}
    streams += [r for k, r in sync_streams.items() if k in synced_new]
    health = load.load_health(rdir)
    for key in ("rhr", "hrv", "sleep_h"):
        for d, v in (sync_well.get(key) or {}).items():
            health[key].setdefault(d, v)
    extra = load.runalyze_only_activities(streams, acts)
    lph = an.load_per_hour(acts, acts[0]["date"])
    for a in extra:  # no device load for these: estimate from hours at the sport's median load/hour
        a["load"] = round(a["dur_s"] / 3600 * lph.get(a["sport"], lph["swim"]), 1)
    acts = sorted(acts + extra, key=lambda a: a["start"])
    races = sorted(races + load.assemble_races(acts, {r["date"] for r in races}), key=lambda r: r["date"])

    # thresholds/zones from the data, then per-activity intensity from Runalyze HR streams
    zs = zones.estimate(streams, acts, preds, acts[-1]["date"])
    attach_streams(acts, streams)
    for a in acts:
        a["zones3"] = zones.intensity_split(a["stream"], a["sport"], zs) if a.get("stream") and a["sport"] in ("run", "bike") else None
    zones.apply_tests(zs, acts, acts[-1]["date"])   # FTP / CSS from test sessions, when you've done them
    power = [r for r in streams if r.get("p20")]

    first, last = acts[0]["date"], acts[-1]["date"]
    # with synced daily metrics, run the curves to the latest day Garmin has data for (rest days count)
    well_days = [d for key in ("rhr", "hrv", "sleep_h") for d in (sync_well.get(key) or {})]
    if well_days:
        last = max(last, min(dt.date.fromisoformat(max(well_days)), dt.date.today()))
    weeks = []
    w = an.monday(first)
    while w <= last:
        weeks.append(w)
        w += dt.timedelta(days=7)

    tl = an.daily_load(acts, first, last)
    ctl_by_day = dict(zip(tl["days"], tl["ctl"]))
    ctl_by_week = [ctl_by_day.get(min(w + dt.timedelta(days=6), last), 0) for w in weeks]

    feat = an.weekly_features(acts, health, weeks)
    comp = an.fitness_components(acts, vo2, power, weeks)
    an.composite(comp)

    peaks = an.pick_extremes(comp, n=4, highest=True, ctl_by_week=ctl_by_week)
    lows = an.pick_extremes(comp, n=3, highest=False)
    baseline = {}
    blocks_all = [an.block_summary(feat, ctl_by_week, i) for i in range(an.BLOCK_WEEKS, len(weeks))]
    for key, *_ in an.BLOCK_METRICS:
        baseline[key] = an.mean([b.get(key) for b in blocks_all])

    def block(i, kind):
        s = an.block_summary(feat, ctl_by_week, i)
        start = comp[i - an.BLOCK_WEEKS]["index_s"] if i >= an.BLOCK_WEEKS else None
        rise = round(comp[i]["index_s"] - start, 2) if start is not None and comp[i]["index_s"] is not None else None
        return {"kind": kind, "week": weeks[i].isoformat(), "index": comp[i]["index_s"], "rise": rise,
                "z": comp[i]["z"], "summary": s}

    peak_blocks = [block(i, "peak") for _, i in peaks]
    best_week = max(peak_blocks, key=lambda p: p["index"])["week"]
    zs["at_best_peak"] = zones.at_peak(power, preds, best_week)
    low_blocks = [block(i, "low") for _, i in lows]

    # race-anchored blocks: what the 12 weeks before each Olympic / 70.3 looked like
    race_blocks = []
    widx = {w: i for i, w in enumerate(weeks)}
    for r in races:
        if r["kind"] not in ("Olympic", "70.3", "Ironman"):
            continue
        i = widx.get(an.monday(dt.date.fromisoformat(r["date"])))
        if i is None or i < an.BLOCK_WEEKS:
            continue
        s = an.block_summary(feat, ctl_by_week, i)
        d = dt.date.fromisoformat(r["date"])
        race_blocks.append({"race": r, "ctl": ctl_by_day.get(d), "tsb": tl["tsb"][tl["days"].index(d)],
                            "index": comp[i]["index_s"], "summary": s})

    drivers = an.driver_scan(feat, comp, ctl_by_week)

    # coach's workout library, re-expressed relative to your thresholds when each was written
    thr_cache = {}

    def thr_at(d):
        key = d.replace(day=1)
        if key not in thr_cache:
            thr_cache[key] = zones.estimate(streams, [a for a in acts if a["date"] <= d], preds, d)
        return thr_cache[key]
    lib = library.mark_eligible(library.load_library(gdir, thr_at, zs), config.LIBRARY_SINCE,
                                config.LIBRARY_SOURCE, config.RUN_SESSIONS) + curated.sessions(zs)
    today = last
    data = {
        "generated": dt.date.today().isoformat(),
        "data_end": last.isoformat(),
        "sports": an.SPORTS,
        "weeks": [w.isoformat() for w in weeks],
        "features": [{k: (round(v, 2) if isinstance(v, float) else v) for k, v in r.items() if k != "week"} for r in feat],
        "components": [{k: v for k, v in r.items() if k != "week"} for r in comp],
        "component_meta": [{"key": k, "label": l, "higher_is_better": h} for k, l, h in an.COMPONENTS],
        "daily": {"days": [d.isoformat() for d in tl["days"]], "ctl": tl["ctl"], "atl": tl["atl"], "tsb": tl["tsb"], "load": tl["load"]},
        "vo2": vo2,
        "predictions": preds,
        "races": races,
        "race_blocks": race_blocks,
        "peaks": peak_blocks,
        "lows": low_blocks,
        "baseline": baseline,
        "block_metrics": [{"key": k, "label": l, "unit": u, "dp": f} for k, l, u, f in an.BLOCK_METRICS],
        "drivers": drivers,
        "zones": zs,
        "library": lib,
        "taper_history": an.taper_history(race_blocks, {"days": [d.isoformat() for d in tl["days"]], "load": tl["load"], "tsb": tl["tsb"]},
                                          preds, zs["run_lthr"], lambda d: zones.ftp_at(power, d, 90)),
        "taper_summary": None,
        "plan": {
            "load_model": an.load_model(acts, today - dt.timedelta(days=730)),
            "race_day_load": an.race_day_load(races, tl),
            "default_template": an.default_template(acts, best_week),
            "load_per_hour": an.load_per_hour(acts, today - dt.timedelta(days=365)),
            "ctl": tl["ctl"][-1], "atl": tl["atl"][-1],
            "next_races": an.estimate_next_races(races, today),
            "start_week": an.monday(today + dt.timedelta(days=1)).isoformat(),  # the week after the last data day
        },
    }
    data["taper_summary"] = an.taper_summary(data["taper_history"])
    data["saved_plan"] = load_saved_plan(plan_path)
    since = (last - dt.timedelta(days=42)).isoformat()
    data["wellness_daily"] = {d: {"rhr": health["rhr"].get(d), "hrv": health["hrv"].get(d), "sleep_h": health["sleep_h"].get(d)}
                              for d in sorted(set(health["rhr"]) | set(health["hrv"]) | set(health["sleep_h"])) if d >= since}
    data["race_calendar"] = json.load(open(races_path)) if races_path and os.path.exists(races_path) else None
    data["garmin_stale"] = load.garmin_stale(out)
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "data.json"), "w") as f:
        json.dump(data, f, default=str)
    report.write(data, os.path.join(out, "report.html"))
    if site and os.path.abspath(site) != os.path.abspath(out):
        os.makedirs(site, exist_ok=True)
        import shutil
        tmp = os.path.join(site, ".report.html.tmp")
        shutil.copyfile(os.path.join(out, "report.html"), tmp)
        os.replace(tmp, os.path.join(site, "report.html"))
    return data, acts


def sanity(data, acts):
    from collections import Counter
    print("activities by year:", sorted(Counter(a["date"].year for a in acts).items()))
    print("synced from Garmin API (not in export):", sum(1 for a in acts if a.get("synced")))
    print("runalyze-only merged:", sum(1 for a in acts if a.get("estimated")))
    print("with Garmin HR zones:", sum(a["has_zones"] for a in acts), "/", len(acts))
    print("data end:", data["data_end"], " CTL now:", data["plan"]["ctl"], " ATL:", data["plan"]["atl"])
    print("load/hour:", data["plan"]["load_per_hour"])
    print("peaks:", [(p["week"], p["index"], p["z"]) for p in data["peaks"]])
    print("lows:", [(p["week"], p["index"]) for p in data["lows"]])
    print("top drivers:", data["drivers"][:8])
    z = {k: v for k, v in data["zones"].items() if k != "tables"}
    print("zones:", z)
    print("activities with stream intensity:", sum(1 for a in acts if a.get("zones3")), "of", sum(1 for a in acts if a["sport"] in ("run", "bike")))
    print("races:", [(r["date"], r["venue"], r["kind"], r["source"]) for r in data["races"] if r["source"] != "Multisport"])
    from collections import Counter
    print("library:", len(data["library"]), sorted(Counter((w["sport"], w["kind"]) for w in data["library"]).items()))
    print("next races:", data["plan"]["next_races"])


def main(argv):
    args = list(argv)
    plan_path = config.PLAN_FILE
    if not os.path.exists(plan_path) and os.path.exists(os.path.join(config.HERE, "training-plan.json")):
        plan_path = os.path.join(config.HERE, "training-plan.json")   # older layout
    if "--plan" in args:
        k = args.index("--plan")
        plan_path = args[k + 1] if k + 1 < len(args) else sys.exit("--plan needs a path")
        del args[k:k + 2]
    if args and len(args) != 3:
        sys.exit(__doc__)
    gdir, rdir, out = args if args else (config.GARMIN_EXPORT, config.RUNALYZE_EXPORT, config.DATA)
    if not gdir or not rdir:
        sys.exit("Set TRI_GARMIN_EXPORT and TRI_RUNALYZE_EXPORT (in .env) or pass the paths.\n\n" + __doc__)
    site = None if args else config.SITE
    d, a = build(gdir, rdir, out, plan_path=plan_path, races_path=config.RACES_FILE, site=site)
    sanity(d, a)
    print("wrote", os.path.join(out, "report.html") + (f" and {site}/report.html" if site and site != out else ""))
    return d


if __name__ == "__main__":
    main(sys.argv[1:])
