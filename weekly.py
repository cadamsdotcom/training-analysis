"""Daily refresh and weekly reassessment (run by the Pi's timers; works on any machine).

  python3 -I weekly.py --refresh            sync Garmin, fetch races, rebuild the report          (daily)
  python3 -I weekly.py --weekly [--dry-run] refresh, then refill the plan from next Monday, update zones,
                                            propose judgement calls, push 7 days, write the summary,
                                            notify                                                  (weekly)
  python3 -I weekly.py --replan [--days N] [--fresh] [--dry-run]
                                            redo the plan from tomorrow and push N (1-7) days; --fresh also
                                            unlocks weeks and clears workout swaps from tomorrow
  python3 -I weekly.py --replan-request     handle a replan requested on the site (once per request)
  python3 -I weekly.py --apply-approvals    apply proposals approved on the site / in the notification

--refresh also replans from tomorrow when the race calendar changed in intervals.icu (added, removed, moved,
or priority/distance changed; renames don't count). Locked weeks whose role changed are unlocked.

If Garmin is temporarily unavailable, every mode carries on with the data already synced; the report and the
summaries say so, and --weekly makes no suggestions (missing activities would look like missed training).

Exit codes: 0 ok · 2 race calendar problem (nothing changed or pushed; alert sent) · 1 other failure
(including a missing or rejected Garmin key).
A file named PAUSE in TRI_STATE stops all pushing (the plan and report still update).
Notifications: NTFY_URL (ntfy topic URL); links use TRI_PUBLIC_URL (e.g. https://tri.example.com).
"""
import datetime as dt
import html
import json
import os
import statistics as st
import subprocess
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402
import garmin_api  # noqa: E402
import main as rebuild  # noqa: E402
import push  # noqa: E402
import races  # noqa: E402
import sync  # noqa: E402

PUBLIC = os.environ.get("TRI_PUBLIC_URL", "").rstrip("/")
ZONES_PUSHED = os.path.join(config.STATE, "zones-pushed.json")


# ---------------------------------------------------------------- small helpers
def read_json(path, default):
    return json.load(open(path)) if os.path.exists(path) else default


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def next_monday(today=None):
    today = today or dt.date.today()
    return today + dt.timedelta(days=7 - today.weekday())


def notify(title, message, priority="default", actions=None):
    url = os.environ.get("NTFY_URL")
    print(f"[notify] {title}: {message}")
    if not url:
        return
    headers = {"Title": title.encode("utf-8"), "Priority": priority, "Tags": "runner"}
    if actions:
        headers["Actions"] = "; ".join(actions).encode("utf-8")
    req = urllib.request.Request(url, data=message.encode("utf-8"), headers=headers, method="POST")
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except OSError as e:
        print(f"[notify] failed: {e}", file=sys.stderr)


def paused():
    return os.path.exists(config.PAUSE_FILE)


# ---------------------------------------------------------------- refresh
def refresh():
    config.ensure_dirs()
    try:
        sync.run([config.DATA])
    except garmin_api.GarminError as e:
        if not e.temporary:
            sys.exit(str(e))
        print(f"Garmin unavailable, using the data already synced. {e}", file=sys.stderr)
    cache, problems, changes = races.fetch()
    data = rebuild.main([])
    return data, cache, problems, changes


def stale_note(data):
    """What to tell you when the last Garmin sync was incomplete, or None."""
    if not data.get("garmin_stale"):
        return None
    return f"{data['garmin_stale']} The plan assumes you did what was planned after {data['data_end']}."


def race_alert(problems):
    notify("Race calendar needs a fix", races.alert_text(problems), priority="high")


