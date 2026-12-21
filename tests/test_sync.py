"""sync.py conversions and the merge with exports (offline, synthetic data)."""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import load  # noqa: E402
import sync  # noqa: E402

API_ACT = {"activityId": 111, "activityName": "Morning Run", "activityType": {"typeKey": "running"},
           "startTimeLocal": "2026-12-18 06:30:00", "startTimeGMT": "2026-12-17 19:30:00",
           "duration": 3000.0, "movingDuration": 2950.0, "elapsedDuration": 3010.0, "distance": 10000.0,
           "averageSpeed": 3.39, "averageHR": 150.0, "maxHR": 170.0, "activityTrainingLoad": 120.5,
           "aerobicTrainingEffect": 3.2, "anaerobicTrainingEffect": 0.4, "elevationGain": 50.0,
           "hrTimeInZone_1": 100.0, "hrTimeInZone_3": 600.0, "parentId": None, "parent": False}


class Conversion(unittest.TestCase):
    def test_units_match_export_convention(self):
        r = sync.to_export_format(API_ACT)
        self.assertEqual(r["duration"], 3000.0 * 1000)          # ms
        self.assertEqual(r["distance"], 10000.0 * 100)          # cm
        self.assertAlmostEqual(r["avgSpeed"] * 10, 3.39)        # export avgSpeed ×10 = m/s
        self.assertEqual(r["hrTimeInZone_3"], 600000.0)
        # the export's startTimeLocal is local wall-clock encoded as a UTC epoch
        self.assertEqual(load.wallclock(r["startTimeLocal"]), dt.datetime(2026, 12, 18, 6, 30))

    def test_converted_record_loads_like_an_export_activity(self):
        with tempfile.TemporaryDirectory() as gdir:
            os.makedirs(os.path.join(gdir, "DI-Connect-Fitness"))
            export_rec = dict(sync.to_export_format(dict(API_ACT, activityId=999)))
            export_rec.pop("source")
            json.dump([{"summarizedActivitiesExport": [export_rec]}],
                      open(os.path.join(gdir, "DI-Connect-Fitness", "x_summarizedActivities.json"), "w"))
            synced = [sync.to_export_format(API_ACT), sync.to_export_format(dict(API_ACT, activityId=999))]
            acts, raw = load.load_garmin_activities(gdir, synced)
        self.assertEqual(sorted(a["id"] for a in acts), [111, 999], "duplicate of an export activity is skipped")
        a = next(x for x in acts if x["id"] == 111)
        self.assertEqual((a["sport"], round(a["dur_s"]), round(a["dist_m"]), a["load"]), ("run", 2950, 10000, 120.5))
        self.assertTrue(a["synced"])

    def test_stream_record_from_decoded_file(self):
        t = list(range(0, 3601))
        decoded = {"dist_m": 30000.0, "avg_hr": 140, "load": 88.0,
                   "stream": {"t": t, "hr": [140] * len(t), "power": [200] * len(t), "dist_m": [None] * len(t)}}
        rec = sync.stream_record(dict(API_ACT, activityType={"typeKey": "cycling"}), decoded)
        self.assertEqual(rec["sport"], "Cycling")
        self.assertEqual(rec["start"], "2026-12-18T06:30:00")
        self.assertAlmostEqual(rec["p20"], 200, delta=1)
        self.assertAlmostEqual(rec["hr20"], 140, delta=1)
        self.assertEqual(sum(rec["hr_hist"].values()), 3600)


if __name__ == "__main__":
    unittest.main()
