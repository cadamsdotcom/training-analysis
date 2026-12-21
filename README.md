# training-analysis

A self-coaching tool for triathletes. It reads your training history from Garmin (and optionally
Runalyze), finds when you were fittest and what training preceded it, estimates your zones from the
data, and plans a season of A/B/C races. Each week it can reassess your fitness and recovery and push
the next 7 days of structured workouts to [intervals.icu](https://intervals.icu), which forwards them
to Garmin Connect and Wahoo.

- Python 3.9+ standard library only; Node 18+ for the planner command line and its tests.
- Everything personal (exports, caches, the plan, API keys) stays in git-ignored folders.
- Licence: GPL-3.0-or-later (see `LICENSE`).

## Setup

1. Request your data exports: Garmin Connect → Account → Export your data (the `DI_CONNECT` folder),
   and optionally a Runalyze GDPR backup. They're used for history only.
2. `cp .env.example .env`, `chmod 600 .env`, then fill in:
   - `TRI_GARMIN_EXPORT`, `TRI_RUNALYZE_EXPORT`: the export folders
   - `GARMIN_PERSONAL_API_KEY`: Garmin Connect web → Personal API Key (read-only; for new data)
   - `INTERVALS_API_KEY`: intervals.icu → Settings → Developer Settings (for races and pushing workouts)
3. In intervals.icu → Settings → Connections, connect Garmin (and Wahoo) and tick "Upload planned workouts".

## Use

    python3 -I weekly.py --refresh            # sync new Garmin data, fetch races, rebuild out/report.html
    python3 -I weekly.py --weekly --dry-run   # reassess and show what next week would be; nothing pushed
    python3 -I weekly.py --weekly             # ... and push next week's workouts
    python3 -I weekly.py --replan             # redo the plan from tomorrow and push the next 7 days

Open `out/report.html` (or serve it with `server.py`, which lets the page save your plan).

**Races** live in your intervals.icu calendar. Add them as **A race, B race or C race** events and put the
distance in the name: `sprint`, `standard`/`olympic`, `70.3`, `ironman`/`im` (case-insensitive, whole words;
`70.3` wins over `ironman`, so "IRONMAN 70.3 Sunshine Coast" works). If a name has no distance word,
the weekly run stops before changing anything and tells you which race to rename. The planner builds to
each A race in turn (recovery and rebuild after each), with mini-tapers for B races and a lighter week for
C races. In the report you can add "what-if" races to experiment; they're never saved.

**Where things are edited** (one place each):

| Information | Source of truth | Edit it in |
|---|---|---|
| Races (date, A/B/C, distance) | intervals.icu calendar | intervals.icu |
| Your intent: weekly hours, locked weeks, taper style, weekly template, workout swaps | `training-plan.json` (state folder) | the report's planner |
| What you did, recovery | Garmin | your watch |
| Sessions (the workouts) | generated from the above | nowhere: intervals.icu, Garmin and Wahoo hold copies |

Workouts in intervals.icu are **output only**: inside a push window, a session changed or deleted there is
replaced. To change a session, swap it in the planner, or edit the week (which locks it). Today's sessions
are never touched, so changing or skipping today's workout in intervals.icu is always safe.

**Pushing** never programs more than 7 days at once, never touches today or the past, and is idempotent:
unchanged sessions aren't re-sent. A file named `PAUSE` in the state folder stops all pushing.

**Replanning** from tomorrow: `weekly.py --replan [--days N] [--fresh]`, or the Replan / Start fresh buttons in
the report when it's served by `server.py`. It refills the plan and pushes the next N (1-7) days. **Start
fresh** also unlocks every week and clears workout swaps from tomorrow. The daily `--refresh` replans
automatically when the race calendar changed (a race added, removed, moved, or its priority or distance
changed; renames don't count), unlocking locked weeks whose role changed (e.g. a locked week that's now a
race week). Locks are the only way to tell any refill to leave a week alone.

**Weekly reassessment** (automatic): refills unlocked weeks from your actual fitness, keeps each A-race
taper aimed at your race-morning form target, and updates zones in intervals.icu when your data moves them.
**Proposals** (need your approval on the summary page or in the notification): a recovery week when HRV
is below your usual range and resting HR is up 3+ bpm on 3 of the last 5 days; repeating a week when you
did under 60% of it. Weeks you edit in the planner are locked so refills keep them.

## Configuration

Environment variables or `.env` (see `.env.example`): `TRI_GARMIN_EXPORT`, `TRI_RUNALYZE_EXPORT`,
`TRI_DATA` (caches, `data.json`; default `./out`), `TRI_SITE` (served files; default `TRI_DATA`),
`TRI_STATE` (plan, push history, race cache, proposals; default `./state`; the only folder worth
backing up), `NTFY_URL` (notifications), `TRI_PUBLIC_URL` (links in notifications).

## Files

| File | What it does |
|---|---|
| `weekly.py` | Orchestrator: `--refresh`, `--weekly`, `--replan`, `--replan-request`, `--apply-approvals` |
| `sync.py` | Pulls new Garmin activities, FIT files and daily metrics (Garmin Personal API, read-only) |
| `races.py` | Fetches A/B/C races from intervals.icu; reads the distance from the name |
| `main.py` | Rebuilds `data.json` and `report.html` from the exports plus synced data |
| `load.py`, `analyze.py`, `zones.py`, `library.py` | Loading, analysis, zones, workout library |
| `planner.js` | Planner core (season, tapers, projection, sessions, export), shared by the page and `plan_cli.mjs` |
| `plan_cli.mjs` | Runs the planner headless for the weekly job |
| `report.py`, `template.html` | The interactive report |
| `push.py` | Pushes a 7-day window of workouts to intervals.icu; syncs thresholds (`--zones`) |
| `server.py` | Tiny web server: serves the report, saves the plan, records approvals and replan requests (no secrets) |
| `garmin_api.py`, `fitfile.py` | Garmin Personal API client; stdlib FIT decoder (session totals incl. Garmin load, per-second records) |
| `config.py`, `envfile.py` | Paths and `.env` loading |
| `tests/`, `run_tests.sh` | Python and Node tests, plus a headless-Chrome check of the report |

## How the numbers are derived

- **Activities**: the Garmin export's activity summaries are the master list (load, HR zones, VO2max);
  new activities come from the Garmin Personal API in the same format, with Garmin's own training load
  read from each FIT file. Runalyze streams add best 5/20/60-min power, HR histograms, and sessions missing
  from Garmin (load estimated; anything overlapping a Garmin activity in time is skipped).
- **Races** (history): Garmin multisport files, plus same-day open-water swim → ride → run chains with
  ≤20-min gaps.
- **Fitness**: composite index = mean z-score of run VO2max, run efficiency, bike top-2 20-min power and
  pool swim pace. Peaks must also have CTL ≥ the long-run median.
- **Zones**: threshold HR = median of your 5 best 20-min HR efforts (18 months), run and bike separately,
  ignoring implausible HR. FTP = 95% of the median top-3 20-min powers (12 months) or best 60-min power.
  Threshold pace from Garmin's 10K prediction. Friel HR / pace zones, Coggan power zones.
- **Tapers**: past races scored against fitness at the time (run pace vs prediction, run HR vs threshold);
  the better half's race-morning TSB band is the target for the "Your pattern" taper.
- **Planner load**: load/hour = a + b × hard fraction per sport, fitted on your runs and rides and
  calibrated to your best block. Race days count as your median race-day load.
- **Sessions**: quality sessions come from your Garmin workout library (e.g. a past coach's sessions),
  re-scaled to your current thresholds; easy, long, run-off-the-bike and opener sessions are generated.
  The default weekly template comes from your best block, spreading hard days, with no run the day after
  the long run and no three running days in a row.

## Tests

    ./run_tests.sh              # Python + Node + headless Chrome (needs Google Chrome)
    ./run_tests.sh --headless   # Python + Node only
    TRI_GARMIN=<garmin>/DI_CONNECT TRI_RUNALYZE=<runalyze> ./run_tests.sh   # adds an end-to-end rebuild

No test uses the network. The Node planner tests use a synthetic athlete.

## Garmin API spec

Garmin documents the Personal API on a Swagger page; its spec isn't redistributed here. To keep a local
copy, open the Swagger docs page in Garmin's developer portal and save the OpenAPI JSON to `docs/`
(git-ignored).
