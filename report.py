"""Render the self-contained interactive HTML report (no external assets)."""
import datetime as dt
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))

# metrics used to describe what a peak block did differently
FINDING_KEYS = ["total_h", "bike_h", "swim_h", "run_h", "strength_n", "long_ride_n", "max_ride_min",
                "long_run_n", "cv_hours", "missed_weeks", "ctl_end", "ctl_ramp", "pct_low", "pct_high",
                "hi_sessions", "sleep_h"]


def fmt(v, dp=1):
    return "–" if v is None else f"{v:.{dp}f}"


def layoff_txt(data, lookback=26, max_h=1.5, min_weeks=3):
    """Describe the longest recent run of near-zero training weeks, if any."""
    w = data["weeks"][-lookback:]
    f = data["features"][-lookback:]
    best, cur = None, None
    for wk, r in zip(w, f):
        if r["total_h"] < max_h:
            cur = (cur[0], wk, cur[2] + 1) if cur else (wk, wk, 1)
            if not best or cur[2] > best[2]:
                best = cur
        else:
            cur = None
    if best and best[2] >= min_weeks:
        return f" and barely changed through the {best[2]}-week lay-off ({best[0]} to {best[1]}, under {max_h} h/week)"
    return ""


def findings(data):
    meta = {m["key"]: m for m in data["block_metrics"]}
    base = data["baseline"]
    peaks = sorted(data["peaks"], key=lambda p: -(p["index"] or -9))
    lows = data["lows"]
    out = []
    best = peaks[0]
    out.append(
        f"Your fittest stretch was the weeks around <b>{best['week']}</b> (composite index {best['index']:+.2f} "
        f"standard deviations above your 5-year average). The other peaks were "
        + ", ".join(f"{p['week']} ({p['index']:+.2f})" for p in peaks[1:]) + ".")

    # endurance peak: the highest CTL day, and the race on or right after it if any
    ctl, days = data["daily"]["ctl"], data["daily"]["days"]
    i_max = max(range(len(ctl)), key=lambda i: ctl[i])
    race = next((b for b in data["race_blocks"] if 0 <= (dt.date.fromisoformat(b["race"]["date"]) - dt.date.fromisoformat(days[i_max])).days <= 3), None)
    txt = (f"Your endurance peak (highest CTL, {ctl[i_max]:.0f}) came on {days[i_max]}")
    if race:
        r = race["race"]
        txt += (f", race morning at {r['venue']} ({r['kind']}, {int(r['total_min'] // 60)}:{int(r['total_min'] % 60):02d}), "
                f"after 12 weeks averaging {fmt(race['summary']['total_h'])} h/week with {fmt(race['summary']['long_ride_n'], 2)} rides of 2.5 h+ per week")
    out.append(txt + ". The composite index measures speed and threshold markers, not endurance, so it does not flag that period as a peak.")

    built = [p for p in data["peaks"] if (p.get("rise") or 0) > 0.2]
    carried = [p for p in data["peaks"] if p not in built]
    if carried:
        out.append("Not every high point was built by the 12 weeks before it: "
                   + ", ".join(f"{p['week']} ({fmt(p['summary']['total_h'])} h/week, index change {p['rise']:+.2f})" for p in carried)
                   + " held fitness from earlier training. The comparisons below use only the peaks that the preceding block raised.")
    shared = []
    for k in FINDING_KEYS:
        b = base.get(k)
        vals = [p["summary"].get(k) for p in built]
        lv = [p["summary"].get(k) for p in lows if p["summary"].get(k) is not None]
        if b is None or any(v is None for v in vals):
            continue
        above = sum(v > b for v in vals)
        if above in (0, len(vals)):
            pm = sum(vals) / len(vals)
            lm = sum(lv) / len(lv) if lv else None
            rel = abs(pm - b) / (abs(b) or 1)
            if rel >= 0.15 or k == "ctl_ramp":
                shared.append((rel, k, pm, b, lm))
    shared.sort(reverse=True)
    if shared:
        items = []
        for _, k, pm, b, lm in shared[:6]:
            m = meta[k]
            u = m["unit"]
            items.append(f"<li><b>{m['label']}</b>: {fmt(pm, m['dp'])}{u} before peaks vs {fmt(b, m['dp'])}{u} typical"
                         + (f", {fmt(lm, m['dp'])}{u} before your least-fit stretches" if lm is not None else "")
                         + "</li>")
        out.append(f"All {len(built)} built peaks were preceded by a 12-week block that differed from your norm in the same direction on these measures:<ul>"
                   + "".join(items) + "</ul>")

    s = best["summary"]
    out.append(
        f"The best block (12 weeks to {best['week']}) averaged <b>{fmt(s['total_h'])} h/week</b> "
        f"(swim {fmt(s['swim_h'])}, bike {fmt(s['bike_h'])}, run {fmt(s['run_h'])}), "
        f"{fmt(s['strength_n'])} strength sessions/week, {fmt(s['long_ride_n'], 2)} rides of 2.5 h+ per week, "
        f"week-to-week variability of {fmt(s['cv_hours'], 0)}% (typical {fmt(base['cv_hours'], 0)}%), "
        f"an intensity split of {fmt(s.get('pct_low'), 0)}% easy / {fmt(s.get('pct_mid'), 0)}% moderate / {fmt(s.get('pct_high'), 0)}% at or above threshold "
        f"(typical {fmt(base.get('pct_low'), 0)} / {fmt(base.get('pct_mid'), 0)} / {fmt(base.get('pct_high'), 0)}, run and bike time in your own HR zones), "
        f"and lifted CTL by {fmt(s['ctl_ramp'])} per week to {fmt(s['ctl_end'], 0)}.")

    drv = [d for d in data["drivers"] if abs(d["r"]) >= 0.2][:5]
    if drv:
        out.append("Across all 12-week windows, the traits most associated with fitness rising were: " + ", ".join(
            f"{meta[d['key']]['label']} (r = {d['r']:+.2f})" for d in drv) +
            ". These are associations within one athlete's history, and consecutive windows overlap, so treat them as hints, not proof.")

    comp = [c for c in data["components"] if c["index"] is not None]
    now_idx = comp[-1]["index"] if comp else None
    out.append(
        f"As of {data['data_end']}, CTL is <b>{fmt(data['plan']['ctl'], 0)}</b>, against {fmt(s['ctl_end'], 0)} at the end of your best block "
        f"({fmt(100 * data['plan']['ctl'] / s['ctl_end'], 0)}%). Your composite index ({fmt(now_idx, 2)}) looks healthier than that because "
        f"Garmin VO2max moves slowly{layoff_txt(data)}; read the index together with CTL. "
        f"The planner at the bottom builds a 2027 block on the best block's pattern.")
    return out


def write(data, path):
    data = dict(data)
    data["findings"] = findings(data)
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    tpl = open(os.path.join(HERE, "template.html")).read()
    planner = open(os.path.join(HERE, "planner.js")).read().replace("</", "<\\/")
    html = tpl.replace("/*__DATA__*/{}", payload).replace("/*__PLANNER__*/", planner)
    with open(path, "w") as f:
        f.write(html)