# ---------------------------------------------------------------- reassessment rules
def proposals_for(data, plan_before, monday):
    """Judgement calls that need your approval, plus flags (information only)."""
    props, flags = [], []
    days = sorted(data.get("wellness_daily", {}).items())
    recent, base = days[-5:], days[-33:-5]
    hrv_b = [v["hrv"] for _, v in base if v.get("hrv")]
    rhr_b = [v["rhr"] for _, v in base if v.get("rhr")]
    if len(hrv_b) >= 14 and len(rhr_b) >= 14:
        hrv_lo = st.mean(hrv_b) - st.pstdev(hrv_b)
        rhr_hi = st.mean(rhr_b) + 3
        bad = [d for d, v in recent if v.get("hrv") and v.get("rhr") and v["hrv"] < hrv_lo and v["rhr"] >= rhr_hi]
        if len(bad) >= 3:
            props.append({"id": f"recovery-{monday}", "kind": "recovery", "week": monday.isoformat(),
                          "text": f"HRV below your usual range and resting HR up 3+ bpm on {len(bad)} of the last 5 days. "
                                  f"Make next week a recovery week (about 70% of planned hours, mostly easy)?"})
    this_week = (monday - dt.timedelta(days=7)).isoformat()
    planned = next((w for w in (plan_before or {}).get("plan", {}).get("weeks", []) if w.get("week") == this_week), None)
    done = next((f for w, f in zip(data["weeks"], data["features"]) if w == this_week), None)
    if planned and done:
        ph = planned["swim"] + planned["bike"] + planned["run"] + planned["strength"] * 0.75
        if ph > 1 and done["total_h"] < 0.6 * ph:
            props.append({"id": f"repeat-{monday}", "kind": "repeat", "week": monday.isoformat(), "prev": planned,
                          "text": f"You did {done['total_h']:.1f} h of the {ph:.1f} h planned this week. "
                                  f"Repeat this week's load next week instead of progressing?"})
        zt = done["z_low"] + done["z_mid"] + done["z_high"]
        if zt > 1 and planned.get("hard") is not None:
            pct = 100 * (done["z_mid"] + done["z_high"]) / zt
            if pct > planned["hard"] + 15:
                flags.append(f"{pct:.0f}% of run/bike time was above Z2 this week (planned {planned['hard']}%). "
                             f"Keep easy sessions in Z2.")
    return props, flags


def apply_proposal(bundle, prop):
    weeks = bundle["plan"]["weeks"]
    w = next((x for x in weeks if x["week"] == prop["week"]), None)
    if not w:
        return False
    if prop["kind"] == "recovery":
        for k in ("swim", "bike", "run"):
            w[k] = round(w[k] * 0.7 * 4) / 4
        w["strength"] = min(w["strength"], 1)
        w["hard"] = round(w["hard"] / 2)
    elif prop["kind"] == "repeat":
        for k in ("swim", "bike", "run", "strength", "hard"):
            w[k] = prop["prev"][k]
    w["locked"] = True
    bundle["plan"].setdefault("log", []).append({"at": dt.datetime.now().isoformat(timespec="seconds"),
                                                 "action": f"applied {prop['kind']}", "week": prop["week"]})
    bundle["plan"]["modified"] = dt.datetime.now(dt.timezone.utc).isoformat()
    return True


# ---------------------------------------------------------------- planner + push
def run_planner(start, write_plan, prev_races=False, fresh_from=None):
    export = os.path.join(config.DATA, "export.json")
    summary = os.path.join(config.DATA, "summary.json")
    cmd = ["node", os.path.join(HERE, "plan_cli.mjs"), "--data", os.path.join(config.DATA, "data.json"),
           "--plan", config.PLAN_FILE, "--races", config.RACES_FILE, "--from", start.isoformat(),
           "--export", export, "--summary", summary] + (["--write-plan"] if write_plan else []) \
        + (["--prev-races", config.RACES_FILE] if prev_races else []) \
        + (["--fresh-from", fresh_from.isoformat()] if fresh_from else [])
    subprocess.run(cmd, check=True)
    return export, json.load(open(summary))


def zones_changed(data):
    z = {k: data["zones"].get(k) for k in ("run_lthr", "bike_lthr", "max_hr", "ftp", "run_threshold_pace", "swim_css")}
    return z, read_json(ZONES_PUSHED, None) != z


# ---------------------------------------------------------------- summary page
def write_summary(day, s, props, flags, pushed, notes):
    def esc(x):
        return html.escape(str(x))
    rows = "".join(f"<tr><td>{esc(x['date'])}</td><td>{esc(x['sport'])}</td><td>{esc(x['name'])}</td><td>{x['minutes']} min</td></tr>" for x in s["next_week"])
    racel = "".join(f"<li>{esc(r['priority'])} · {esc(r['date'])} · {esc(r['name'])}: "
                    + (f"TSB {r['morning']['tsb']:+.0f}, CTL {r['morning']['ctl']:.0f}" if r.get("morning") else "–")
                    + (f" (target {r['band'][0]} to {r['band'][1]})" if r.get("band") else "") + "</li>" for r in s["races"])
    propl = "".join(f"<li data-id='{esc(p['id'])}'>{esc(p['text'])} <b>{esc(p.get('status', 'pending'))}</b>"
                    + ("" if p.get("status", "pending") != "pending" else
                       f" <button onclick=\"act('{esc(p['id'])}','approve')\">Approve</button> <button onclick=\"act('{esc(p['id'])}','dismiss')\">Dismiss</button>")
                    + "</li>" for p in props)
    page = f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Week of {esc(s['from'])}</title>
