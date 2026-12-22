"""Pull new activities, FIT files and daily metrics from Garmin's Personal API into out/cache/garmin/.

Usage
  python3 -I sync.py [OUT_DIR] [--since YYYY-MM-DD]     (OUT_DIR defaults to TRI_DATA)
then rebuild as usual (main.py merges the cache with the exports):
  python3 -I main.py <garmin>/DI_CONNECT <runalyze> OUT_DIR

Incremental: starts 3 days before the newest activity already synced; on a first sync, 3 days before the end
of OUT_DIR/data.json or of the Garmin export (TRI_GARMIN_EXPORT), else 30 days ago. --since overrides.
Read-only against Garmin. If Garmin fails, what did arrive is kept, the exit code is non-zero, and the next sync
starts from the same day (or --since, if earlier).

Cache layout (OUT_DIR/cache/garmin/):
  activities.json  {activityId: activity in the Garmin export's summarizedActivities format}
  streams.json     {activityId: per-activity stream summary in the same shape as the Runalyze stream cache}
  wellness.json    {"rhr": {date: bpm}, "hrv": {date: ms}, "sleep_h": {date: h}, "vo2": {"run": {}, "bike": {}}}
  sync.json        {"last_ok": time of the last complete sync, "redo_from": date an unfinished sync started from, or null}
  fit/<id>.zip     original activity files as downloaded
"""
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fitfile  # noqa: E402
import garmin_api as g  # noqa: E402
import load  # noqa: E402
import config  # noqa: E402

STREAM_SPORT = {"running": "Running", "trail_running": "Running", "track_running": "Running", "treadmill_running": "Running",
                "cycling": "Cycling", "road_biking": "Cycling", "virtual_ride": "Cycling", "indoor_cycling": "Indoor cycling",
                "gravel_cycling": "Cycling", "lap_swimming": "Swimming", "open_water_swimming": "Swimming",
                "strength_training": "Strength training"}


def wallclock_ms(s):
    """'YYYY-MM-DD HH:MM:SS' local time → ms epoch treating local time as UTC (the export's convention)."""
    t = dt.datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc)
    return t.timestamp() * 1000


def to_export_format(a):
    """Garmin Personal API activity → the export's summarizedActivities record (units and names)."""
    def ms(x):
        return x * 1000 if x is not None else None
    rec = {
        "activityId": a["activityId"],
        "activityType": (a.get("activityType") or {}).get("typeKey"),
        "name": a.get("activityName"),
        "startTimeLocal": wallclock_ms(a["startTimeLocal"]),
        "startTimeGmt": wallclock_ms(a["startTimeGMT"]) if a.get("startTimeGMT") else None,
        "duration": ms(a.get("duration")),
        "movingDuration": ms(a.get("movingDuration")),
        "elapsedDuration": ms(a.get("elapsedDuration")),
        "distance": (a.get("distance") or 0) * 100,             # m → cm
        "avgSpeed": (a.get("averageSpeed") or 0) / 10,          # m/s → export unit (×10 = m/s)
        "avgHr": a.get("averageHR"),
        "maxHr": a.get("maxHR"),
        "avgPower": a.get("avgPower"),
        "normPower": a.get("normPower"),
        "activityTrainingLoad": a.get("activityTrainingLoad"),
        "aerobicTrainingEffect": a.get("aerobicTrainingEffect"),
        "anaerobicTrainingEffect": a.get("anaerobicTrainingEffect"),
        "vO2MaxValue": a.get("vO2MaxValue"),
        "elevationGain": (a.get("elevationGain") or 0) * 100,   # m → cm
        "parentId": a.get("parentId"),
        "parent": bool(a.get("parent") or a.get("isParent")),
        "source": "garmin-personal-api",
    }
    for z in range(1, 6):
        rec[f"hrTimeInZone_{z}"] = ms(a.get(f"hrTimeInZone_{z}"))
    return rec


