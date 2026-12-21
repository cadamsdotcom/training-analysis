"""Curated sessions, library eligibility, FTP / CSS from test sessions, FIT laps, Swim zones push."""
import datetime as dt
import glob
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import curated  # noqa: E402
import fitfile  # noqa: E402
import library  # noqa: E402
import zones  # noqa: E402


class Curated(unittest.TestCase):
    def test_kinds_and_sensible_sizes(self):
        lib = curated.sessions({"run_threshold_pace": 285})
        kinds = {(w["sport"], w["kind"]) for w in lib}
        for k in [("run", "hills"), ("run", "threshold"), ("run", "vo2"), ("run", "race-olympic"), ("run", "race-70.3"),
                  ("run", "strides"), ("run", "brick-olympic"), ("run", "brick-70.3"), ("swim", "css"),
                  ("swim", "test-css"), ("bike", "test-ftp")]:
            self.assertIn(k, kinds)
        for w in lib:
            self.assertTrue(w["eligible"])
            if w["kind"] in ("threshold", "vo2", "race-olympic", "race-70.3"):
                self.assertTrue(35 * 60 <= w["est_s"] <= 75 * 60, w["name"])
                self.assertGreaterEqual(w["hard_s"], 15 * 60, f"{w['name']}: real work, not mostly warm-up")
        cruise = next(w for w in lib if w["name"] == "Cruise intervals 4 × 8 min")
        self.assertEqual(cruise["hard_s"], 32 * 60)

    def test_test_sessions_are_named_for_detection(self):
        names = {w["kind"]: w["name"] for w in curated.sessions({})}
        self.assertRegex(names["test-ftp"], r"(?i)ftp\s*test")
        self.assertRegex(names["test-css"], r"(?i)css\s*test")

    def test_session_files_are_well_formed(self):
        """sessions/*.toml: known sport and kind, unique ids, every step complete."""
        kinds = {"run": {"hills", "threshold", "vo2", "race-olympic", "race-70.3", "strides", "brick-olympic", "brick-70.3"},
                 "swim": {"css", "test-css"}, "bike": {"test-ftp"}}
        lib = curated.sessions({"run_threshold_pace": 285})
        self.assertEqual(len({w["id"] for w in lib}), len(lib), "duplicate session id")

        def check(steps, where, depth=0):
            self.assertTrue(steps, where)
            for s in steps:
                if "repeat" in s:
                    self.assertEqual(depth, 0, f"{where}: nested repeat")
                    self.assertIsInstance(s["repeat"], int, where)
                    self.assertGreaterEqual(s["repeat"], 1, where)
                    check(s["steps"], where, depth + 1)
                    continue
                self.assertIn(s.get("role"), ("warmup", "work", "rest", "cooldown"), where)
                self.assertIsInstance(s.get("label"), str, where)
                self.assertEqual(("dur_s" in s) + ("dist_m" in s), 1, f"{where}: needs exactly one of dur_s, dist_m")
                self.assertGreater(s.get("dur_s", s.get("dist_m")), 0, where)
                t = s.get("target", {})
                self.assertIn(t.get("type"), ("hr", "pace", "power", "none"), where)
                if t["type"] != "none":
                    self.assertTrue(0.3 <= t["lo"] <= t["hi"] <= 1.6, f"{where}: target {t}")

        for w in lib:
            self.assertIn(w["sport"], kinds, w["id"])
            self.assertIn(w["kind"], kinds[w["sport"]], f"{w['id']}: unknown kind")
            check(w["steps"], w["id"])


class Eligibility(unittest.TestCase):
    def test_since_source_and_curated_runs(self):
        lib = [{"sport": "bike", "created": "2024-05-01", "source": "TrainingPeaks"},
               {"sport": "bike", "created": "2025-05-01", "source": "TrainingPeaks"},
               {"sport": "swim", "created": "2025-05-01", "source": "Garmin"},
               {"sport": "run", "created": "2025-05-01", "source": "TrainingPeaks"}]
        library.mark_eligible(lib, "2025-01-01", "TrainingPeaks", "curated")
        self.assertEqual([w["eligible"] for w in lib], [False, True, False, False])
        library.mark_eligible(lib, "", "", "library")
        self.assertTrue(all(w["eligible"] for w in lib))


def act(day, sport, name, stream):
    return {"date": day, "sport": sport, "name": name, "stream": stream}


class Tests(unittest.TestCase):
    def zs(self):
        return {"run_lthr": 170, "bike_lthr": 160, "max_hr": 190, "ftp": 237, "run_threshold_pace": 285}

    def test_ftp_from_recent_test_only(self):
        today = dt.date(2027, 3, 1)
        zs = zones.apply_tests(self.zs(), [act(dt.date(2027, 2, 1), "bike", "Sydney - FTP test (20 min)", {"p20": 260})], today)
        self.assertEqual((zs["ftp"], zs["ftp_test_date"]), (247, "2027-02-01"))
        self.assertIn("FTP test 2027-02-01", zs["ftp_source"])
        old = zones.apply_tests(self.zs(), [act(dt.date(2026, 9, 1), "bike", "FTP test", {"p20": 300})], today)
        self.assertEqual(old["ftp"], 237, "older than 120 days: keep the estimate")
        self.assertEqual(old["ftp_test_date"], "2026-09-01", "but the date still counts for scheduling")

    def test_css_from_laps(self):
        laps = [(400, 470), (0, 30), (200, 225), (0, 300), (400, 380), (0, 300), (200, 170), (200, 230)]
        zs = zones.apply_tests(self.zs(), [act(dt.date(2027, 1, 5), "swim", "Sydney - CSS test (400 + 200)", {"laps": laps})], dt.date(2027, 1, 6))
        self.assertEqual(zs["swim_css"], 105.0)   # (380 - 170) / 2
        self.assertEqual(zs["css_test_date"], "2027-01-05")

    def test_no_tests_no_change(self):
        zs = zones.apply_tests(self.zs(), [act(dt.date(2027, 1, 5), "bike", "Long ride", {"p20": 300})], dt.date(2027, 1, 6))
        self.assertEqual((zs["ftp"], zs["ftp_test_date"], zs["swim_css"]), (237, None, None))


@unittest.skipUnless(os.environ.get("TRI_RUNALYZE"), "set TRI_RUNALYZE to check lap decoding on an export file")
class Laps(unittest.TestCase):
    def test_pool_swim_laps(self):
        files = sorted(glob.glob(os.path.join(os.environ["TRI_RUNALYZE"], "activities", "202[56]", "*.fit")))
        found = 0
        for f in files[:300]:
            laps = fitfile.laps(open(f, "rb").read())
            if any(d in (100, 200, 400) for d, _ in laps):
                found += 1
                self.assertTrue(all(s >= 0 for _, s in laps))
        self.assertGreater(found, 3, "pool swims record laps with distance and time")


if __name__ == "__main__":
    unittest.main()