<style>body{{font:15px/1.5 system-ui,sans-serif;max-width:760px;margin:24px auto;padding:0 16px}}td{{padding:3px 8px;border-bottom:1px solid #ddd}}.m{{color:#666}}</style>
<h1>Week of {esc(s['from'])}</h1>
<p class="m">Reassessed {esc(day)} · data to {esc(s['data_end'])} · CTL {s['ctl_now']:.0f} · {esc(pushed)}</p>
{''.join(f'<p>{esc(n)}</p>' for n in notes)}
<h2>Next week</h2><table>{rows or '<tr><td>No sessions</td></tr>'}</table>
<h2>Races</h2><ul>{racel or '<li>No races in intervals.icu</li>'}</ul>
<h2>Suggestions</h2><ul>{propl or '<li>None this week</li>'}</ul>
{('<h2>Notes</h2><ul>' + ''.join(f'<li>{esc(f)}</li>' for f in flags) + '</ul>') if flags else ''}
<p><a href="../report.html">Full report and planner</a></p>
<script>async function act(id,a){{const r=await fetch('../api/proposals/'+encodeURIComponent(id)+'/'+a,{{method:'POST'}});
document.querySelector('[data-id="'+id+'"] b').textContent=r.ok?(a==='approve'?'approved: applying…':'dismissed'):'failed ('+r.status+')';}}</script>
"""
    out = os.path.join(config.SITE, "weekly")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, f"{s['from']}.html"), "w") as f:
        f.write(page)
    write_json(os.path.join(out, f"{s['from']}.json"), {"summary": s, "proposals": props, "flags": flags, "pushed": pushed})
    with open(os.path.join(out, "latest.html"), "w") as f:
        f.write(page)
    return f"weekly/{s['from']}.html"


# ---------------------------------------------------------------- modes
def weekly(dry_run=False):
    plan_before = read_json(config.PLAN_FILE, None)
    data, cache, problems, changes = refresh()
    if problems:
        race_alert(problems)
        return 2
    monday = next_monday()
    notes = []
    if cache.get("stale"):
        notes.append(cache.get("error") or "Race calendar could not be refreshed; using the last fetch.")
    zones_now, zchanged = zones_changed(data)
    export, summary = run_planner(monday, write_plan=not dry_run, prev_races=bool(changes))
    if changes:
        notes.append("Race calendar changed: " + races.diff_text(changes))
    stale = stale_note(data)
    if stale:   # sessions or wellness days that haven't synced would read as missed training or old recovery data
        props, flags = [], []
        notes += [stale, "Skipped this week's suggestions (repeat week, recovery week, intensity check) because they need "
                         "up-to-date Garmin data."]
    else:
        props, flags = proposals_for(data, plan_before, monday)
    existing = {p["id"]: p for p in read_json(config.PROPOSALS_FILE, [])}
    for p in props:
        p["status"] = existing.get(p["id"], {}).get("status", "pending")
    if not dry_run:
        write_json(config.PROPOSALS_FILE, list({**existing, **{p["id"]: p for p in props}}.values()))
    if dry_run:
        pushed = "dry run: nothing pushed"
    elif paused():
        pushed = "PAUSED: nothing pushed"
    else:
        push.push_plan(export, send=True, test=False, start=monday.isoformat())
        if zchanged:
            push.sync_zones(os.path.join(config.DATA, "data.json"), send=True)
            write_json(ZONES_PUSHED, zones_now)
            notes.append("Thresholds changed; intervals.icu zones updated.")
        pushed = f"pushed {monday} to {monday + dt.timedelta(days=6)}"
    page = write_summary(dt.date.today().isoformat(), summary, props, flags, pushed, notes)
    hours = sum(x["minutes"] for x in summary["next_week"]) / 60
    a_race = next((r for r in summary["races"] if r["priority"] == "A" and r.get("morning")), None)
    msg = [f"{len(summary['next_week'])} sessions, {hours:.1f} h ({pushed})."]
    if a_race:
        msg.append(f"{a_race['name']}: TSB {a_race['morning']['tsb']:+.0f} projected.")
    pending = [p for p in props if p["status"] == "pending"]
    msg += [p["text"] for p in pending] + flags + notes
    actions = []
    if PUBLIC:
        actions.append(f"view, Open, {PUBLIC}/{page}")
        if len(pending) == 1:
            pid = pending[0]["id"]
            actions += [f"http, Approve, {PUBLIC}/api/proposals/{pid}/approve, method=POST, clear=true",
                        f"http, Dismiss, {PUBLIC}/api/proposals/{pid}/dismiss, method=POST, clear=true"]
    notify(f"Week of {monday:%-d %b}", "\n".join(msg), priority="high" if pending else "default", actions=actions)
    return 0


def replan(start=None, days=7, fresh=False, reason="", prev_races=False, dry_run=False, stale=None):
    """Redo the plan from `start` (default tomorrow) and push `days` (1-7) days from there."""
    start = start or dt.date.today() + dt.timedelta(days=1)
    days = max(1, min(7, int(days)))
    export, summary = run_planner(start, write_plan=not dry_run, prev_races=prev_races, fresh_from=start if fresh else None)
    if dry_run:
        pushed = "dry run: nothing pushed"
    elif paused():
        pushed = "PAUSED: nothing pushed"
    else:
        push.push_plan(export, send=True, test=False, start=start.isoformat(), days=days)
        pushed = f"pushed {start} to {start + dt.timedelta(days=days - 1)}"
    notes = [x for x in (reason, stale) if x]
    if summary.get("unlocked"):
        notes.append("Unlocked: " + ", ".join(f"week of {u['week']} (now {u['now']})" for u in summary["unlocked"]))
    if summary.get("fresh"):
        f = summary["fresh"]
        notes.append(f"Started fresh: {f['unlocked']} week(s) unlocked, {f['swaps_cleared']} workout swap(s) cleared.")
    page = write_summary(dt.date.today().isoformat(), summary, [], [], pushed, notes)
    in_window = [x for x in summary["next_week"] if x["date"] < (start + dt.timedelta(days=days)).isoformat()]
    hours = sum(x["minutes"] for x in in_window) / 60
    msg = notes + [f"{len(in_window)} sessions, {hours:.1f} h ({pushed})."]
    a_race = next((r for r in summary["races"] if r["priority"] == "A" and r.get("morning")), None)
    if a_race:
        msg.append(f"{a_race['name']}: TSB {a_race['morning']['tsb']:+.0f} projected.")
    notify(f"Plan redone from {start:%-d %b}", "\n".join(msg),
           actions=[f"view, Open, {PUBLIC}/{page}"] if PUBLIC else None)
    return 0


def replan_request():
    """Handle a replan requested on the site (state/replan-request.json), once per request id."""
    req = read_json(config.REPLAN_REQUEST_FILE, None)
    if not req or not req.get("id"):
        return 0
    done = read_json(config.REPLAN_DONE_FILE, {})
    if done.get("id") == req["id"]:
        return 0
    data, _, problems, changes = refresh()
    if problems:
        race_alert(problems)
        return 2
    rc = replan(stale=stale_note(data), days=req.get("days", 7), fresh=bool(req.get("fresh")), prev_races=bool(changes),
                reason="Start fresh requested on the site." if req.get("fresh") else "Replan requested on the site.")
    write_json(config.REPLAN_DONE_FILE, {"id": req["id"], "at": dt.datetime.now().isoformat(timespec="seconds")})
    return rc


def apply_approvals():
    props = read_json(config.PROPOSALS_FILE, [])
    approvals = read_json(config.APPROVALS_FILE, [])
    decided = {a["id"]: a["action"] for a in approvals}   # latest decision per proposal wins
    bundle = read_json(config.PLAN_FILE, None)
    applied, earliest = [], None
    for p in props:
        if p.get("status", "pending") != "pending" or p["id"] not in decided:
            continue
        if decided[p["id"]] == "dismiss":
            p["status"] = "dismissed"
        elif bundle and apply_proposal(bundle, p):
            p["status"] = "applied"
            applied.append(p)
            earliest = min(earliest or p["week"], p["week"])
        else:
            p["status"] = "could not apply (week not in plan)"
    write_json(config.PROPOSALS_FILE, props)
    if not applied:
        return 0
    write_json(config.PLAN_FILE, bundle)
    start = dt.date.fromisoformat(earliest)
    export, _ = run_planner(start, write_plan=True)
    if paused():
        notify("Suggestion applied", "Plan updated; PAUSED, so nothing was pushed.")
        return 0
    push.push_plan(export, send=True, test=False, start=start.isoformat())
    notify("Suggestion applied", "; ".join(p["kind"] for p in applied) + f": plan updated and pushed from {start}.")
    return 0


def main(argv):
    dry = "--dry-run" in argv
    if "--refresh" in argv:
        data, _, problems, changes = refresh()
        if problems:
            race_alert(problems)
            return 2
        if changes:   # you changed the race calendar: redo the plan from tomorrow
            return replan(reason="Race calendar changed: " + races.diff_text(changes), prev_races=True, dry_run=dry,
                          stale=stale_note(data))
        return 0
    if "--weekly" in argv:
        return weekly(dry_run=dry)
    if "--replan" in argv:
        days = int(argv[argv.index("--days") + 1]) if "--days" in argv else 7
        data, _, problems, changes = refresh()
        if problems:
            race_alert(problems)
            return 2
        return replan(stale=stale_note(data), days=days, fresh="--fresh" in argv, prev_races=bool(changes), dry_run=dry,
                      reason="Start fresh." if "--fresh" in argv else "Replan requested.")
    if "--replan-request" in argv:
        return replan_request()
    if "--apply-approvals" in argv:
        return apply_approvals()
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
