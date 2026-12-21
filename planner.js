// Planner core: season planning, load projection, session generation, intervals.icu export.
// Pure (no DOM): used by the report page (inlined by report.py) and by plan_cli.mjs under Node.
//
//   const P = createPlanner(D);                    // D = out/data.json
//   const S = P.newState(bundle, races, whatIfs);  // bundle = training-plan.json (or null)
//   P.syncWeeks(S); P.fillPlan(S); const p = P.project(S); const sessions = P.generateSessions(S);
//
// State S = { plan: {style, weeks, taperScales, modified, log}, tmpl, sessions: {overrides}, races, whatIfs }.
// races come from intervals.icu (races.py → state/races.json); whatIfs are unsaved experiments on the page.
// Copyright (C) the training-analysis authors. GPL-3.0-or-later.
(function (root) {
"use strict";

const DAY = 86400000;
const toD = (s) => new Date(s + "T00:00:00Z");
const iso = (d) => d.toISOString().slice(0, 10);
const mondayOf = (d) => iso(new Date(toD(d) - ((toD(d).getUTCDay() + 6) % 7) * DAY));
const weekOffset = (wk, n) => iso(new Date(toD(wk).getTime() + n * 7 * DAY));
const fmtMin = (s) => s == null ? "–" : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;

const KINDS = ["Sprint", "Olympic", "70.3", "Ironman"];
const KIND_RANK = { Sprint: 0, Olympic: 1, "70.3": 2, Ironman: 3 };
const STRENGTH_H = 0.75;
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const SPORT_TYPE = { swim: "Swim", bike: "Ride", run: "Run", strength: "WeightTraining" };
const SPORT_LABEL = { swim: "Swim", bike: "Bike", run: "Run", strength: "Strength" };
// B race: weekly volume multipliers around the race. Longer races need a short taper and a real recovery.
const B_SHAPE = { Sprint: { pre: 1, race: 0.75, rec: 0.9, rebuild: 1 }, Olympic: { pre: 1, race: 0.7, rec: 0.85, rebuild: 1 },
  "70.3": { pre: 0.85, race: 0.6, rec: 0.55, rebuild: 0.85 }, Ironman: { pre: 0.7, race: 0.5, rec: 0.4, rebuild: 0.7 } };
const C_RACE_MULT = 0.85;                                                   // C race: no pre-taper, slightly lighter week
const A_REC = { Sprint: 0.8, Olympic: 0.7, "70.3": 0.5, Ironman: 0.35 };     // the week after an A race
const KIND_VOLUME = { Sprint: 0.9, Olympic: 1, "70.3": 1.15, Ironman: 1.35 };
const QUALITY_BY_PHASE = {
  run: { Base: ["tempo", "threshold"], Build: ["threshold", "tempo"], Peak: ["vo2", "threshold"], Taper: ["threshold", "vo2"] },
  bike: { Base: ["tempo", "threshold"], Build: ["threshold", "tempo"], Peak: ["threshold"], Taper: ["threshold"] },
  swim: { Base: ["threshold", "technique"], Build: ["threshold"], Peak: ["vo2", "threshold"], Taper: ["vo2"] },
};
const QCAP_MIN = { run: 75, bike: 100, swim: 75 };
const LONG_CAP_MIN = { bike: { Sprint: 150, Olympic: 180, "70.3": 240, Ironman: 360 }, run: { Sprint: 75, Olympic: 90, "70.3": 120, Ironman: 150 } };
const LONG_FLOOR_MIN = { bike: { Sprint: 60, Olympic: 90, "70.3": 150, Ironman: 180 }, run: { Sprint: 45, Olympic: 45, "70.3": 75, Ironman: 90 } };
const EASY_MIN = { swim: 30, bike: 45, run: 30 };
const EASY_MAX = { swim: 60, bike: 120, run: 60 };
const SPEED = { run: 1000 / 330, bike: 30 / 3.6, swim: 100 / 115 };
const FALLBACK_TEMPLATE = {
  swim: ["technique", "", "quality", "", "easy", "", ""],
  bike: ["", "easy", "", "quality", "", "long", ""],
  run: ["", "quality", "easy", "", "", "brick", "long"],
  strength: ["", "strength", "", "strength", "", "", ""],
};

function createPlanner(D) {
  const M = D.plan.load_model;
  const best = [...D.peaks].sort((a, b) => b.index - a.index)[0];
  const bs = best.summary;
  // Hard % = share of run+bike time above Z2; each sport's share is scaled by its typical share vs the overall one.
  const TYP_HARD = ((D.baseline.pct_mid || 0) + (D.baseline.pct_high || 0)) / 100 || 0.25;
  const BASE_HARD = Math.round(((bs.pct_mid || 0) + (bs.pct_high || 0)) || 16);
  const sportHard = (sp, hardPct) => Math.min(0.9, (hardPct / 100) * (M[sp].typical_hard || TYP_HARD) / TYP_HARD);
  const lphRaw = (sp, hardPct) => M[sp].a + M[sp].b * sportHard(sp, hardPct);
  // calibrate so repeating the best block's hours and intensity reproduces its actual weekly load
  const bestModel = bs.swim_h * lphRaw("swim", BASE_HARD) + bs.bike_h * lphRaw("bike", BASE_HARD) + bs.run_h * lphRaw("run", BASE_HARD) + bs.strength_n * STRENGTH_H * lphRaw("strength", BASE_HARD);
  const CAL = bestModel > 0 ? bs.load / bestModel : 1;
  const lph = (sp, hardPct) => CAL * lphRaw(sp, hardPct);
  const TS = D.taper_summary;
  const pw1 = TS ? +TS.better.wk1_median.toFixed(2) : 0.45, pw2 = TS ? +TS.better.wk2_median.toFixed(2) : 0.75;
  // weekly LOAD ratios vs build level, race week first; hours are solved with hard hours held ~constant
  const TAPERS = {
    standard: { Sprint: [0.6], Olympic: [0.55, 0.85], "70.3": [0.5, 0.7], Ironman: [0.45, 0.65, 0.8] },
    personal: { Sprint: [pw1], Olympic: [pw1, pw2], "70.3": [pw1, pw2], Ironman: [0.45, 0.65, 0.8] },
  };
  const TSB_BAND = {
    standard: { Sprint: [5, 20], Olympic: [5, 20], "70.3": [5, 15], Ironman: [0, 15] },
    personal: Object.fromEntries(KINDS.map(k => [k, TS ? [TS.better.tsb_lo, TS.better.tsb_hi] : [5, 15]])),
  };
  const LIB = D.library || [];
  const DT = D.plan.default_template;
  const DEFAULT_TEMPLATE = DT?.template || FALLBACK_TEMPLATE;
  const startWeek = D.plan.start_week;
  const recentAvg = (k, n = 4) => { const f = D.features.slice(-n); return f.reduce((a, r) => a + (r[k] || 0), 0) / f.length; };
  const taperOf = (style, kind) => (TAPERS[style] || TAPERS.personal)[kind] || TAPERS.standard.Olympic;
  const clone = (x) => JSON.parse(JSON.stringify(x));

  // ---------------------------------------------------------------- state
  function newState(bundle, races, whatIfs) {
    const b = bundle && bundle.format === "training-analysis-plan" ? clone(bundle) : {};
    const plan = b.plan || {};
    // v1 files kept races in the plan; races now come from intervals.icu, so drop them
    delete plan.date; delete plan.kind; delete plan.bRaces; delete plan.taperScale;
    plan.style ||= "personal";
    plan.weeks ||= [];
    plan.taperScales ||= {};
    plan.log ||= [];
    return { plan, tmpl: b.template || clone(DEFAULT_TEMPLATE), sessions: b.sessions || { overrides: {} },
             races: (races || []).map(r => ({ ...r })), whatIfs: (whatIfs || []).map(r => ({ ...r, what_if: true })) };
  }
  function bundle(S) {
    return { format: "training-analysis-plan", version: 2, saved: new Date().toISOString(),
             plan: S.plan, template: S.tmpl, sessions: S.sessions };
  }

  // ---------------------------------------------------------------- races and weeks
  const allRaces = (S) => [...S.races, ...S.whatIfs].filter(r => r.date >= startWeek).sort((a, b) => a.date.localeCompare(b.date));
  const aRaces = (S) => allRaces(S).filter(r => r.priority === "A");
  function horizon(S) {
    const A = aRaces(S), all = allRaces(S);
    if (A.length) return A[A.length - 1].date;
    if (all.length) return all[all.length - 1].date;
    return iso(new Date(toD(startWeek).getTime() + 12 * 7 * DAY - DAY));
  }
  function weekDates(S) {
    const end = mondayOf(horizon(S)), out = [];
    for (let w = startWeek; w <= end; w = weekOffset(w, 1)) out.push(w);
    return out;
  }
  function syncWeeks(S) {
    const old = Object.fromEntries(S.plan.weeks.map(w => [w.week, w]));
    S.plan.weeks = weekDates(S).map(d => ({ hard: BASE_HARD, ...(old[d] || { week: d, swim: 0, bike: 0, run: 0, strength: 0 }) }));
  }
  // race type that sets long-session size for a week: the next A or B race (C races don't change the build)
  function kindForWeek(S, wk) {
    const next = allRaces(S).filter(r => r.priority !== "C" && r.date >= wk)[0];
    return next ? next.kind : (aRaces(S).slice(-1)[0]?.kind || "Olympic");
  }
  function bcPhase(S, wk) {
    for (const r of allRaces(S)) {
      if (r.priority === "A") continue;
      const m = mondayOf(r.date);
      if (r.priority === "C") {
        if (wk === m) return { label: `C race: ${r.name}`, key: "crace", mult: C_RACE_MULT, race: r };
        continue;
      }
      const sh = B_SHAPE[r.kind] || B_SHAPE.Olympic;
      if (wk === m) return { label: `B race: ${r.name}`, key: "brace", mult: sh.race, race: r };
      if (wk === weekOffset(m, -1) && sh.pre < 1) return { label: `B taper: ${r.name}`, key: "bpre", mult: sh.pre, race: r };
      if (wk === weekOffset(m, 1)) return { label: "Recovery", key: "brec", mult: sh.rec, race: r };
      if (wk === weekOffset(m, 2) && sh.rebuild < 1) return { label: "Rebuild", key: "brebuild", mult: sh.rebuild, race: r };
    }
    return null;
  }
  // Season = segments, each ending at an A race. After an A race: recovery (and rebuild after 70.3+), then build again.
  function phaseInfo(S, i) {
    const weeks = S.plan.weeks, wk = weeks[i].week, A = aRaces(S);
    const idxOf = (r) => weeks.findIndex(w => w.week === mondayOf(r.date));
    let k = A.findIndex(r => mondayOf(r.date) >= wk);
    if (k < 0) k = A.length;
    const segStart = k > 0 ? idxOf(A[k - 1]) + 1 : 0;
    const segEnd = k < A.length ? idxOf(A[k]) : weeks.length - 1;
    const race = A[k], tp = race ? taperOf(S.plan.style, race.kind) : [], L = tp.length;
    const fromEnd = segEnd - i, local = i - segStart, n = segEnd - segStart + 1;
    const base = { k, segStart, segEnd, local, fromEnd, race, tp, L, n };
    if (race && fromEnd === 0) return { ...base, label: `A race: ${race.name}`, key: "arace" };
    if (race && fromEnd < L) return { ...base, label: "Taper", key: "taper" };
    if (k > 0) {
      const prev = A[k - 1];
      if (local === 0) return { ...base, label: `Recovery after ${prev.name}`, key: "arec", mult: A_REC[prev.kind] ?? 0.7, prev };
      if (local === 1 && KIND_RANK[prev.kind] >= 2) return { ...base, label: "Rebuild", key: "arebuild", mult: 0.85, prev };
    }
    const bc = bcPhase(S, wk);
    if (bc) return { ...base, ...bc };
    const build = n - L;
    if (k === 0 && local < Math.floor(build * 0.35)) return { ...base, label: "Base", key: "base" };
    if (local < build - 4) return { ...base, label: "Build", key: "build" };
    return { ...base, label: "Peak", key: "peak" };
  }
  const phaseOf = (S, i) => phaseInfo(S, i).label;

  // ---------------------------------------------------------------- replanning helpers
  const RACE_ROLES = new Set(["arace", "taper", "brace", "bpre", "brec", "brebuild", "arec", "arebuild", "crace"]);
  // After a race-calendar change: unlock locked weeks whose role changed to or from a race-related one
  // (e.g. a locked 12 h week that's now a B race week), so the refill can shape them. Ordinary locks stay.
  function unlockRoleChanged(S, prevRaces) {
    const S0 = { ...S, races: (prevRaces || []).map(r => ({ ...r })) };
    const out = [];
    S.plan.weeks.forEach((w, i) => {
      if (!w.locked) return;
      let before = null;
      try { before = phaseInfo(S0, i).key; } catch (e) { before = null; }
      const after = phaseInfo(S, i);
      if (before !== after.key && (RACE_ROLES.has(before) || RACE_ROLES.has(after.key))) {
        w.locked = false;
        out.push({ week: w.week, now: after.label });
      }
    });
    return out;
  }
  // "Start fresh" from a date: unlock weeks from the one containing `date`, clear workout swaps on/after it.
  function resetFrom(S, date) {
    const m = mondayOf(date);
    let unlocked = 0, swaps = 0;
    for (const w of S.plan.weeks) if (w.week >= m && w.locked) { w.locked = false; unlocked++; }
    const ov = S.sessions.overrides || {};
    for (const key of Object.keys(ov)) if (key.slice(0, 10) >= date) { delete ov[key]; swaps++; }
    return { unlocked, swaps_cleared: swaps };
  }

  // ---------------------------------------------------------------- filling the weeks
  const weekHours = (w) => +w.swim + +w.bike + +w.run + +w.strength * STRENGTH_H;
  const weekLoad = (w) => w.swim * lph("swim", w.hard) + w.bike * lph("bike", w.hard) + w.run * lph("run", w.hard) + w.strength * STRENGTH_H * lph("strength", w.hard);

  function fillCore(S, scales) {
    const target = { swim: bs.swim_h, bike: bs.bike_h, run: bs.run_h, strength: bs.strength_n };
    const recent = { swim: recentAvg("swim_h"), bike: recentAvg("bike_h"), run: recentAvg("run_h"), strength: recentAvg("strength_n") };
    const mix = (h) => (target.swim * lph("swim", h) + target.bike * lph("bike", h) + target.run * lph("run", h)) / (target.swim + target.bike + target.run);
    S.plan.weeks.forEach((w, i) => {
      if (w.locked) return;   // weeks you edited by hand are kept
      const ph = phaseInfo(S, i);
      const start = {};
      for (const sp of ["swim", "bike", "run"]) start[sp] = ph.k === 0 ? Math.max(recent[sp], target[sp] * 0.5) : target[sp] * 0.75;
      start.strength = ph.k === 0 ? Math.max(recent.strength, Math.min(1, target.strength)) : target.strength;
      const reach = Math.max(1, Math.round((ph.n - ph.L) * 0.6));
      let mult = 1, hard = BASE_HARD, buildF = null;
      if (ph.key === "arace" || ph.key === "taper") {
        const scale = scales[ph.race.date] ?? 1;
        const ratio = Math.max(0.2, 1 - (1 - ph.tp[ph.fromEnd]) * scale);
        mult = ratio;
        for (let it = 0; it < 6; it++) { hard = Math.min(45, Math.round(BASE_HARD / Math.max(mult, 0.3))); mult = ratio * mix(BASE_HARD) / mix(hard); }
      } else {
        buildF = Math.min(1, ph.local / reach);
        if (ph.mult != null) {
          mult = ph.mult;
          if (["brace", "bpre", "crace"].includes(ph.key)) hard = Math.min(40, Math.round(BASE_HARD / Math.max(mult, 0.5)));
          if (ph.key === "arec" || ph.key === "brec") hard = Math.round(BASE_HARD / 2);
        } else if (ph.local > 0 && (ph.local + 1) % 4 === 0 && ph.key !== "peak") mult = 0.7;   // every 4th week easier
      }
      const kv = buildF == null ? 1 : (KIND_VOLUME[kindForWeek(S, w.week)] || 1);
      for (const k of ["swim", "bike", "run", "strength"]) {
        const lvl = buildF == null ? target[k] : (start[k] + (target[k] * (ph.key === "peak" ? 1.05 : 1) - start[k]) * buildF) * (k === "strength" ? 1 : kv);
        let v = lvl * mult;
        if (k === "strength" && ph.key === "arace") v = 0;
        w[k] = Math.round(v * (k === "strength" ? 1 : 4)) / (k === "strength" ? 1 : 4);
      }
      w.hard = hard;
    });
  }
  // personal style: per A race, scale the depth of your taper shape until race-morning TSB lands on your better races' median
  function fillPlan(S) {
    syncWeeks(S);
    const scales = {};
    if (S.plan.style === "personal" && TS) {
      const goal = TS.better.tsb_median;
      for (const r of aRaces(S)) {
        let lo = 0.2, hi = 1.6;
        for (let it = 0; it < 14; it++) {
          const mid = (lo + hi) / 2;
          scales[r.date] = mid; fillCore(S, scales);
          const t = project(S).mornings[r.date]?.tsb;
          if (t == null) break;
          if (t > goal) hi = mid; else lo = mid;
        }
        scales[r.date] = +((lo + hi) / 2).toFixed(2);
      }
    }
    fillCore(S, scales);
    S.plan.taperScales = scales;
  }

  // ---------------------------------------------------------------- projection
  function project(S) {
    let c = D.plan.ctl, a = D.plan.atl;
    const out = { days: [], ctl: [], atl: [], tsb: [], mornings: {} };
    const end = horizon(S), races = allRaces(S);
    const raceOn = Object.fromEntries(races.map(r => [r.date, r]));
    const byWeek = {};
    for (const w of S.plan.weeks) {
      const r = races.find(x => mondayOf(x.date) === w.week);
      const days = r ? Math.max(1, (toD(r.date) - toD(w.week)) / DAY) : 7;   // train on the days before a race
      byWeek[w.week] = { per: weekLoad(w) / days, race: r };
    }
    const first = iso(new Date(toD(D.data_end).getTime() + DAY));
    for (let d = first; d <= end; d = iso(new Date(toD(d).getTime() + DAY))) {
      const wk = byWeek[mondayOf(d)];
      let L = wk && !(wk.race && d >= wk.race.date) ? wk.per : 0;
      if (raceOn[d]) L = d === end ? 0 : (D.plan.race_day_load[raceOn[d].kind] ?? 650);
      out.days.push(d); out.tsb.push(c - a);
      if (raceOn[d]) out.mornings[d] = { tsb: c - a, ctl: c };
      c += (L - c) / 42; a += (L - a) / 7;
      out.ctl.push(c); out.atl.push(a);
    }
    return out;
  }

  // ---------------------------------------------------------------- sessions
  function flatSteps(steps, m = 1, out = []) { for (const s of steps) { if (s.repeat) flatSteps(s.steps, m * s.repeat, out); else out.push([s, m]); } return out; }
  function stepSecs(s, sport) {
    if (s.dur_s) return s.dur_s;
    let sp = SPEED[sport];
    if (s.target.type === "pace" && D.zones.run_threshold_pace) sp = (1000 / D.zones.run_threshold_pace) * (s.target.lo + s.target.hi) / 2;
    return s.dist_m / sp;
  }
  const sessSecs = (steps, sport) => flatSteps(steps).reduce((a, [s, m]) => a + m * stepSecs(s, sport), 0);
  function hardSecs(steps, sport) {
    const cut = { hr: 0.90, power: 0.76, pace: 0.88 };
    return flatSteps(steps).reduce((a, [s, m]) => a + (s.target.type !== "none" && (s.target.lo + s.target.hi) / 2 >= cut[s.target.type] ? m * stepSecs(s, sport) : 0), 0);
  }
  const scaleReps = (steps, f) => steps.map(s => s.repeat ? { ...s, repeat: Math.max(2, Math.round(s.repeat * f)) } : s);
  const easyStep = (sport, label, secs) => ({ role: "work", label, dur_s: Math.round(secs / 60) * 60,
    target: sport === "bike" ? { type: "power", lo: 0.56, hi: 0.75 } : sport === "run" ? { type: "hr", lo: 0.85, hi: 0.89 } : { type: "none" } });
  function pickLibrary(S, sport, kinds, key, usage, wantSecs) {
    for (const kind of kinds) {
      let c = LIB.filter(w => w.sport === sport && w.kind === kind && w.est_s <= QCAP_MIN[sport] * 60);
      if (!c.length) continue;
      if (wantSecs) c = c.sort((a, b) => Math.abs(a.est_s - wantSecs) - Math.abs(b.est_s - wantSecs)).slice(0, 6);
      if (S.sessions.overrides[key]) { const o = LIB.find(w => w.id === S.sessions.overrides[key]); if (o) return o; }
      c.sort((a, b) => (usage[a.id] ?? -99) - (usage[b.id] ?? -99) || b.created.localeCompare(a.created));
      return c[0];
    }
    return null;
  }
  const PHASE_KEY = { arace: "Taper", taper: "Taper", brace: "Taper", bpre: "Taper", crace: "Build", arec: "Base", brec: "Base",
                      arebuild: "Build", brebuild: "Build", base: "Base", build: "Build", peak: "Peak" };

  function generateSessions(S) {
    const out = [], usage = {}, races = allRaces(S), tmpl = S.tmpl;
    S.plan.weeks.forEach((w, i) => {
      const ph = phaseInfo(S, i), mon = w.week;
      const phaseKey = PHASE_KEY[ph.key] || "Build", kindNow = kindForWeek(S, w.week);
      const recovered = ph.key === "arec" ? ph.prev : ph.key === "brec" ? ph.race : null;
      // after an A race, or a 70.3+ B race: no quality that week, and the first days are swim-only / rest
      const bigRecovery = !!recovered && (ph.key === "arec" || KIND_RANK[recovered.kind] >= 2);
      const recoveryWeek = ph.key === "arec" || ph.key === "brec" || (["base", "build"].includes(ph.key) && ph.local > 0 && (ph.local + 1) % 4 === 0);
      const days = DAYS.map((_, di) => iso(new Date(toD(mon).getTime() + di * DAY)));
      const race = races.find(r => days.includes(r.date));
      const raceIdx = race ? days.indexOf(race.date) : -1;
      const taperF = ph.key === "arace" ? 0.5 : ["taper", "brace"].includes(ph.key) ? 0.7 : ph.key === "crace" ? 0.85 : 1;
      for (const sp of ["swim", "bike", "run"]) {
        let budget = (+w[sp] || 0) * 3600;
        const slots = [];
        tmpl[sp].forEach((role, di) => { if (role) slots.push({ role, di }); });
        const usable = slots.filter(s => (raceIdx < 0 || s.di < raceIdx) && !(bigRecovery && ((sp === "run" && s.di < 3) || (sp === "bike" && s.di < 2))))
          .map(s => ({ ...s, role: raceIdx >= 0 && s.role === "long" ? "easy" : s.role }));
        const sessions = [];
        for (const s of usable.filter(s => s.role === "brick" && !(raceIdx > 0 && s.di === raceIdx - 1))) {
          const secs = (taperF < 1 ? 10 : 15) * 60;
          const steps = [{ role: "work", label: "Run off the bike", dur_s: secs, target: { type: "hr", lo: phaseKey === "Base" ? 0.85 : 0.90, hi: phaseKey === "Base" ? 0.89 : 0.95 } }];
          sessions.push({ date: days[s.di], sport: sp, role: "brick", name: `Run off the bike ${secs / 60}m`, steps, secs });
          budget -= secs;
        }
        for (const s of usable.filter(s => s.role === "long")) {
          const share = sp === "bike" ? 0.45 : 0.4;
          let secs = Math.min(LONG_CAP_MIN[sp][kindNow] * 60, Math.max(sp === "bike" ? 5400 : 3600, (+w[sp] || 0) * 3600 * share));
          if (recoveryWeek) secs *= 0.8;
          if (usable.some(x => x.role === "quality")) secs = Math.min(secs, Math.max(2700, budget - 2400));
          if (!recoveryWeek && raceIdx < 0) secs = Math.max(secs, LONG_FLOOR_MIN[sp][kindNow] * 60);
          secs = Math.round(secs / 900) * 900;
          if (secs > budget && !(LONG_FLOOR_MIN[sp][kindNow] >= 75 && !recoveryWeek && raceIdx < 0)) secs = Math.max(0, Math.round(budget / 900) * 900);
          if (secs < 1800) continue;
          sessions.push({ date: days[s.di], sport: sp, role: "long", name: sp === "bike" ? "Long ride" : "Long run", steps: [easyStep(sp, sp === "bike" ? "Long ride" : "Long run", secs)], secs });
          budget -= secs;
        }
        for (const s of usable.filter(s => s.role === "quality")) {
          if ((recoveryWeek && sp === "run") || bigRecovery) { s.role = "easy"; continue; }
          if (raceIdx >= 0 && s.di === raceIdx - 1) { s.role = "easy"; continue; }
          const key = `${days[s.di]}|${sp}|quality`;
          const nq = usable.filter(x => x.role === "quality").length || 1;
          const wk = pickLibrary(S, sp, QUALITY_BY_PHASE[sp][phaseKey] || ["threshold"], key, usage, Math.max(2400, budget / nq));
          if (!wk) { s.role = "easy"; continue; }
          usage[wk.id] = i;
          const steps = taperF < 1 ? scaleReps(wk.steps, taperF) : wk.steps;
          const secs = sessSecs(steps, sp);
          sessions.push({ date: days[s.di], sport: sp, role: "quality", name: wk.name, kind: wk.kind, libId: wk.id, steps, secs, key });
          budget -= secs;
        }
        if (raceIdx > 0 && sp !== "swim" && slots.some(s => s.di === raceIdx - 1)) {
          const steps = sp === "bike"
            ? [easyStep("bike", "Easy", 900), { repeat: 3, steps: [{ role: "work", label: "Race pace", dur_s: 60, target: { type: "power", lo: 0.95, hi: 1.0 } }, { role: "rest", label: "Easy", dur_s: 120, target: { type: "power", lo: 0.5, hi: 0.65 } }] }, easyStep("bike", "Easy", 300)]
            : [easyStep("run", "Easy", 600), { repeat: 4, steps: [{ role: "work", label: "Stride", dur_s: 20, target: { type: "pace", lo: 1.05, hi: 1.12 } }, { role: "rest", label: "Walk", dur_s: 60, target: { type: "none" } }] }];
          const secs = sessSecs(steps, sp);
          sessions.push({ date: days[raceIdx - 1], sport: sp, role: "openers", name: sp === "bike" ? "Openers: 3 × 1 min race pace" : "Openers: 4 strides", steps, secs });
          budget -= secs;
        }
        const fill = usable.filter(s => ["easy", "technique"].includes(s.role) && !(raceIdx > 0 && s.di === raceIdx - 1 && sp !== "swim"));
        let k = fill.length;
        while (k > 0 && budget / k < EASY_MIN[sp] * 60) k--;
        let left = budget;
        fill.slice(0, k).forEach(s => {
          const secs = Math.min(EASY_MAX[sp] * 60, Math.round(budget / k / 300) * 300);
          left -= secs;
          if (sp === "swim") {
            const key = `${days[s.di]}|swim|${s.role}`;
            const wk = pickLibrary(S, "swim", s.role === "technique" && !bigRecovery ? ["technique", "endurance"] : ["endurance"], key, usage, Math.min(secs, bigRecovery ? 2700 : secs));
            if (wk) { usage[wk.id] = i; sessions.push({ date: days[s.di], sport: sp, role: s.role, name: wk.name, kind: wk.kind, libId: wk.id, steps: wk.steps, secs: sessSecs(wk.steps, sp), key }); return; }
          }
          sessions.push({ date: days[s.di], sport: sp, role: "easy", name: `Easy ${SPORT_LABEL[sp].toLowerCase()} ${Math.round(secs / 60)}m`, steps: [easyStep(sp, "Easy", secs)], secs });
        });
        if (k === 0) left = budget;
        if (sp !== "swim" && left >= 900) {
          const q = sessions.find(x => x.role === "quality");
          if (q) {
            const add = Math.min(2700, Math.round(left / 300) * 300);
            q.steps = [...q.steps, easyStep(sp, "Extra easy", add)]; q.secs += add; q.name += ` + ${add / 60}m Z2`; left -= add;
          }
          const L = sessions.find(x => x.role === "long");
          if (L && left >= 900) {
            const room = LONG_CAP_MIN[sp][kindNow] * 60 - L.secs, add = Math.max(0, Math.min(room, Math.round(left / 900) * 900));
            if (add) { L.steps = [easyStep(sp, L.steps[0].label, L.secs + add)]; L.secs += add; left -= add; }
          }
        }
        out.push(...sessions);
      }
      tmpl.strength.forEach((role, di) => {
        const used = out.filter(s => s.sport === "strength" && s.date >= days[0] && s.date <= days[6]).length;
        if (role && used < Math.round(+w.strength || 0) && (raceIdx < 0 || di < raceIdx - 2) && !(bigRecovery && di < 3))
          out.push({ date: days[di], sport: "strength", role: "strength", name: "Strength & conditioning", steps: [{ role: "work", label: "Strength", dur_s: 2700, target: { type: "none" } }], secs: 2700 });
      });
      for (const r of races.filter(r => days.includes(r.date)))
        out.push({ date: r.date, sport: "race", role: `RACE_${r.priority}`, name: `${r.name} (${r.priority} race${r.what_if ? ", what-if" : ""})`, steps: [], secs: 0, race: r });
    });
    const order = ["race", "swim", "bike", "run", "strength"];
    out.sort((a, b) => a.date.localeCompare(b.date) || order.indexOf(a.sport) - order.indexOf(b.sport));
    return out;
  }

  // ---------------------------------------------------------------- intervals.icu workout text
  function fmtDur(sec) {
    sec = Math.round(sec);
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return (h ? h + "h" : "") + (m ? m + "m" : "") + (s ? s + "s" : "") || "0s";
  }
  const fmtDist = (m, sport) => sport !== "swim" && m >= 1000 ? `${+(m / 1000).toFixed(2)}km` : `${Math.round(m)}mtr`;
  function fmtTarget(t) {
    const r = (x) => Math.round(x * 100);
    if (t.type === "hr") return `${r(t.lo)}-${r(t.hi)}% LTHR`;
    if (t.type === "power") return `${r(t.lo)}-${r(t.hi)}%`;
    if (t.type === "pace") return `${r(t.lo)}-${r(t.hi)}% Pace`;
    return "";
  }
  // keep the coach's wording but remove anything intervals.icu would parse as a duration, distance, repeat or target
  const cleanLabel = (l) => (l || "")
    .replace(/\b\d+(\.\d+)?\s*(h|hr|hrs|m|min|mins|s|sec|secs|km|k|mtr|mi|y|yd|x|w|rpm|bpm)\b/gi, " ")
    .replace(/\d+\s*[x×]/gi, " ").replace(/\b(z\d|lthr|ftp|mmp|hr|pace|ramp|freeride)\b/gi, " ").replace(/[%'"@×\/:<>-]+/g, " ").replace(/\s+/g, " ").trim().slice(0, 40);
  function stepLine(s, sport) {
    const amount = s.dur_s ? fmtDur(s.dur_s) : fmtDist(s.dist_m, sport);
    const label = s.role === "rest" && s.target.type === "none" ? "Rest" : cleanLabel(s.label) || (s.role === "rest" ? "Recover" : s.role === "warmup" ? "Warm up" : s.role === "cooldown" ? "Cool down" : "");
    return `- ${label ? label + " " : ""}${amount} ${fmtTarget(s.target)}`.trimEnd();
  }
  function icuText(sess) {
    const lines = [];
    for (const s of sess.steps) {
      if (s.repeat) {
        if (lines.length && lines[lines.length - 1] !== "") lines.push("");
        lines.push(`${s.repeat}x`);
        for (const c of s.steps) lines.push(stepLine(c, sess.sport));
        lines.push("");
      } else lines.push(stepLine(s, sess.sport));
    }
    return lines.join("\n").replace(/\n{3,}/g, "\n\n").trim();
  }
  function humanTarget(t, sport) {
    const z = D.zones;
    if (t.type === "hr") { const l = sport === "bike" ? z.bike_lthr : z.run_lthr; return `${Math.round(t.lo * l)}–${Math.round(t.hi * l)} bpm`; }
    if (t.type === "power") return `${Math.round(t.lo * z.ftp)}–${Math.round(t.hi * z.ftp)} W`;
    if (t.type === "pace") { const p = z.run_threshold_pace; return `${fmtMin(p / t.hi)}–${fmtMin(p / t.lo)}/km`; }
    return "";
  }
  function humanText(sess) {
    const line = (s) => `${s.dur_s ? fmtDur(s.dur_s) : fmtDist(s.dist_m, sess.sport)}  ${humanTarget(s.target, sess.sport)}  ${s.label || ""}`.trim();
    const out = [];
    for (const s of sess.steps) {
      if (s.repeat) { out.push(`${s.repeat} ×`); for (const c of s.steps) out.push("   " + line(c)); }
      else out.push(line(s));
    }
    return out.join("\n");
  }
  // Workouts only: races live in intervals.icu already. `from` limits the export (e.g. next Monday).
  function buildExport(S, sessions, from) {
    const events = sessions.filter(s => s.sport !== "race" && (!from || s.date >= from)).map(s => {
      const uid = `triplan-${s.date}-${s.sport}-${s.role}`;
      const tgt = flatSteps(s.steps).map(([x]) => x.target.type).find(x => x !== "none");
      return { uid, external_id: uid, category: "WORKOUT", start_date_local: s.date + "T00:00:00", type: SPORT_TYPE[s.sport], name: s.name,
               description: icuText(s), moving_time: Math.round(s.secs), ...(tgt ? { target: { hr: "HR", power: "POWER", pace: "PACE" }[tgt] } : {}) };
    });
    const A = aRaces(S);
    return { generated: new Date().toISOString(), plan: { race: A.length ? A[0].date : null, kind: A.length ? A[0].kind : null, style: S.plan.style },
             zones: { run_lthr: D.zones.run_lthr, bike_lthr: D.zones.bike_lthr, max_hr: D.zones.max_hr, ftp: D.zones.ftp, run_threshold_pace: D.zones.run_threshold_pace },
             events };
  }

  return { createState: newState, newState, bundle, allRaces, aRaces, horizon, weekDates, syncWeeks, kindForWeek, phaseInfo, phaseOf,
           fillPlan, fillCore, project, unlockRoleChanged, resetFrom, weekHours, weekLoad, generateSessions, buildExport, icuText, humanText, hardSecs, flatSteps,
           taperOf, recentAvg, fmtDur, lph,
           constants: { BASE_HARD, TSB_BAND, TAPERS, TS, best, LIB, DT, DEFAULT_TEMPLATE, QCAP_MIN, DAYS, SPORT_LABEL, KINDS, STRENGTH_H, M } };
}

const api = { createPlanner, mondayOf, weekOffset, toD, iso, KINDS, DAYS };
if (typeof module !== "undefined" && module.exports) module.exports = api;
else root.Planner = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
