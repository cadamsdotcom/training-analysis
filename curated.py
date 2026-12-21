"""Curated sessions: standard, time-efficient structures in the library's step format.

Targets are fractions of your thresholds (run: threshold pace or threshold HR; bike: FTP; swim: CSS), so they
follow your zones like the library sessions do. Kinds used by the planner:
  run   hills, threshold, vo2, race-olympic, race-70.3, strides (a block appended to easy runs),
        brick-olympic, brick-70.3 (run off the bike)
  swim  css (sets at CSS), test-css
  bike  test-ftp
Test sessions are named "FTP test ..." / "CSS test ..." so the Garmin activity that follows them is recognisable.
"""
import library

EASY_RUN = {"type": "hr", "lo": 0.80, "hi": 0.89}
EASY_BIKE = {"type": "power", "lo": 0.50, "hi": 0.70}
NONE = {"type": "none"}


def pace(lo, hi):
    return {"type": "pace", "lo": lo, "hi": hi}


def power(lo, hi):
    return {"type": "power", "lo": lo, "hi": hi}


def st(role, label, target, dur=None, dist=None):
    s = {"role": role, "label": label, "target": target}
    if dur is not None:
        s["dur_s"] = dur
    else:
        s["dist_m"] = dist
    return s


def rep(n, *steps):
    return {"repeat": n, "steps": list(steps)}


def warm(mins=10):
    return st("warmup", "Warm up easy", EASY_RUN, dur=mins * 60)


def cool(mins=10):
    return st("cooldown", "Cool down easy", EASY_RUN, dur=mins * 60)


THRESHOLD = pace(0.97, 1.00)       # threshold pace (about 10K race pace for a 40-50 min 10K)
VO2 = pace(1.04, 1.08)             # about 5K effort
OLYMPIC = pace(0.95, 1.00)         # Olympic run pace off the bike
HALF = pace(0.88, 0.92)            # 70.3 run pace
STRIDE = pace(1.10, 1.20)
JOG = st("rest", "Jog", EASY_RUN, dur=120)


def run_sessions():
    S = []
    S += [
        ("hills-1", "Hill repeats 8 × 60 s", "hills",
         [warm(15), rep(8, st("work", "Hard uphill, strong form", NONE, dur=60), st("rest", "Jog back down", NONE, dur=90)), cool(10)]),
        ("hills-2", "Hill repeats 10 × 75 s", "hills",
         [warm(15), rep(10, st("work", "Hard uphill, strong form", NONE, dur=75), st("rest", "Jog back down", NONE, dur=105)), cool(10)]),
        ("thr-1", "Cruise intervals 3 × 8 min", "threshold",
         [warm(12), rep(3, st("work", "Threshold", THRESHOLD, dur=480), JOG), cool(8)]),
        ("thr-2", "Cruise intervals 4 × 8 min", "threshold",
         [warm(12), rep(4, st("work", "Threshold", THRESHOLD, dur=480), JOG), cool(8)]),
        ("thr-3", "Cruise intervals 3 × 10 min", "threshold",
         [warm(12), rep(3, st("work", "Threshold", THRESHOLD, dur=600), JOG), cool(8)]),
        ("vo2-1", "VO2 5 × 3 min", "vo2",
         [warm(15), rep(5, st("work", "5K effort", VO2, dur=180), st("rest", "Jog", EASY_RUN, dur=150)), cool(10)]),
        ("vo2-2", "VO2 4 × 4 min", "vo2",
         [warm(15), rep(4, st("work", "5K effort", VO2, dur=240), st("rest", "Jog", EASY_RUN, dur=180)), cool(10)]),
        ("race-oly-1", "Race pace 3 × 2 km (Olympic)", "race-olympic",
         [warm(12), rep(3, st("work", "Olympic race pace", OLYMPIC, dist=2000), st("rest", "Jog", EASY_RUN, dur=150)), cool(8)]),
        ("race-oly-2", "Race pace 4 × 1.5 km (Olympic)", "race-olympic",
         [warm(12), rep(4, st("work", "Olympic race pace", OLYMPIC, dist=1500), st("rest", "Jog", EASY_RUN, dur=120)), cool(8)]),
        ("race-half-1", "Race pace 3 × 10 min (70.3)", "race-70.3",
         [warm(12), rep(3, st("work", "70.3 race pace", HALF, dur=600), st("rest", "Jog", EASY_RUN, dur=120)), cool(8)]),
        ("race-half-2", "Race pace 2 × 15 min (70.3)", "race-70.3",
         [warm(12), rep(2, st("work", "70.3 race pace", HALF, dur=900), st("rest", "Jog", EASY_RUN, dur=180)), cool(8)]),
        ("strides", "Strides 6 × 20 s", "strides",
         [rep(6, st("work", "Stride, quick and relaxed", STRIDE, dur=20), st("rest", "Walk", NONE, dur=60))]),
        ("brick-oly-1", "Off the bike: 3 × 1 km at Olympic race pace", "brick-olympic",
         [rep(3, st("work", "Olympic race pace", OLYMPIC, dist=1000), st("rest", "Jog", EASY_RUN, dur=90)), st("cooldown", "Easy", EASY_RUN, dur=300)]),
        ("brick-half-1", "Off the bike: 2 × 10 min at 70.3 race pace", "brick-70.3",
         [rep(2, st("work", "70.3 race pace", HALF, dur=600), st("rest", "Jog", EASY_RUN, dur=120)), st("cooldown", "Easy", EASY_RUN, dur=300)]),
    ]
    return [(f"run-{i}", n, "run", k, steps) for i, n, k, steps in S]


