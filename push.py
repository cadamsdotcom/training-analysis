"""Push a planner export to intervals.icu (which forwards planned workouts to Garmin Connect and Wahoo).

Usage
  python3 -I push.py PLAN.json                 dry run: summary, sample workouts, what would change
  python3 -I push.py PLAN.json --test --send   push only the next quality session, to check device sync
  python3 -I push.py PLAN.json --send          push the whole plan (re-running updates, never duplicates)
  python3 -I push.py PLAN.json --from 2027-01-04 --send   push the 7 days starting that date
  python3 -I push.py PLAN.json --days 3 --send             push only the next 3 days
  Every push touches at most 7 days, starting no earlier than tomorrow (default start), so it never
  programs far ahead and never changes today's or past sessions. Re-running is a no-op if nothing changed.
  Workouts in intervals.icu are output only: inside the window, hand edits are replaced and hand deletions
  recreated. To change a session, change the plan (swap it, or edit and lock the week).
  python3 -I push.py --zones out/data.json     compare intervals.icu thresholds with the data-derived ones
  python3 -I push.py --zones out/data.json --send   update them (Run: LTHR, max HR, threshold pace; Ride: LTHR, max HR, FTP;
                                                    Swim: threshold pace from your CSS test)

Auth: set INTERVALS_API_KEY (intervals.icu → Settings → Developer Settings). The key is read from the
environment only; it is never printed or written to disk.
Sessions are matched by external_id (intervals.icu assigns its own uid). TRI_STATE/pushed.json records what
was sent and how intervals.icu stored it, so unchanged sessions are skipped. Sessions dropped from a
re-generated plan, and duplicates, are deleted (inside the window only).
"""
import base64
import hashlib
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BASE = "https://intervals.icu/api/v1/athlete/0"


from envfile import load_dotenv  # noqa: E402
import config  # noqa: E402

load_dotenv()


