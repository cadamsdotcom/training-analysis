"""Unit checks of the core calculations on synthetic data, plus an optional end-to-end rebuild.

The end-to-end test runs only when both export folders are given:
  TRI_GARMIN=<garmin export>/DI_CONNECT TRI_RUNALYZE=<runalyze export> python3 -I -m unittest discover tests
"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, HERE)
import analyze as an  # noqa: E402
import library  # noqa: E402
import load  # noqa: E402


def act(day, sport, minutes, start_hour=6, load_=50):
    start = dt.datetime.combine(day, dt.time(start_hour))
    return {"date": day, "start": start, "sport": sport, "type": sport, "dur_s": minutes * 60, "dist_m": 0,
            "load": load_, "zones3": None, "aero_te": None, "anaero_te": None, "avg_hr": None,
            "speed_ms": 0, "parent_id": None}


class Calculations(unittest.TestCase):
    def test_best_window_avg_constant_power(self):
        t = list(range(0, 3601))
        self.assertAlmostEqual(load.best_window_avg(t, [200] * len(t), 1200), 200, delta=0.5)

    def test_best_window_avg_finds_hard_block(self):
        t = list(range(0, 3601))
        p = [150 if not 1000 <= i < 2200 else 300 for i in t]
        self.assertGreater(load.best_window_avg(t, p, 1200), 290)

    def test_race_kind(self):
        self.assertEqual(load.race_kind(51.5), "Olympic")
        self.assertEqual(load.race_kind(113), "70.3")
        self.assertEqual(load.race_kind(226), "Ironman")

    def test_daily_load_ctl_rises_and_tsb_negative_under_load(self):
        d0 = dt.date(2026, 1, 5)
        acts = [act(d0 + dt.timedelta(days=k), "bike", 60, load_=100) for k in range(28)]
        tl = an.daily_load(acts, d0, d0 + dt.timedelta(days=27))
        self.assertGreater(tl["ctl"][-1], tl["ctl"][7])
        self.assertLess(tl["tsb"][-1], 0)

    def test_spearman(self):
        r, n = an.spearman(list(range(20)), list(range(20)))
        self.assertAlmostEqual(r, 1.0)
        r, _ = an.spearman(list(range(20)), list(range(20, 0, -1)))
        self.assertAlmostEqual(r, -1.0)

    def test_library_classify_time_weighted(self):
        # a short opener above threshold must not turn a threshold ride into VO2max
        steps = [{"role": "work", "dur_s": 60, "target": {"type": "power", "lo": 1.15, "hi": 1.3}},
                 {"repeat": 4, "steps": [{"role": "work", "dur_s": 480, "target": {"type": "power", "lo": 0.92, "hi": 1.0}},
                                         {"role": "rest", "dur_s": 120, "target": {"type": "power", "lo": 0.5, "hi": 0.6}}]}]
        self.assertEqual(library.classify("Ride", "bike", steps), "threshold")

    def test_default_template_from_synthetic_block(self):
        start = dt.date(2025, 1, 6)  # a Monday
        acts = []
        for w in range(12):
            mon = start + dt.timedelta(weeks=w)
            for dow, sport, mins in [(0, "swim", 60), (2, "swim", 60), (4, "swim", 60), (1, "bike", 75), (3, "bike", 75),
                                     (5, "bike", 180), (0, "run", 40), (2, "run", 40), (6, "run", 80), (1, "strength", 45)]:
                acts.append(act(mon + dt.timedelta(days=dow), sport, mins))
        t = an.default_template(acts, (start + dt.timedelta(weeks=12)).isoformat())
        tm = t["template"]
        self.assertEqual(t["long_ride_day"], "Sat")
        self.assertEqual(t["long_run_day"], "Sun")
        self.assertEqual([tm["swim"][d] != "" for d in range(7)], [True, False, True, False, True, False, False])
        for sp in ("swim", "bike", "run"):
            self.assertEqual(tm[sp].count("quality"), 1, sp)
        q = {sp: tm[sp].index("quality") for sp in ("bike", "run")}
        self.assertNotIn(4, q.values(), "no bike/run quality the day before the long ride")
        self.assertNotEqual(q["bike"], q["run"])
        self.assertTrue(tm["strength"][1])
        self.assertEqual(tm["run"][0], "", "no run the day after the Sunday long run")
        runs = [bool(x) for x in tm["run"]]
        self.assertFalse(any(all(runs[(d + k) % 7] for k in range(3)) for d in range(7)), "no three running days in a row")


@unittest.skipUnless(os.environ.get("TRI_RUNALYZE"), "set TRI_RUNALYZE to check the FIT decoder on an export file")
class FitDecoder(unittest.TestCase):
    def test_reads_garmin_load_and_records(self):
        import glob
        import fitfile
        files = sorted(glob.glob(os.path.join(os.environ["TRI_RUNALYZE"], "activities", "2026", "*.fit")))
        decoded = [fitfile.summary(open(f, "rb").read()) for f in files[:40]]
        with_load = [d for d in decoded if d and d["load"]]
        self.assertGreater(len(with_load), 10, "Garmin training load (session field 168) found in device files")
        self.assertTrue(all(len(d["stream"]["t"]) > 100 for d in with_load))


@unittest.skipUnless(os.environ.get("TRI_GARMIN") and os.environ.get("TRI_RUNALYZE"),
                     "set TRI_GARMIN and TRI_RUNALYZE to run the end-to-end rebuild")
class EndToEnd(unittest.TestCase):
    def test_rebuild_and_plan_embedding(self):
        import main
        with tempfile.TemporaryDirectory() as out:
            plan = {"format": "training-analysis-plan", "version": 1, "saved": "2026-12-18T10:00:00",
                    "plan": {"date": "2027-04-18", "kind": "Olympic", "style": "personal", "bRaces": [], "weeks": []}}
            pp = os.path.join(out, "training-plan.json")
            json.dump(plan, open(pp, "w"))
            data, acts = main.build(os.environ["TRI_GARMIN"], os.environ["TRI_RUNALYZE"], out, plan_path=pp)
            self.assertTrue(os.path.exists(os.path.join(out, "report.html")))
            self.assertGreater(len(acts), 50)
            self.assertEqual(data["saved_plan"]["plan"]["date"], "2027-04-18")
            z = data["zones"]
            self.assertTrue(150 <= z["run_lthr"] <= 195 and 140 <= z["bike_lthr"] <= z["run_lthr"])
            self.assertTrue(150 <= z["ftp"] <= 400)
            self.assertGreaterEqual(len(data["peaks"]), 2)
            self.assertGreater(len(data["library"]), 50)
            self.assertIn("template", data["plan"]["default_template"])
            self.assertTrue(data["races"], "races detected")


if __name__ == "__main__":
    unittest.main()
