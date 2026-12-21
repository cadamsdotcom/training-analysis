// Loads report.html in headless Chrome and checks the planner end to end.
// Usage: node tests/browser_check.mjs [path/to/report.html]   (needs Google Chrome; no network)
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const report = resolve(process.argv[2] || "out/report.html");
const CH = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
if (!existsSync(CH)) { console.log("SKIP browser check: Google Chrome not found"); process.exit(0); }
if (!existsSync(report)) { console.error(`no report at ${report}; run main.py first`); process.exit(2); }
const profile = mkdtempSync(join(tmpdir(), "tri-check-"));
const port = 9400 + Math.floor(Math.random() * 400);
const chrome = spawn(CH, ["--headless=new", "--disable-gpu", `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, "about:blank"], { stdio: "ignore" });
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
setTimeout(() => { console.error("FAIL browser check timed out after 90 s"); try { chrome.kill(); } catch {} process.exit(1); }, 90000).unref();
let ws;
for (let i = 0; i < 60 && !ws; i++) { try { const t = await (await fetch(`http://127.0.0.1:${port}/json`)).json(); const p = t.find(x => x.type === "page"); if (p) ws = new WebSocket(p.webSocketDebuggerUrl); } catch {} await sleep(250); }
if (!ws) { console.error("FAIL could not connect to headless Chrome"); chrome.kill(); process.exit(1); }
if (ws.readyState !== WebSocket.OPEN) await new Promise(r => ws.addEventListener("open", r, { once: true }));
let id = 0; const pending = {}; const errors = [];
ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id && pending[d.id]) { pending[d.id](d.result); delete pending[d.id]; } if (d.method === "Runtime.exceptionThrown") errors.push(d.params.exceptionDetails.exception?.description || d.params.exceptionDetails.text); };
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending[i] = r; ws.send(JSON.stringify({ id: i, method, params })); });
const ev = async (expr) => { const r = await send("Runtime.evaluate", { expression: expr, returnByValue: true }); if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || "eval failed"); return r.result.value; };

let failed = 0;
const check = (name, ok, detail = "") => { console.log(`${ok ? "ok  " : "FAIL"} ${name}${detail ? "  (" + detail + ")" : ""}`); if (!ok) failed++; };
try {
  await send("Runtime.enable");
  await send("Page.navigate", { url: "file://" + report }); await sleep(2500);
  check("report loads without script errors", errors.length === 0, errors[0]);

  const tm = await ev(`DEFAULT_TEMPLATE`);
  const longRun = tm.run.indexOf("long");
  check("default template: no run the day after the long run", longRun < 0 || !tm.run[(longRun + 1) % 7]);
  const runs = tm.run.map(Boolean);
  check("default template: no three running days in a row", !runs.some((_, d) => [0, 1, 2].every(k => runs[(d + k) % 7])));

  // what-if season added through the page (dates relative to the data, so this works for any athlete)
  const days = (n) => `new Date(toD(D.plan.start_week).getTime() + ${n} * 86400000).toISOString().slice(0, 10)`;
  const addWhatIf = (name, offset, kind, prio) => `(() => { const f = document.querySelector('#p-whatif');
      f.querySelector('input[type=text]').value = ${JSON.stringify(name)}; f.querySelector('input[type=date]').value = ${days(offset)};
      const sel = f.querySelectorAll('select'); sel[0].value = ${JSON.stringify(kind)}; sel[1].value = ${JSON.stringify(prio)};
      [...f.querySelectorAll('button')].find(b => b.textContent === 'Try it').click(); return true; })()`;
  await ev(`localStorage.clear(); S.whatIfs = []; S.plan.weeks = []; S.plan.style = "personal"; 1`);
  await ev(addWhatIf("Test Half 70.3", 76, "70.3", "B"));      // a Sunday ~11 weeks out
  await ev(addWhatIf("Test Olympic", 118, "Olympic", "A"));    // a Sunday ~17 weeks out
  await ev(`document.querySelector('#p-fill').click(); 1`);
  const phases = await ev(`S.plan.weeks.map((w, i) => P.phaseOf(S, i))`);
  check("B race phases present", ["B taper", "B race", "Recovery", "Rebuild"].every(p => phases.some(x => x.startsWith(p))), phases.filter(x => !["Base", "Build", "Peak"].includes(x)).join(", "));
  // the last week is an A race (the what-if can share a date with a real A race in the calendar)
  check("A race is the last week", /^A race: /.test(phases.at(-1)), phases.at(-1));
  const r = await ev(`(() => { const p = P.project(S); const a = P.aRaces(S)[0]; return { tsb: p.mornings[a.date].tsb, band: P.constants.TSB_BAND[S.plan.style][a.kind] }; })()`);
  check("personal taper lands A-race morning TSB inside your band", r.tsb >= r.band[0] - 1 && r.tsb <= r.band[1] + 1, `TSB ${r.tsb.toFixed(1)}, band ${r.band}`);
  const tiles = await ev(`[...document.querySelectorAll('#p-tiles .tile .k')].map(x => x.textContent)`);
  check("race-morning tiles for A and B races", tiles.some(t => t.startsWith("A race morning")) && tiles.some(t => t.startsWith("B race morning")), tiles.join(" | "));
  const exp = await ev(`buildExport()`);
  check("export holds workouts only (races live in intervals.icu)", exp.events.every(e => e.category === "WORKOUT"));
  const uids = exp.events.map(e => e.uid);
  check("session ids are unique (pushes can't overwrite each other)", new Set(uids).size === uids.length);
  check("no zone tokens in step labels (intervals.icu would misread them)", !exp.events.some(e => /^- [^\n]*\bZ\d\b/m.test(e.description)));
  const locked = await ev(`(() => { const inp = document.querySelector('#t-plan input'); inp.value = 2.5; inp.dispatchEvent(new Event('change')); return S.plan.weeks[0].locked; })()`);
  check("editing a week locks it", locked === true);
  const saved = await ev(`localStorage.getItem('tri-plan-v3') || ''`);
  check("what-if races are never saved", saved.length > 0 && !saved.includes("Test Olympic"));
  const rt = await ev(`(() => { const b = JSON.parse(JSON.stringify(planBundle())); S.plan.weeks = []; applyBundle(b); return { n: S.plan.weeks.length, fmt: b.format, v: b.version }; })()`);
  check("plan file saves and loads", rt.n > 0 && rt.fmt === "training-analysis-plan" && rt.v === 2, JSON.stringify(rt));
  check("no script errors during scenarios", errors.length === 0, errors[0]);
} catch (e) { check("browser check ran", false, e.message); }
ws.close();
await new Promise(r => { chrome.once("exit", r); chrome.kill(); setTimeout(r, 3000); });
try { rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); } catch { /* temp dir; the OS cleans it up */ }
console.log(failed ? `${failed} check(s) failed` : "all browser checks passed");
process.exit(failed ? 1 : 0);
