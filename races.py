"""Fetch the race calendar from intervals.icu (the only source of races) into TRI_STATE/races.json.

Add races in intervals.icu as A / B / C race events with the distance in the name, e.g.
"Harbour Olympic", "Bay 70.3", "Coast Ironman". Recognised words (case-insensitive,
whole words): sprint | standard, olympic | 70.3 | ironman, im. "70.3" wins over ironman/im, so official
names like "IRONMAN 70.3 Sunshine Coast" work.

Usage: python3 -I races.py        exit 0 = ok (or intervals.icu unreachable: cached list kept, marked stale)
                                  exit 2 = a race's distance couldn't be read: cache not changed, alert printed
"""
import datetime as dt
import json
import os
import re
import sys
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402
import push  # noqa: E402  (intervals.icu client)

KEYWORDS = [("Sprint", ["sprint"]), ("Olympic", ["standard", "olympic"]), ("70.3", ["70.3"]), ("Ironman", ["ironman", "im"])]
RECOGNISED = " · ".join("/".join(words) for _, words in KEYWORDS)
PRIORITY = {"RACE_A": "A", "RACE_B": "B", "RACE_C": "C"}


def parse_kind(name):
    """Race type from the event name, or (None, reason)."""
    found = []
    low = name.lower()
    for kind, words in KEYWORDS:
        if any(re.search(r"(?<![\w.])" + re.escape(w) + r"(?![\w.])", low) for w in words):
            found.append(kind)
    if "70.3" in found:
        found = [k for k in found if k != "Ironman"]
    if len(found) == 1:
        return found[0], None
    return None, ("no distance word" if not found else "matches " + " and ".join(found))


def to_races(events):
    races, problems = [], []
    for e in events:
        pr = PRIORITY.get(e.get("category"))
        if not pr or (e.get("uid") or "").startswith("triplan-"):
            continue
        date = (e.get("start_date_local") or "")[:10]
        name = (e.get("name") or "").strip() or "(unnamed race)"
        kind, why = parse_kind(name)
        if kind:
            races.append({"date": date, "name": name, "kind": kind, "priority": pr, "icu_id": e.get("id")})
        else:
            problems.append({"date": date, "name": name, "priority": pr, "why": why})
    races.sort(key=lambda r: r["date"])
    return races, problems


def alert_text(problems):
    """Short, actionable alert listing the recognised words (built from the parser's own table)."""
    lines = []
    for p in problems:
        d = dt.date.fromisoformat(p["date"]).strftime("%-d %b") if p["date"] else "?"
        what = "unknown" if p["why"] == "no distance word" else f"unclear ({p['why']})"
        lines.append(f'Race distance {what}: "{p["name"]}" ({p["priority"]}, {d}).')
    lines.append(f"Put one of these in its name in intervals.icu: {RECOGNISED}. Plan not changed.")
    return "\n".join(lines)


def _key(r):
    return r.get("icu_id") or f"{r['name']}|{r['date']}"


def diff(old, new):
    """Real calendar changes between two race lists: added, removed, moved (date), changed (priority or
    distance). Name-only edits don't count."""
    o, n = {_key(r): r for r in old or []}, {_key(r): r for r in new or []}
    out = {"added": [n[k] for k in n if k not in o], "removed": [o[k] for k in o if k not in n], "moved": [], "changed": []}
    for k in set(o) & set(n):
        a, b = o[k], n[k]
        if a["date"] != b["date"]:
            out["moved"].append({**b, "from": a["date"]})
        if (a["priority"], a["kind"]) != (b["priority"], b["kind"]):
            out["changed"].append({**b, "was": f"{a['priority']} {a['kind']}"})
    return out if any(out.values()) else {}


def diff_text(d):
    """One short line for a notification, e.g. 'added Bay 70.3 (B, 7 Mar); moved Harbour Olympic to 25 Apr'."""
    def day(x):
        return dt.date.fromisoformat(x).strftime("%-d %b")
    parts = [f"added {r['name']} ({r['priority']}, {day(r['date'])})" for r in d.get("added", [])]
    parts += [f"removed {r['name']}" for r in d.get("removed", [])]
    parts += [f"moved {r['name']} to {day(r['date'])}" for r in d.get("moved", [])]
    parts += [f"{r['name']} is now {r['priority']} {r['kind']} (was {r['was']})" for r in d.get("changed", [])]
    return "; ".join(parts)


def read_cache():
    return json.load(open(config.RACES_FILE)) if os.path.exists(config.RACES_FILE) else {"races": []}


def write_cache(obj):
    os.makedirs(config.STATE, exist_ok=True)
    tmp = config.RACES_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, config.RACES_FILE)


def fetch(today=None, months=18):
    """Returns (cache_dict, problems, changes). Never raises for network trouble: the cache is kept and marked
    stale. `changes` is diff() against the last good list (empty on the first fetch, on errors, or if unchanged);
    the last good list before this fetch is kept in cache["previous"]."""
    today = today or dt.date.today()
    end = today + dt.timedelta(days=31 * months)
    cache = read_cache()
    try:
        events = push.api("GET", "/events", None, f"oldest={today.isoformat()}&newest={end.isoformat()}") or []
    except (SystemExit, urllib.error.URLError, OSError) as e:
        cache.update(stale=True, error=f"intervals.icu unreachable ({str(e)[:120]}); using races fetched {cache.get('fetched', 'never')}")
        write_cache(cache)
        return cache, [], {}
    races, problems = to_races(events)
    if problems:
        cache.update(error=alert_text(problems))
        write_cache(cache)   # keep the last good list, record the problem for the report banner
        return cache, problems, {}
    changes = diff(cache["races"], races) if cache.get("fetched") else {}
    new = {"fetched": dt.datetime.now().isoformat(timespec="seconds"), "races": races, "stale": False, "error": None,
           "previous": cache.get("races", [])}
    write_cache(new)
    return new, [], changes


if __name__ == "__main__":
    cache, problems, changes = fetch()
    if changes:
        print("Changed:", diff_text(changes))
    if problems:
        print(alert_text(problems))
        sys.exit(2)
    if cache.get("stale"):
        print(cache["error"])
    for r in cache["races"]:
        print(f'{r["date"]}  {r["priority"]}  {r["kind"]:8} {r["name"]}')
