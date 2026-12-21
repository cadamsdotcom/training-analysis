// Planner core (planner.js) on a synthetic athlete. Plain Node (node --test), no browser, no personal data.
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { createPlanner, mondayOf } = require("../planner.js");

const START = "2027-01-04";   // a Monday
function fixture() {
  const features = Array.from({ length: 8 }, () => ({ swim_h: 1, bike_h: 4, run_h: 1.5, strength_n: 1, total_h: 7.3 }));
  const lib = [];
  for (const sport of ["run", "bike", "swim"]) for (const kind of ["tempo", "threshold", "vo2", "technique", "endurance"]) for (let i = 0; i < 3; i++)
    lib.push({ id: `${sport}-${kind}-${i}`, name: `${sport} ${kind} ${i}`, sport, kind, created: `2025-0${i + 1}-01`, est_s: 3000,
      steps: [{ role: "warmup", label: "Warm up", dur_s: 600, target: { type: "hr", lo: 0.75, hi: 0.85 } },
              { repeat: 4, steps: [{ role: "work", label: "Hard", dur_s: 300, target: { type: sport === "bike" ? "power" : "hr", lo: 0.95, hi: 1.0 } },
                                   { role: "rest", label: "Easy", dur_s: 120, target: { type: "none" } }] },
              { role: "cooldown", label: "Cool down", dur_s: 600, target: { type: "none" } }] });
  return {
    data_end: "2027-01-03", features,
    peaks: [{ week: "2025-01-06", index: 1, summary: { swim_h: 1.5, bike_h: 6, run_h: 2, strength_n: 1, total_h: 10.2, load: 800,
      pct_mid: 12, pct_high: 4, ctl_end: 115, ctl_ramp: 4 } }],
    baseline: { pct_mid: 23, pct_high: 4 },
    taper_summary: { better: { wk1_median: 0.44, wk2_median: 0.76, tsb_lo: 3, tsb_hi: 16, tsb_median: 10, hard_days_median: 3, ctl_lo: 53, ctl_hi: 114 } },
    library: lib,
    zones: { run_lthr: 170, bike_lthr: 160, max_hr: 190, ftp: 250, run_threshold_pace: 290 },
    plan: {
      start_week: START, ctl: 50, atl: 40,
      load_model: { run: { a: 79, b: 143, typical_hard: 0.29 }, bike: { a: 42, b: 100, typical_hard: 0.12 }, swim: { a: 49, b: 0 }, strength: { a: 69, b: 0 } },
      race_day_load: { Sprint: 450, Olympic: 650, "70.3": 770, Ironman: 900 },
      next_races: [],
      default_template: null,
    },
  };
}
const D = fixture();
const P = createPlanner(D);
const season = [
  { date: "2027-03-07", name: "Spring Half 70.3", kind: "70.3", priority: "B" },
  { date: "2027-04-18", name: "Autumn Olympic", kind: "Olympic", priority: "A" },
  { date: "2027-06-06", name: "Local Sprint", kind: "Sprint", priority: "C" },
  { date: "2027-10-31", name: "Spring Olympic", kind: "Olympic", priority: "A" },
];

test("season phases: B shape, A taper, recovery after A, C race without pre-taper", () => {
  const S = P.newState(null, season, []);
  P.fillPlan(S);
  const ph = S.plan.weeks.map((w, i) => [w.week, P.phaseOf(S, i)]);
  const at = (d) => ph.find(([w]) => w === mondayOf(d))[1];
  assert.match(at("2027-03-07"), /^B race/);
  assert.match(at("2027-02-28"), /^B taper/);
  assert.match(at("2027-04-18"), /^A race: Autumn/);
  assert.equal(ph.find(([w]) => w === "2027-04-19")[1].startsWith("Recovery after Autumn"), true);
  assert.match(at("2027-06-06"), /^C race/);
  assert.doesNotMatch(ph.find(([w]) => w === "2027-05-24")[1], /taper/i, "no pre-taper before a C race");
  assert.match(at("2027-10-31"), /^A race: Spring Olympic/);
  assert.equal(S.plan.weeks.at(-1).week, mondayOf("2027-10-31"), "horizon ends at the last A race");
});

test("both A race mornings land in the personal TSB band", () => {
  const S = P.newState(null, season, []);
  P.fillPlan(S);
  const p = P.project(S);
  for (const d of ["2027-04-18", "2027-10-31"]) {
    const t = p.mornings[d].tsb;
    assert.ok(t >= 3 - 1 && t <= 16 + 1, `${d}: TSB ${t.toFixed(1)}`);
  }
});