def stream_record(api_act, decoded):
    """Decoded FIT → the per-activity record shape of the Runalyze stream cache (see load.py)."""
    st = decoded["stream"]
    t, hr, pw = st["t"], st["hr"], st["power"]
    start = dt.datetime.strptime(api_act["startTimeLocal"][:19], "%Y-%m-%d %H:%M:%S")
    rec = {"sport": STREAM_SPORT.get((api_act.get("activityType") or {}).get("typeKey"), "Other"),
           "date": start.date().isoformat(), "start": start.isoformat(),
           "dur_s": (t[-1] - t[0]) if len(t) > 1 else 0,
           "dist_km": (decoded["dist_m"] or 0) / 1000,
           "avg_hr": decoded["avg_hr"], "fit_load": decoded["load"], "source": "garmin-personal-api"}
    hrs = [h for h in hr if h]
    if hrs and len(t) > 1:
        clean, last = [], None
        for h in hr:
            last = h if h and 60 < h < 215 else last
            clean.append(last or 0)
        rec["hr_hist"] = load.hr_histogram(t, hr)
        rec["hr30s"] = load.best_window_avg(t, clean, 30)
        rec["hr20"] = load.best_window_avg(t, clean, 1200)
        rec["hr40"] = load.best_window_avg(t, clean, 2400)
    if rec["sport"] in ("Cycling", "Indoor cycling") and any(pw):
        p = [x or 0 for x in pw]
        rec["p5"] = load.best_window_avg(t, p, 300)
        rec["p20"] = load.best_window_avg(t, p, 1200)
        rec["p60"] = load.best_window_avg(t, p, 3600)
    return rec


def read_json(path, default):
    return json.load(open(path)) if os.path.exists(path) else default


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def default_since(cache_acts, out, garmin_export=None, today=None):
    """Where an incremental sync starts: 3 days before the newest synced activity; on a first sync, 3 days
    before the end of the data already built (data.json) or of the Garmin export; with neither, 30 days ago."""
    back = dt.timedelta(days=3)
    dates = [dt.datetime.fromtimestamp(a["startTimeLocal"] / 1000, dt.timezone.utc).date() for a in cache_acts.values()]
    if dates:
        return max(dates) - back
    data = os.path.join(out, "data.json")
    if os.path.exists(data):
        return dt.date.fromisoformat(json.load(open(data))["data_end"]) - back
    if garmin_export and os.path.isdir(garmin_export):
        acts, _ = load.load_garmin_activities(garmin_export)
        if acts:
            return acts[-1]["date"] - back
    return (today or dt.date.today()) - dt.timedelta(days=30)


def fit_path(cache, key):
    return os.path.join(cache, "fit", f"{key}.zip")


def activity_file(cache, key):
    if os.path.exists(fit_path(cache, key)):
        with open(fit_path(cache, key), "rb") as f:
            return f.read()
    return g.get(f"/download-service/files/activity/{key}", raw=True)


def keep_file(cache, key, raw):
    """Called once the file has decoded, so a damaged download is never cached."""
    tmp = fit_path(cache, key) + ".tmp"
    with open(tmp, "wb") as f:
        f.write(raw)
    os.replace(tmp, fit_path(cache, key))


def sync_activities(cache, since, until):
    """Saves what it has done even if it raises. `outage` is the first temporary failure of a file download."""
    acts_path, streams_path = os.path.join(cache, "activities.json"), os.path.join(cache, "streams.json")
    acts, streams = read_json(acts_path, {}), read_json(streams_path, {})
    os.makedirs(os.path.join(cache, "fit"), exist_ok=True)
    found, start = [], 0
    while True:
        page = g.get("/activitylist-service/activities/search/activities",
                     {"start": start, "limit": 100, "excludeChildren": "false",
                      "startDate": since.isoformat(), "endDate": until.isoformat()})
        if not page:
            break
        found.extend(page)
        if len(page) < 100:
            break
        start += 100
    new = unusable = 0
    outage = None
    try:
        for a in sorted(found, key=lambda x: x["startTimeLocal"]):
            key = str(a["activityId"])
            if key not in acts:
                new += 1
            acts[key] = to_export_format(a)
            if a.get("parent") or a.get("isParent") or key in streams:
                continue  # multisport parents: their legs carry the data
            kind = (a.get("activityType") or {}).get("typeKey")
            try:
                raw = activity_file(cache, key)
                decoded = fitfile.summary(raw)
                if decoded:
                    rec = stream_record(a, decoded)
                    if STREAM_SPORT.get(kind) == "Swimming":
                        rec["laps"] = fitfile.laps(raw)   # a CSS test's 400 and 200 are laps
                    streams[key] = rec
                keep_file(cache, key, raw)
            except Exception as e:  # one bad file, whatever is wrong with it, mustn't stop the others
                if getattr(e, "status", None) in (401, 403):
                    raise
                if getattr(e, "temporary", False):
                    outage = outage or e
                unusable += 1
                print(f"  could not use the file for {a['startTimeLocal'][:16]} {kind}: {e}")
    finally:
        write_json(acts_path, acts)
        write_json(streams_path, streams)
    return found, new, unusable, acts, streams, outage