def api(method, path, body=None, query=""):
    key = os.environ.get("INTERVALS_API_KEY")
    if not key:
        sys.exit("Set INTERVALS_API_KEY in .env next to push.py, or in the environment "
                 "(intervals.icu → Settings → Developer Settings).")
    req = urllib.request.Request(BASE + path + (("?" + query) if query else ""), method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Authorization", "Basic " + base64.b64encode(f"API_KEY:{key}".encode()).decode())
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    # Cloudflare in front of intervals.icu rejects Python's default "Python-urllib" agent (error 1010)
    req.add_header("User-Agent", "training-analysis-push/1.0")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        sys.exit(f"intervals.icu {method} {path} failed: HTTP {e.code} {e.read()[:400].decode(errors='replace')}")


def load_plan(path):
    plan = json.load(open(path))
    return plan, plan["events"]


def summary(events):
    by_week = {}
    for e in events:
        d = dt.date.fromisoformat(e["start_date_local"][:10])
        wk = (d - dt.timedelta(days=d.weekday())).isoformat()
        w = by_week.setdefault(wk, {"n": 0, "h": 0.0, "races": []})
        if e["category"] == "WORKOUT":
            w["n"] += 1
            w["h"] += (e.get("moving_time") or 0) / 3600
        else:
            w["races"].append(e["name"])
    for wk, w in sorted(by_week.items()):
        print(f"  {wk}  {w['n']:2} sessions  {w['h']:4.1f} h  {' / '.join(w['races'])}")


def fingerprint(e):
    """Content of an event as intervals.icu stores it. Timestamps are deliberately not used:
    intervals.icu touches 'updated' itself when it syncs to Garmin / Wahoo."""
    key = json.dumps([e.get("name"), (e.get("start_date_local") or "")[:10], (e.get("description") or "").strip(),
                      e.get("moving_time"), e.get("category")], ensure_ascii=False)
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def load_state(path):
    """uid -> {"sent": fp of what we sent, "stored": fp of what intervals.icu stored}. Older formats are read too."""
    if not os.path.exists(path):
        return {}
    st = json.load(open(path))
    # keys are our external_ids; anything else (e.g. intervals.icu's own uids saved by an older version) is dropped
    if "events" in st:
        return {u: (v if isinstance(v, dict) else {"sent": None, "stored": None}) for u, v in st["events"].items()
                if u.startswith("triplan-")}
    return {u: {"sent": None, "stored": None} for u in st.get("uids", []) if u.startswith("triplan-")}


def remote_events(start, end):
    """Our events on the intervals.icu calendar, grouped by external_id (intervals.icu assigns its own uid,
    so external_id is the stable key). A list per key, because earlier pushes may have left duplicates."""
    found = api("GET", "/events", None, f"oldest={start}&newest={end}") or []
    out = {}
    for e in sorted(found, key=lambda e: e.get("id") or 0):
        ext = e.get("external_id") or ""
        if ext.startswith("triplan-"):
            out.setdefault(ext, []).append(e)
    return out


WINDOW_DAYS = 7  # never program more than a week at once


def window(start, days=WINDOW_DAYS):
    """[first, last] dates a push may touch: from max(start, tomorrow) for 1..7 days. Future only."""
    days = max(1, min(WINDOW_DAYS, int(days)))
    tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    first = max(start, tomorrow)
    last = (dt.date.fromisoformat(first) + dt.timedelta(days=days - 1)).isoformat()
    return first, last


def push_plan(path, send, test, start, days=WINDOW_DAYS):
    """Make intervals.icu's planned workouts in the window match the plan. Workouts there are output only:
    sessions are matched by external_id; a changed one is updated in place, a missing one created, an
    unchanged one skipped, duplicates and sessions no longer planned are deleted. Nothing outside the window
    (or today/past) is touched."""
    plan, events = load_plan(path)
    first, last = window(start, days)
    in_window = lambda day: first <= day <= last  # noqa: E731
    events = [e for e in events if in_window(e["start_date_local"][:10])]
    state_path = config.PUSHED_FILE
    legacy = os.path.join(os.path.dirname(os.path.abspath(path)), "pushed.json")
    if not os.path.exists(state_path) and os.path.exists(legacy):
        state_path = legacy   # older layout: pushed.json next to the plan export
    state = load_state(state_path)
    if test:
        events = [next(e for e in events if e["category"] == "WORKOUT" and "-quality" in e["external_id"])]
    for e in events:
        e.pop("uid", None)   # intervals.icu ignores it; external_id is the key
    planned = {e["external_id"]: e for e in events}

    print(f"Pushing {first} to {last} ({days} day max, future only): {len(events)} sessions "
          f"({plan['plan'].get('style', '?')} taper)")
    summary(events)
    for e in [e for e in events if e["category"] == "WORKOUT"][:2]:
        print(f"\n--- {e['start_date_local'][:10]} {e['type']}: {e['name']}\n{e['description']}")

    remote = remote_events(first, last) if os.environ.get("INTERVALS_API_KEY") else {}
    create, update, unchanged, delete_ids = [], [], [], []
    for ext, e in planned.items():
        have = remote.get(ext, [])
        if not have:
            create.append(e)
            continue
        keep, extra = have[0], have[1:]
        delete_ids += [x["id"] for x in extra]                       # duplicates from earlier pushes
        st = state.get(ext, {})
        if st.get("sent") == fingerprint(e) and st.get("stored") == fingerprint(keep):
            unchanged.append(ext)
        else:
            update.append((keep["id"], e))                           # changed in the plan or by hand
    if not test:
        for ext, have in remote.items():
            if ext not in planned and in_window(ext.split("-", 1)[1][:10]):
                delete_ids += [x["id"] for x in have]               # no longer planned
    print(f"\n{len(create)} to create, {len(update)} to update, {len(unchanged)} unchanged, {len(delete_ids)} to delete.")
    if not send:
        print("Dry run: nothing sent. Add --send to push.")
        return

    created = (api("POST", "/events/bulk", create) or []) if create else []
    updated = [api("PUT", f"/events/{eid}", e) for eid, e in update]
    stored = [x for x in created + updated if x]
    unparsed = [c["name"] for c in stored if c.get("category") == "WORKOUT" and not ((c.get("workout_doc") or {}).get("steps"))]
    print(f"\nCreated {len(created)}, updated {len(updated)} events.")
    if unparsed:
        print(f"intervals.icu did not parse steps for {len(unparsed)}: {unparsed[:5]}. Open one in intervals.icu to see why.")
    if delete_ids:
        res = api("PUT", "/events/bulk-delete", [{"id": i} for i in delete_ids])
        print(f"Deleted {res.get('eventsDeleted') if res else '?'} event(s) (duplicates or no longer planned).")
    for ext in list(state):
        if in_window(ext.split("-", 1)[1][:10]) and ext not in planned and not test:
            state.pop(ext)
    for x in stored:
        ext = x.get("external_id")
        if ext in planned:
            state[ext] = {"sent": fingerprint(planned[ext]), "stored": fingerprint(x)}
    os.makedirs(config.STATE, exist_ok=True)
    tmp = config.PUSHED_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"pushed": dt.datetime.now().isoformat(timespec="seconds"), "events": state}, f, indent=1)
    os.replace(tmp, config.PUSHED_FILE)
    print("Check intervals.icu → Settings → Connections: Garmin and Wahoo need 'Upload planned workouts' ticked.")