def swim_sessions():
    easy = NONE
    S = [
        ("css-1", "CSS 10 × 100 m", "css",
         [st("warmup", "Easy choice", easy, dist=400), rep(4, st("work", "Build", easy, dist=50), st("rest", "Rest", NONE, dur=15)),
          rep(10, st("work", "At CSS", pace(0.99, 1.01), dist=100), st("rest", "Rest", NONE, dur=15)),
          st("cooldown", "Easy", easy, dist=200)]),
        ("css-2", "CSS 5 × 200 m", "css",
         [st("warmup", "Easy choice", easy, dist=400), rep(4, st("work", "Build", easy, dist=50), st("rest", "Rest", NONE, dur=15)),
          rep(5, st("work", "CSS + 2 s per 100", pace(0.97, 0.99), dist=200), st("rest", "Rest", NONE, dur=20)),
          st("cooldown", "Easy", easy, dist=200)]),
        ("css-3", "CSS 3 × 300 m", "css",
         [st("warmup", "Easy choice", easy, dist=400), rep(4, st("work", "Build", easy, dist=50), st("rest", "Rest", NONE, dur=15)),
          rep(3, st("work", "CSS + 3 s per 100", pace(0.96, 0.98), dist=300), st("rest", "Rest", NONE, dur=30)),
          st("cooldown", "Easy", easy, dist=200)]),
        ("css-test", "CSS test (400 + 200)", "test-css",
         [st("warmup", "Easy choice", easy, dist=400), rep(4, st("work", "Build", easy, dist=50), st("rest", "Rest", NONE, dur=15)),
          st("work", "400 all-out, even pace (press lap at the end)", NONE, dist=400), st("rest", "Easy recovery", NONE, dur=300),
          st("work", "200 all-out (press lap at the end)", NONE, dist=200), st("cooldown", "Easy", easy, dist=200)]),
    ]
    return [(f"swim-{i}", n, "swim", k, steps) for i, n, k, steps in S]


def bike_sessions():
    return [("bike-ftp-test", "FTP test (20 min)", "bike", "test-ftp",
             [st("warmup", "Easy", EASY_BIKE, dur=900),
              rep(2, st("work", "Hard", power(1.05, 1.15), dur=60), st("rest", "Easy", EASY_BIKE, dur=60)),
              st("work", "Hard, controlled", power(1.00, 1.05), dur=300), st("rest", "Easy", EASY_BIKE, dur=600),
              st("work", "20 min all-out, as even as you can", NONE, dur=1200),
              st("cooldown", "Easy", EASY_BIKE, dur=600)])]


def sessions(current_thr):
    """All curated sessions as library entries (est_s / hard_s filled in, eligible)."""
    speed = 1000 / current_thr["run_threshold_pace"] if current_thr.get("run_threshold_pace") else None
    out = []
    for sid, name, sport, kind, steps in run_sessions() + swim_sessions() + bike_sessions():
        est, hard = library.summarize(steps, sport, speed if sport == "run" else None)
        out.append({"id": f"curated-{sid}", "name": name, "sport": sport, "kind": kind, "created": "2026-12-22",
                    "source": "curated", "eligible": True, "est_s": est, "hard_s": hard, "steps": steps})
    return out