def sync_wellness(cache, since, until):
    path = os.path.join(cache, "wellness.json")
    w = read_json(path, {"rhr": {}, "hrv": {}, "sleep_h": {}, "vo2": {"run": {}, "bike": {}}})
    d = since
    while d <= until:
        e = min(until, d + dt.timedelta(days=27))
        a, b = d.isoformat(), e.isoformat()
        for day in (g.get("/usersummary-service/v2/dailysummaries", {"startDate": a, "endDate": b}) or {}).get("data", []):
            v = (day.get("heartRate") or {}).get("restingValue")
            if v:
                w["rhr"][day["calendarDate"]] = v
        for h in (g.get(f"/hrv-service/hrv/daily/{a}/{b}") or {}).get("hrvSummaries", []):
            if h.get("lastNightAvg"):
                w["hrv"][h["calendarDate"]] = h["lastNightAvg"]
        for s in g.get("/sleep-service/sleep/dailySleepSummariesByDate", {"startDate": a, "endDate": b}) or []:
            if s.get("sleepTimeSeconds"):
                w["sleep_h"][s["calendarDate"]] = round(s["sleepTimeSeconds"] / 3600, 2)
        for m in g.get(f"/metrics-service/metrics/maxmet/daily/{a}/{b}") or []:
            for key, sport in (("generic", "run"), ("cycling", "bike")):
                x = m.get(key)
                if x and x.get("vo2MaxValue"):
                    w["vo2"][sport][x["calendarDate"]] = x["vo2MaxValue"]
        d = e + dt.timedelta(days=1)
    write_json(path, w)
    return w


def run(argv):
    """Raises GarminError if anything couldn't be fetched. sync.json's "redo_from" is set until a sync completes:
    it marks the data as stale, and the next sync starts there to pick up whatever is missing."""
    args = list(argv)
    since = None
    if "--since" in args:
        k = args.index("--since")
        since = dt.date.fromisoformat(args[k + 1])
        del args[k:k + 2]
    out = args[0] if args else config.DATA
    cache = os.path.join(out, "cache", "garmin")
    os.makedirs(cache, exist_ok=True)
    until = dt.date.today()
    since = since or default_since(read_json(os.path.join(cache, "activities.json"), {}), out, config.GARMIN_EXPORT)
    state_path = os.path.join(cache, "sync.json")
    state = read_json(state_path, {})
    if state.get("redo_from"):
        since = min(since, dt.date.fromisoformat(state["redo_from"]))
    write_json(state_path, {**state, "redo_from": since.isoformat()})
    print(f"Syncing Garmin {since} → {until} into {cache}")
    found, new, unusable, acts, streams, outage = sync_activities(cache, since, until)
    w = sync_wellness(cache, since, until)
    if outage:
        raise outage
    write_json(state_path, {"last_ok": dt.datetime.now().isoformat(timespec="seconds"), "redo_from": None})
    by_type = {}
    for a in found:
        t = (a.get("activityType") or {}).get("typeKey")
        by_type[t] = by_type.get(t, 0) + 1
    with_load = sum(1 for k, s in streams.items() if s.get("fit_load"))
    print(f"Activities in range: {len(found)} ({new} new) {by_type}")
    print(f"Cached: {len(acts)} activities, {len(streams)} with decoded files ({with_load} carry Garmin load)"
          + (f", {unusable} file(s) unusable" if unusable else ""))
    last = lambda d: max(d) if d else "-"  # noqa: E731
    print(f"Wellness to: resting HR {last(w['rhr'])}, HRV {last(w['hrv'])}, sleep {last(w['sleep_h'])}; "
          f"VO2max updates: run {len(w['vo2']['run'])}, bike {len(w['vo2']['bike'])}")


def main(argv):
    try:
        run(argv)
    except g.GarminError as e:
        sys.exit(str(e))
    print("Next: python3 -I main.py")


if __name__ == "__main__":
    main(sys.argv[1:])