def sync_zones(data_path, send):
    z = json.load(open(data_path))["zones"]
    want = {
        "Run": {"lthr": z["run_lthr"], "max_hr": z["max_hr"],
                "threshold_pace": round(1000 / z["run_threshold_pace"], 3) if z.get("run_threshold_pace") else None},
        "Ride": {"lthr": z["bike_lthr"], "max_hr": z["max_hr"], "ftp": z["ftp"]},
    }
    if z.get("swim_css"):   # from a CSS test: swim threshold pace in m/s
        want["Swim"] = {"threshold_pace": round(100 / z["swim_css"], 3)}
    for sport in list(want):
        try:
            s = api("GET", f"/sport-settings/{sport}")
        except SystemExit as e:
            print(f"{sport}: no sport settings in intervals.icu ({e}); skipped")
            want.pop(sport)
            continue
        print(f"{sport}:")
        for k, v in want[sport].items():
            cur = s.get(k)
            note = ""
            if k == "threshold_pace" and sport == "Swim":
                note = f"  (m/s; {100 / v // 60:.0f}:{100 / v % 60:02.0f}/100m)" if v else ""
                if cur and cur > 5:
                    note += "  ! current value doesn't look like m/s; not changing it"
                    want[sport][k] = None
            elif k == "threshold_pace":
                note = f"  (m/s; {1000 / v // 60:.0f}:{1000 / v % 60:02.0f}/km)" if v else ""
                if cur and cur > 20:
                    note += "  ! current value doesn't look like m/s; not changing it"
                    want[sport][k] = None
            print(f"  {k:15} intervals.icu {cur!s:>8}   data {v!s:>8}{note}")
    if not send:
        print("\nDry run: nothing changed. Add --send to update.")
        return
    for sport, vals in want.items():
        body = {k: v for k, v in vals.items() if v is not None}
        api("PUT", f"/sport-settings/{sport}", body, "recalcHrZones=true")
    print("\nUpdated. HR zones were recalculated from the new LTHR.")


def take(args, flag):
    """Remove `flag VALUE` from args and return VALUE (or None)."""
    if flag in args:
        k = args.index(flag)
        if k + 1 >= len(args):
            sys.exit(f"{flag} needs a value")
        val = args[k + 1]
        del args[k:k + 2]
        return val
    return None


if __name__ == "__main__":
    args = sys.argv[1:]
    start = take(args, "--from") or (dt.date.today() + dt.timedelta(days=1)).isoformat()
    try:
        dt.date.fromisoformat(start)
    except ValueError:
        sys.exit("--from must be YYYY-MM-DD")
    days = int(take(args, "--days") or WINDOW_DAYS)
    send, test = "--send" in args, "--test" in args
    args = [a for a in args if not a.startswith("--") or a == "--zones"]
    if args[:1] == ["--zones"] and len(args) == 2:
        sync_zones(args[1], send)
    elif len(args) == 1:
        push_plan(args[0], send, test, start, days)
    else:
        sys.exit(__doc__)
