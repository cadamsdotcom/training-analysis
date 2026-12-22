"""sync.py conversions and the merge with exports (offline, synthetic data)."""
import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import garmin_api  # noqa: E402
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


class FirstSync(unittest.TestCase):
    def test_start_from_cache_then_data_then_export_then_30_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            os.makedirs(out)
            today = dt.date(2026, 12, 21)
            self.assertEqual(sync.default_since({}, out, None, today), dt.date(2026, 11, 21), "nothing yet: 30 days")
            gdir = os.path.join(tmp, "garmin")
            os.makedirs(os.path.join(gdir, "DI-Connect-Fitness"))
            rec = sync.to_export_format(dict(API_ACT, startTimeLocal="2026-12-12 07:40:00"))
            rec.pop("source")
            json.dump([{"summarizedActivitiesExport": [rec]}], open(os.path.join(gdir, "DI-Connect-Fitness", "x_summarizedActivities.json"), "w"))
            self.assertEqual(sync.default_since({}, out, gdir, today), dt.date(2026, 12, 9), "first sync: export end - 3")
            json.dump({"data_end": "2026-12-15"}, open(os.path.join(out, "data.json"), "w"))
            self.assertEqual(sync.default_since({}, out, gdir, today), dt.date(2026, 12, 12))
            cached = {"1": sync.to_export_format(dict(API_ACT, startTimeLocal="2026-12-20 06:00:00"))}
            self.assertEqual(sync.default_since(cached, out, gdir, today), dt.date(2026, 12, 17))


class Errors(unittest.TestCase):
    def test_damaged_file_is_skipped_and_downloaded_again_next_time(self):
        def get(path, params=None, raw=False):
            return b"PK damaged zip" if raw else [API_ACT]
        day = dt.date(2026, 12, 18)
        with tempfile.TemporaryDirectory() as cache, mock.patch.object(sync.g, "get", side_effect=get) as m:
            for _ in range(2):
                _, _, failed, acts, streams = sync.sync_activities(cache, day, day)
                self.assertEqual((failed, list(acts), streams), (1, ["111"], {}))
            self.assertEqual(sum(1 for c in m.call_args_list if c.kwargs.get("raw")), 2)

    def request(self, *outcomes):
        """_request against a list of errors (from urlopen) or bodies; returns (result or error text, waits)."""
        effects = []
        for o in outcomes:
            r = mock.MagicMock()
            r.__enter__.return_value.read.side_effect = [o]   # an exception here is raised while reading the body
            effects.append(urllib.error.HTTPError("u", o, "x", {}, io.BytesIO(b"<html>")) if isinstance(o, int) else r)
        with mock.patch("urllib.request.urlopen", side_effect=effects), mock.patch("time.sleep") as sleep:
            try:
                got = garmin_api._request("GET", "/x", {})
            except garmin_api.GarminError as e:
                got = str(e)
        return got, [c.args[0] for c in sleep.call_args_list]

    def test_temporary_errors_are_retried(self):
        self.assertEqual(self.request(502, 429, TimeoutError("timed out"), b'{"ok": 1}'), ({"ok": 1}, [5, 15, 45]))
        self.assertEqual(self.request(502, 502, 502, 502), ("Garmin GET /x failed: HTTP 502", [5, 15, 45]))
        self.assertEqual(self.request(*[TimeoutError("timed out")] * 4)[0], "Garmin GET /x failed: timed out")

    def test_other_4xx_errors_are_not(self):
        for code in (400, 401, 403, 404):
            self.assertEqual(self.request(code), (f"Garmin GET /x failed: HTTP {code}", []))


if __name__ == "__main__":
    unittest.main()