test("locked weeks survive a refill", () => {
  const S = P.newState(null, season, []);
  P.fillPlan(S);
  Object.assign(S.plan.weeks[2], { bike: 9.5, locked: true });
  P.fillPlan(S);
  assert.equal(S.plan.weeks[2].bike, 9.5);
});

test("what-if races shape the plan but are never saved", () => {
  const S = P.newState(null, [], [{ date: "2027-05-02", name: "Maybe Race", kind: "Olympic", priority: "A" }]);
  P.fillPlan(S);
  assert.match(P.phaseOf(S, S.plan.weeks.length - 1), /^A race: Maybe Race/);
  assert.ok(!JSON.stringify(P.bundle(S)).includes("Maybe Race"));
});

test("older plan files migrate: weeks and style kept, embedded races dropped", () => {
  const v1 = { format: "training-analysis-plan", version: 1, plan: { date: "2027-04-18", kind: "Olympic", style: "standard",
    bRaces: [{ date: "2027-03-07", name: "Old B", kind: "70.3" }], weeks: [{ week: START, swim: 1, bike: 5, run: 2, strength: 1, hard: 16, locked: true }] } };
  const S = P.newState(v1, season, []);
  assert.equal(S.plan.style, "standard");
  assert.equal(S.plan.weeks[0].bike, 5);
  assert.equal(S.plan.date, undefined);
  assert.equal(S.plan.bRaces, undefined);
});

test("sessions and export: workouts only, unique ids, valid steps, no races pushed", () => {
  const S = P.newState(null, season, []);
  P.fillPlan(S);
  const sessions = P.generateSessions(S);
  const ex = P.buildExport(S, sessions, START);
  assert.ok(ex.events.length > 50);
  assert.ok(ex.events.every(e => e.category === "WORKOUT"));
  const uids = ex.events.map(e => e.uid);
  assert.equal(new Set(uids).size, uids.length);
  assert.ok(ex.events.every(e => e.description.trim().length > 0));
  assert.ok(!ex.events.some(e => /^- [^\n]*\bZ\d\b/m.test(e.description)), "no zone tokens in labels");
  assert.ok(sessions.some(s => s.sport === "race"), "races still shown in the calendar");
});

test("no running or quality in the 3 days after a 70.3 B race", () => {
  const S = P.newState(null, season, []);
  P.fillPlan(S);
  const after = P.generateSessions(S).filter(s => s.date >= "2027-03-08" && s.date <= "2027-03-10" && (s.sport === "run" || s.role === "quality"));
  assert.equal(after.length, 0);
});

test("no races: a 12-week plan without a taper", () => {
  const S = P.newState(null, [], []);
  P.fillPlan(S);
  assert.equal(S.plan.weeks.length, 12);
  assert.ok(S.plan.weeks.every((_, i) => !/Taper|A race/.test(P.phaseOf(S, i))));
});

test("race change unlocks only weeks whose role changed", () => {
  const before = [season[1], season[3]];                  // A races only
  const S = P.newState(null, before, []);
  P.fillPlan(S);
  const bWeek = mondayOf("2027-03-07"), ordinary = "2027-01-18";
  for (const w of S.plan.weeks) if (w.week === bWeek || w.week === ordinary) w.locked = true;
  S.races = season.map(r => ({ ...r }));                  // a B race appears on 7 Mar
  P.syncWeeks(S);
  const unlocked = P.unlockRoleChanged(S, before);
  assert.deepEqual(unlocked.map(u => u.week), [bWeek]);
  assert.match(unlocked[0].now, /^B race/);
  assert.equal(S.plan.weeks.find(w => w.week === ordinary).locked, true, "ordinary locks stay");
});

test("start fresh resets locks and swaps only from the date", () => {
  const S = P.newState(null, season, []);
  P.fillPlan(S);
  S.plan.weeks[0].locked = true; S.plan.weeks[5].locked = true;
  S.sessions.overrides = { [`${S.plan.weeks[0].week}|run|quality`]: "x", [`${S.plan.weeks[5].week}|bike|quality`]: "y" };
  const from = S.plan.weeks[3].week;
  const r = P.resetFrom(S, from);
  assert.deepEqual(r, { unlocked: 1, swaps_cleared: 1 });
  assert.equal(S.plan.weeks[0].locked, true);
  assert.equal(S.plan.weeks[5].locked, false);
  assert.deepEqual(Object.keys(S.sessions.overrides), [`${S.plan.weeks[0].week}|run|quality`]);
});
