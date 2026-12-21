// Headless planner run (same planner.js as the report page).
// Usage: node plan_cli.mjs --data data.json --plan training-plan.json --races races.json
//                          [--from YYYY-MM-DD] [--export export.json] [--summary summary.json] [--write-plan]
//                          [--prev-races races.json]   unlock locked weeks whose role changed vs the previous race list
//                          [--fresh-from YYYY-MM-DD]   start fresh: unlock weeks and clear swaps from that date
// Refills every week you haven't locked, generates sessions and writes the intervals.icu export (from --from,
// default the plan's first week), a JSON summary, and (with --write-plan) the updated plan file.
// GPL-3.0-or-later.
import { readFileSync, writeFileSync, existsSync, renameSync } from "node:fs";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { createPlanner } = require("./planner.js");

const args = process.argv.slice(2);
const opt = (name) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined; };
const readJson = (p, fallback) => (p && existsSync(p) ? JSON.parse(readFileSync(p, "utf8")) : fallback);
const writeJson = (p, obj) => { writeFileSync(p + ".tmp", JSON.stringify(obj, null, 1)); renameSync(p + ".tmp", p); };

const D = readJson(opt("--data"));
if (!D) { console.error("plan_cli: --data data.json is required"); process.exit(2); }
const bundleIn = readJson(opt("--plan"), null);
const raceCache = readJson(opt("--races"), { races: [] });
const P = createPlanner(D);
const S = P.newState(bundleIn, raceCache.races || [], []);
const before = Object.fromEntries((S.plan.weeks || []).map(w => [w.week, P.weekHours(w)]));

// replanning: unlock weeks whose role changed with the race calendar; "start fresh" resets from a date
P.syncWeeks(S);
const prev = opt("--prev-races") ? readJson(opt("--prev-races"), null) : null;
const unlocked = prev ? P.unlockRoleChanged(S, Array.isArray(prev) ? prev : (prev.previous || prev.races || [])) : [];
const fresh = opt("--fresh-from") ? P.resetFrom(S, opt("--fresh-from")) : null;
P.fillPlan(S);
const proj = P.project(S);
const sessions = P.generateSessions(S);
const from = opt("--from") || D.plan.start_week;
const exp = P.buildExport(S, sessions, from);

const weeks = S.plan.weeks.map((w, i) => ({ week: w.week, phase: P.phaseOf(S, i), hours: +P.weekHours(w).toFixed(2),
  hours_before: before[w.week] != null ? +before[w.week].toFixed(2) : null, locked: !!w.locked, hard: w.hard }));
const nextWeek = from;   // the 7 days being programmed, starting at --from
const weekAfter = (wk) => new Date(new Date(wk + "T00:00:00Z").getTime() + 7 * 86400000).toISOString().slice(0, 10);
const summary = {
  generated: new Date().toISOString(),
  from,
  data_end: D.data_end,
  ctl_now: D.plan.ctl, atl_now: D.plan.atl,
  races: P.allRaces(S).map(r => ({ ...r, morning: proj.mornings[r.date] ? { tsb: +proj.mornings[r.date].tsb.toFixed(1), ctl: +proj.mornings[r.date].ctl.toFixed(0) } : null,
    band: r.priority === "A" ? P.constants.TSB_BAND[S.plan.style][r.kind] : null })),
  taper_scales: S.plan.taperScales,
  weeks: weeks.slice(0, 6),
  changed_weeks: weeks.filter(w => w.hours_before != null && Math.abs(w.hours - w.hours_before) >= 0.25).length,
  next_week: sessions.filter(s => nextWeek && s.date >= nextWeek && s.date < weekAfter(nextWeek))
    .map(s => ({ date: s.date, sport: s.sport, role: s.role, name: s.name, minutes: Math.round(s.secs / 60) })),
  events: exp.events.length,
  unlocked,
  fresh,
};

if (opt("--export")) writeJson(opt("--export"), exp);
if (opt("--summary")) writeJson(opt("--summary"), summary);
if (args.includes("--write-plan") && opt("--plan")) {
  S.plan.modified = new Date().toISOString();
  S.plan.log = [...(S.plan.log || []).slice(-50), { at: summary.generated, action: "refill", from, changed_weeks: summary.changed_weeks }];
  writeJson(opt("--plan"), P.bundle(S));
}
if (!opt("--summary")) console.log(JSON.stringify(summary, null, 1));
