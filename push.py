"""Push a planner export to intervals.icu (which forwards planned workouts to Garmin Connect and Wahoo).

Usage
  python3 -I push.py PLAN.json                 dry run: summary, sample workouts, what would change
  python3 -I push.py PLAN.json --test --send   push only the next quality session, to check device sync
  python3 -I push.py PLAN.json --send          push the whole plan (re-running updates, never duplicates)
  python3 -I push.py PLAN.json --from 2027-01-04 --send   push the 7 days starting that date
  Every push touches at most 7 days, starting no earlier than tomorrow (default start), so it never
  programs far ahead and never changes today's or past sessions. Re-running is a no-op if nothing changed.
      Sessions you edited or deleted in intervals.icu since the last push are left alone; add
      --overwrite-edits to replace them with the plan.
  python3 -I push.py --zones out/data.json     compare intervals.icu thresholds with the data-derived ones
  python3 -I push.py --zones out/data.json --send   update them (Run: LTHR, max HR, threshold pace; Ride: LTHR, max HR, FTP)

Auth: set INTERVALS_API_KEY (intervals.icu → Settings → Developer Settings). The key is read from the
environment only; it is never printed or written to disk.
State: TRI_STATE/pushed.json records a fingerprint of each pushed session as intervals.icu
stored it. Sessions dropped from a re-generated plan are deleted (inside the 7-day window only);
sessions whose content changed on intervals.icu are treated as your manual edits and skipped.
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
    """uid -> {"sent": fp of what we sent, "stored": fp of what intervals.icu stored} or "deleted"."""
    if not os.path.exists(path):
        return {}
    st = json.load(open(path))
    if "events" in st:
        return {u: (v if isinstance(v, dict) or v == "deleted" else {"sent": None, "stored": v}) for u, v in st["events"].items()}
    return {u: {"sent": None, "stored": None} for u in st.get("uids", [])}  # oldest format: uids only


def remote_events(start, end):
    """Plan events currently on the intervals.icu calendar, keyed by uid."""
    found = api("GET", "/events", None, f"oldest={start}&newest={end}") or []
    return {e["uid"]: e for e in found if (e.get("uid") or "").startswith("triplan-")}


WINDOW_DAYS = 7  # never program more than a week at once


def window(start):
    """[first, last] dates a push may touch: from max(start, tomorrow) for WINDOW_DAYS days. Future only."""
    tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    first = max(start, tomorrow)
    last = (dt.date.fromisoformat(first) + dt.timedelta(days=WINDOW_DAYS - 1)).isoformat()
    return first, last


def push_plan(path, send, test, start, overwrite_edits):
    plan, events = load_plan(path)
    start, last = window(start)
    in_window = lambda day: start <= day <= last  # noqa: E731
    events = [e for e in events if in_window(e["start_date_local"][:10])]
    state_path = config.PUSHED_FILE
    legacy = os.path.join(os.path.dirname(os.path.abspath(path)), "pushed.json")
    if not os.path.exists(state_path) and os.path.exists(legacy):
        state_path = legacy   # older layout: pushed.json next to the plan export; moved on the next save
    state = load_state(state_path)
    if test:
        events = [next(e for e in events if e["category"] == "WORKOUT" and "-quality" in e["uid"])]
    uids = {e["uid"] for e in events}
    # only sessions on/after --from are candidates for deletion; earlier ones are left alone
    doomed = sorted(u for u in set(state) - uids if in_window(u.split("-", 1)[1][:10])) if not test else []

    print(f"Pushing {start} to {last} (max {WINDOW_DAYS} days, future only): {len(events)} sessions "
          f"({plan['plan'].get('style', '?')} taper)")
    summary(events)
    for e in [e for e in events if e["category"] == "WORKOUT"][:2]:
        print(f"\n--- {e['start_date_local'][:10]} {e['type']}: {e['name']}\n{e['description']}")

    # manual-edit protection: compare what's on intervals.icu now with what we pushed last time
    edited, removed, still_deleted, unchanged = [], [], [], set()
    have_key = bool(os.environ.get("INTERVALS_API_KEY"))
    if have_key and state:
        last = max([e["start_date_local"][:10] for e in events] + [u.split("-", 1)[1][:10] for u in state])
        remote = remote_events(start, last)
        for uid, rec in state.items():
            if not in_window(uid.split("-", 1)[1][:10]) or (test and uid not in uids):
                continue
            if rec == "deleted":
                if uid not in remote:
                    still_deleted.append(uid)
                continue
            if rec["stored"] is None:
                continue
            if uid not in remote:
                removed.append(uid)
            elif fingerprint(remote[uid]) != rec["stored"]:
                edited.append(uid)
        sent_fp = {e["uid"]: fingerprint(e) for e in events}
        unchanged = {u for u in uids if isinstance(state.get(u), dict) and state[u]["sent"] == sent_fp[u]
                     and u in remote and fingerprint(remote[u]) == state[u]["stored"]}
    elif state and not have_key:
        print("\n(Set INTERVALS_API_KEY to check for sessions you've edited in intervals.icu.)")
    protected = set() if overwrite_edits else set(edited) | set(removed) | set(still_deleted)
    for title, lst in (("Edited in intervals.icu since the last push", edited),
                       ("Deleted in intervals.icu since the last push", removed)):
        if lst:
            print(f"\n{title} ({len(lst)}):")
            for u in lst:
                print("  " + u.removeprefix("triplan-"))
    if still_deleted and not overwrite_edits:
        print(f"\n{len(still_deleted)} session(s) you deleted earlier stay deleted.")
    if protected:
        print("Your changes are kept. Use --overwrite-edits to replace them with the plan.")
    events = [e for e in events if e["uid"] not in protected and e["uid"] not in unchanged]
    doomed = [u for u in doomed if u not in protected]
    if unchanged:
        print(f"\n{len(unchanged)} session(s) unchanged since the last push: not re-sent.")
    if doomed:
        print(f"\nWill delete {len(doomed)} sessions from the previous push that are no longer in the plan.")
    if not send:
        print(f"\nDry run: nothing sent. Add --send to push {len(events)} events.")
        return

    created = api("POST", "/events/bulk", events, "upsertOnUid=true") or [] if events else []
    unparsed = [c["name"] for c in created if c.get("category") == "WORKOUT"
                and not ((c.get("workout_doc") or {}).get("steps"))]
    print(f"\nPushed {len(created)} events.")
    if unparsed:
        print(f"intervals.icu did not parse steps for {len(unparsed)}: {unparsed[:5]}. Open one in intervals.icu to see why.")
    if doomed:
        res = api("PUT", "/events/bulk-delete", [{"external_id": u} for u in doomed])
        print(f"Deleted {res.get('eventsDeleted') if res else '?'} superseded sessions.")
        for u in doomed:
            state.pop(u, None)
    sent = {e["uid"]: fingerprint(e) for e in events}
    for c in created:
        if c.get("uid"):
            state[c["uid"]] = {"sent": sent.get(c["uid"]), "stored": fingerprint(c)}
    if not overwrite_edits:
        for u in removed:
            state[u] = "deleted"  # you deleted it on purpose: don't recreate it on later pushes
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
    current = {}
    for sport in want:
        s = api("GET", f"/sport-settings/{sport}")
        current[sport] = s
        print(f"{sport}:")
        for k, v in want[sport].items():
            cur = s.get(k)
            note = ""
            if k == "threshold_pace":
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
    send, test, overwrite = "--send" in args, "--test" in args, "--overwrite-edits" in args
    args = [a for a in args if not a.startswith("--") or a == "--zones"]
    if args[:1] == ["--zones"] and len(args) == 2:
        sync_zones(args[1], send)
    elif len(args) == 1:
        push_plan(args[0], send, test, start, overwrite)
    else:
        sys.exit(__doc__)
