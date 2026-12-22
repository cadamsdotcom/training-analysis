"""Garmin outages: retries and error messages (garmin_api), interrupted syncs (sync) and stale data (weekly).
HTTP is mocked and nothing really waits."""
import contextlib
import datetime as dt
import email.message
import email.utils
import http.client
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, HERE)
import config  # noqa: E402
import garmin_api as g  # noqa: E402
import load  # noqa: E402
import sync  # noqa: E402
import weekly  # noqa: E402

KEY, TOKEN = "key-SECRET-1", "token-SECRET-2"
CLOUDFLARE = b"""<!DOCTYPE html>
<!--[if lt IE 7]> <html class="no-js ie6 oldie" lang="en-US"> <![endif]-->
<head><title>garmin.com |
 502: Bad gateway</title></head><body>lots of markup</body></html>"""


def headers(**kw):
    m = email.message.Message()
    for k, v in kw.items():
        m[k.replace("_", "-")] = v
    return m


def http_error(code, body=b"", **kw):
    return urllib.error.HTTPError("https://garmin.invalid", code, "x", headers(**kw), io.BytesIO(body))


class Response:
    status = 200

    def __init__(self, body):
        self.body, self.headers = body, headers()

    def read(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Quiet(unittest.TestCase):
    """Mocked sleep, key and token; output captured in self.log."""
    def setUp(self):
        self.log = io.StringIO()
        self.sleep = mock.Mock()
        for p in (mock.patch.object(g.time, "sleep", self.sleep), mock.patch.object(g, "_token", TOKEN),
                  mock.patch.dict(os.environ, {"GARMIN_PERSONAL_API_KEY": KEY})):
            p.start()
            self.addCleanup(p.stop)
        for redirect in (contextlib.redirect_stdout(self.log), contextlib.redirect_stderr(self.log)):
            redirect.__enter__()
            self.addCleanup(redirect.__exit__, None, None, None)

    def waits(self):
        return [c.args[0] for c in self.sleep.call_args_list]


class Requests(Quiet):
    def call(self, *outcomes, **kw):
        """g.get() against a list of outcomes: exceptions from urlopen, or bodies (an Exception = read() fails)."""
        effects = [o if isinstance(o, urllib.error.URLError) else Response(o) for o in outcomes]
        with mock.patch.object(g.urllib.request, "urlopen", side_effect=effects) as self.urlopen:
            return g.get("/some/path", **kw)

    def failure(self, *outcomes):
        with self.assertRaises(g.GarminError) as c:
            self.call(*outcomes)
        return c.exception

    def test_temporary_failures_are_retried_with_increasing_waits(self):
        got = self.call(http_error(503), urllib.error.URLError("no route"), http_error(429), b'{"ok": 1}')
        self.assertEqual(got, {"ok": 1})
        self.assertEqual(self.waits(), [5, 15, 45])

    def test_trouble_while_reading_the_body_is_retried(self):
        got = self.call(TimeoutError("timed out"), http.client.IncompleteRead(b"x", 9), ConnectionResetError(), b"FIT", raw=True)
        self.assertEqual(got, b"FIT")

    def test_gives_up_after_three_retries(self):
        e = self.failure(*[http_error(502) for _ in range(5)])
        self.assertEqual((e.status, e.temporary, self.urlopen.call_count), (502, True, 4))
        e = self.failure(*[TimeoutError("timed out") for _ in range(5)])
        self.assertEqual((e.status, e.temporary), (None, True))

    def test_other_4xx_are_not_retried(self):
        for code in (400, 401, 403, 404):
            e = self.failure(http_error(code, b'{"message": "nope"}'))
            self.assertEqual((e.status, e.temporary, self.urlopen.call_count), (code, False, 1))
            self.assertIn("nope", str(e))
        self.assertEqual(self.waits(), [])

    def test_retry_after_is_honoured_up_to_a_cap(self):
        soon = email.utils.format_datetime(dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=60))
        self.call(http_error(429, Retry_After="30"), http_error(503, Retry_After=soon), http_error(429, Retry_After="86400"), b"{}")
        first, second, third = self.waits()
        self.assertEqual((first, third), (30, g.RETRY_AFTER_CAP))
        self.assertAlmostEqual(second, 60, delta=5)
        self.sleep.reset_mock()
        self.call(http_error(429, Retry_After="soon"), b"{}")
        self.assertEqual(self.waits(), [5], "unreadable header: normal wait")

    def test_html_error_page_is_reduced_to_title_and_ray(self):
        e = self.failure(*[http_error(502, CLOUDFLARE, Content_Type="text/html", cf_ray="abc123-SYD") for _ in range(4)])
        self.assertEqual(str(e), 'Garmin GET /some/path failed: HTTP 502 "garmin.com | 502: Bad gateway" (cf-ray abc123-SYD)')
        e = self.failure(http_error(403, b"<html><body>no title</body></html>"))
        self.assertEqual(str(e), "Garmin GET /some/path failed: HTTP 403")

    def test_html_page_served_as_success_is_a_temporary_failure(self):
        self.assertTrue(self.failure(*[CLOUDFLARE] * 4).temporary)

    def test_key_and_token_are_never_shown(self):
        e = self.failure(http_error(400, f"{'x' * 295}{TOKEN} {KEY}".encode()))
        self.assertNotIn("SECRET", str(e))
        self.assertNotIn("toke", str(e), "not even cut in half")
        self.failure(*[http_error(500, f"<title>{KEY} {TOKEN}</title>".encode(), Content_Type="text/html") for _ in range(4)])
        self.assertNotIn("SECRET", self.log.getvalue())
        with mock.patch.object(g, "_token", TOKEN + "\nx"), self.assertRaises(g.GarminError) as c:
            g.get("/some/path")   # http.client rejects the header before connecting, quoting it
        self.assertNotIn("SECRET", str(c.exception))
        self.assertFalse(c.exception.temporary)

    def test_missing_key_is_not_temporary(self):
        with mock.patch.object(g, "_token", None), mock.patch.dict(os.environ):
            del os.environ["GARMIN_PERSONAL_API_KEY"]
            self.assertFalse(self.failure().temporary)


def activity(i, days_ago, sport="running"):
    day = (dt.date.today() - dt.timedelta(days=days_ago)).isoformat()
    return {"activityId": i, "activityType": {"typeKey": sport}, "startTimeLocal": f"{day} 06:30:00"}


DECODED = {"dist_m": 1000.0, "avg_hr": 140, "load": 50.0, "stream": {"t": [0, 1], "hr": [140, 140], "power": [0, 0]}}


def down(status=502, temporary=True):
    return g.GarminError(f"Garmin GET /x failed: HTTP {status}", status, temporary)


class FakeGarmin:
    """Stands in for garmin_api.get. fail: {substring of the path: GarminError}."""
    def __init__(self, acts):
        self.acts, self.fail, self.calls = acts, {}, []

    def get(self, path, params=None, raw=False):
        self.calls.append((path, params))
        for part, error in self.fail.items():
            if part in path:
                raise error
        if "activities/search" in path:
            hits = [a for a in self.acts if params["startDate"] <= a["startTimeLocal"][:10] <= params["endDate"]]
            return hits[params["start"]:params["start"] + params["limit"]]
        if raw:
            return b"file " + path.rsplit("/", 1)[1].encode()
        if "dailysummaries" in path:
            return {"data": [{"calendarDate": params["endDate"], "heartRate": {"restingValue": 47}}]}
        return None

    def downloads(self):
        return [int(p.rsplit("/", 1)[1]) for p, _ in self.calls if "download-service" in p]


class SyncCase(Quiet):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = os.path.join(tmp.name, "out")
        self.cache = os.path.join(self.out, "cache", "garmin")
        self.garmin = FakeGarmin([activity(1, 25), activity(2, 20), activity(3, 10), activity(4, 0)])
        for p in (mock.patch.object(sync.g, "get", self.garmin.get), mock.patch.object(config, "GARMIN_EXPORT", None),
                  mock.patch.object(sync.fitfile, "summary", lambda raw: DECODED)):
            p.start()
            self.addCleanup(p.stop)

    def run_sync(self, *args):
        self.garmin.calls.clear()
        return sync.run([self.out, *args])

    def cached(self, name):
        with open(os.path.join(self.cache, name)) as f:
            return json.load(f)

    def stale(self):
        return load.garmin_stale(self.out)


class InterruptedSync(SyncCase):
    def interrupted(self, *args):
        with self.assertRaises(g.GarminError) as c:
            self.run_sync(*args)
        return c.exception

    def test_failed_downloads_keep_the_rest_and_are_retried_however_old(self):
        self.garmin.fail = {"activity/1": down(), "activity/3": down()}
        self.assertTrue(self.interrupted().temporary)
        self.assertEqual(sorted(self.cached("activities.json")), ["1", "2", "3", "4"])
        self.assertEqual(sorted(self.cached("streams.json")), ["2", "4"], "the others still arrive")
        self.assertTrue(self.cached("wellness.json")["rhr"])
        self.assertTrue(self.stale())
        # activity 4 is from today, so the usual 3-day overlap alone would never reach 1 and 3 again
        self.garmin.fail = {}
        self.run_sync()
        self.assertEqual(self.garmin.downloads(), [1, 3])
        self.assertEqual(sorted(self.cached("streams.json")), ["1", "2", "3", "4"])
        self.assertIsNone(self.stale())
        self.run_sync()
        self.assertEqual(self.garmin.calls[0][1]["startDate"], (dt.date.today() - dt.timedelta(days=3)).isoformat())

    def test_outage_during_wellness_keeps_activities_and_refetches_the_missed_days(self):
        self.garmin.fail = {"hrv-service": down()}
        self.interrupted()
        self.assertEqual(len(self.cached("streams.json")), 4)
        first_start = self.garmin.calls[0][1]["startDate"]
        self.interrupted("--since", dt.date.today().isoformat())   # a later --since doesn't skip them
        self.garmin.fail = {}
        self.run_sync()
        self.assertEqual(next(p for x, p in self.garmin.calls if "dailysummaries" in x)["startDate"], first_start)

    def test_outage_in_the_activity_list_does_not_move_the_start(self):
        self.garmin.acts = [activity(i, 0) for i in range(100, 200)] + [activity(1, 25)]
        real = self.garmin.get

        def second_page_fails(path, params=None, raw=False):
            if params and params.get("start") == 100:
                raise down()
            return real(path, params, raw)
        with mock.patch.object(sync.g, "get", second_page_fails):
            self.interrupted()
        self.run_sync()
        self.assertIn("1", self.cached("streams.json"))

    def test_rejected_key_during_downloads_stops_but_keeps_finished_files(self):
        self.garmin.fail = {"activity/2": down(401, False)}
        self.assertEqual(self.interrupted().status, 401)
        self.assertEqual(sorted(self.cached("streams.json")), ["1"])

    def test_activity_without_a_file_is_not_a_failure(self):
        self.garmin.fail = {"activity/1": down(404, False)}
        self.run_sync()
        self.assertIsNone(self.stale())

    def test_damaged_file_is_not_cached_and_does_not_stop_the_sync(self):
        with mock.patch.object(sync.fitfile, "summary", side_effect=sync.fitfile.zipfile.BadZipFile("cut short")):
            self.run_sync()
        self.assertEqual(os.listdir(os.path.join(self.cache, "fit")), [])

    def test_stale_since_the_last_complete_sync(self):
        self.run_sync()
        ok = self.cached("sync.json")["last_ok"]
        self.garmin.fail = {"/": down()}
        for _ in range(2):
            self.interrupted()
        self.assertEqual(self.stale(), f"Garmin data is stale. Last complete sync: {ok[:16].replace('T', ' ')}.")

    def test_stale_before_any_recorded_sync(self):
        self.garmin.fail = {"/": down()}
        self.interrupted()
        self.assertIn("not recorded", self.stale())

    def test_running_sync_directly_exits_non_zero_when_garmin_fails(self):
        for fail in ({"/": down()}, {"activity/3": down()}, {"hrv-service": down()}, {"/": down(401, False)}):
            self.garmin.fail = fail
            with self.assertRaises(SystemExit) as c:
                sync.main([self.out])
            self.assertNotIn(c.exception.code, (0, None))
        self.garmin.fail = {}
        self.assertIsNone(sync.main([self.out]))


class StaleWeekly(SyncCase):
    """weekly.py with the real sync and sync status; races, rebuild, planner and push are mocked."""
    def setUp(self):
        super().setUp()
        state = os.path.join(os.path.dirname(self.out), "state")
        paths = {"DATA": self.out, "SITE": self.out, "STATE": state, "PLAN_FILE": os.path.join(state, "training-plan.json"),
                 "PROPOSALS_FILE": os.path.join(state, "proposals.json"), "PAUSE_FILE": os.path.join(state, "PAUSE"),
                 "REPLAN_REQUEST_FILE": os.path.join(state, "replan-request.json"),
                 "REPLAN_DONE_FILE": os.path.join(state, "replan-done.json")}
        monday = weekly.next_monday()
        self.week = (monday - dt.timedelta(days=7)).isoformat()
        summary = {"from": monday.isoformat(), "data_end": self.week, "ctl_now": 50, "races": [], "next_week": []}
        self.races = mock.Mock(return_value=({"races": []}, [], {}))
        self.rebuild = mock.Mock(side_effect=lambda argv: {
            "data_end": self.week, "zones": {}, "weeks": [self.week], "wellness_daily": {},
            "features": [{"total_h": 1.0, "z_low": 1, "z_mid": 0, "z_high": 0}], "garmin_stale": load.garmin_stale(self.out)})
        self.real_push = weekly.push.push_plan
        self.notify, self.push = mock.Mock(), mock.Mock()
        for p in [mock.patch.object(config, k, v) for k, v in paths.items()] + [
                mock.patch.object(weekly, "ZONES_PUSHED", os.path.join(state, "zones-pushed.json")),
                mock.patch.object(weekly.races, "fetch", self.races), mock.patch.object(weekly.rebuild, "main", self.rebuild),
                mock.patch.object(weekly, "run_planner", mock.Mock(return_value=("export.json", summary))),
                mock.patch.object(weekly, "notify", self.notify), mock.patch.object(weekly.push, "push_plan", self.push),
                mock.patch.object(weekly.push, "sync_zones", mock.Mock())]:
            p.start()
            self.addCleanup(p.stop)
        weekly.write_json(config.PLAN_FILE, {"plan": {"weeks": [
            {"week": self.week, "swim": 1, "bike": 5, "run": 2, "strength": 1, "hard": 16}]}})

    def page(self):
        with open(os.path.join(self.out, "weekly", "latest.html")) as f:
            return f.read()

    def test_refresh_carries_on_through_an_outage_and_recovers(self):
        self.garmin.fail = {"/": down()}
        self.assertEqual(weekly.main(["--refresh"]), 0)
        self.races.assert_called_once()
        self.rebuild.assert_called_once()
        self.assertTrue(self.stale())
        self.garmin.fail = {}
        self.assertEqual(weekly.main(["--refresh"]), 0)
        self.assertIsNone(self.stale())

    def test_refresh_fails_on_errors_you_have_to_fix(self):
        for e in (down(401, False), down(403, False), down(400, False), g.GarminError("Set GARMIN_PERSONAL_API_KEY")):
            self.garmin.fail = {"/": e}
            with self.assertRaises(SystemExit) as c:
                weekly.main(["--refresh"])
            self.assertEqual(c.exception.code, str(e))   # a message exits with 1
        self.garmin.fail = {"activity/1": down(403, False)}
        with self.assertRaises(SystemExit):
            weekly.main(["--refresh"])
        self.rebuild.assert_not_called()

    def test_weekly_skips_suggestions_while_stale_and_says_so(self):
        self.garmin.fail = {"/": down()}
        self.assertEqual(weekly.main(["--weekly"]), 0)
        self.assertEqual(weekly.read_json(config.PROPOSALS_FILE, None), [])
        self.push.assert_called_once()
        message = self.notify.call_args.args[1]
        for text in (self.page(), message):
            self.assertIn("Garmin data is stale", text)
            self.assertRegex(text, "Skipped this week.*suggestions")
        self.garmin.fail = {}
        self.assertEqual(weekly.main(["--weekly"]), 0)
        self.assertEqual([p["kind"] for p in weekly.read_json(config.PROPOSALS_FILE, [])], ["repeat"], "fresh data: same week, proposed")
        self.assertNotIn("stale", self.page())

    def test_replans_go_ahead_with_a_note(self):
        self.garmin.fail = {"/": down()}
        weekly.write_json(config.REPLAN_REQUEST_FILE, {"id": "abc"})
        self.races.return_value = ({"races": []}, [], {"removed": [{"name": "Bay 70.3"}]})
        for mode in ("--replan", "--replan-request", "--refresh"):
            self.push.reset_mock()
            self.assertEqual(weekly.main([mode]), 0)
            self.push.assert_called_once()
            self.assertIn("Garmin data is stale", self.notify.call_args.args[1], mode)


    def test_stale_runs_push_only_the_next_7_days(self):
        """The real push code: with stale data the plan starts in the past, but the push window doesn't."""
        today, export, sent = dt.date.today(), os.path.join(self.out, "export.json"), []
        day = lambda k: (today + dt.timedelta(days=k)).isoformat()  # noqa: E731
        weekly.write_json(export, {"plan": {}, "events": [
            {"external_id": f"triplan-{day(k)}-run-easy", "category": "WORKOUT", "type": "Run", "name": "Easy", "description": "",
             "moving_time": 1800, "start_date_local": day(k) + "T00:00:00"} for k in range(-10, 21)]})

        def api(method, path, body=None, query=""):
            if method == "POST":
                sent.extend(e["start_date_local"][:10] for e in body)
                return body
        summary = weekly.run_planner.return_value[1]
        self.garmin.fail = {"/": down()}
        self.races.return_value = ({"races": []}, [], {"removed": [{"name": "Bay 70.3"}]})
        with mock.patch.object(weekly, "run_planner", mock.Mock(return_value=(export, summary))), \
                mock.patch.object(weekly.push, "push_plan", self.real_push), mock.patch.object(weekly.push, "api", api), \
                mock.patch.object(config, "PUSHED_FILE", os.path.join(config.STATE, "pushed.json")), \
                mock.patch.object(weekly, "next_monday", lambda: today + dt.timedelta(days=1)):   # a Sunday
            for mode in ("--weekly", "--replan", "--refresh"):
                sent.clear()
                self.assertEqual(weekly.main([mode]), 0)
                self.assertEqual(sorted(sent), [day(k) for k in range(1, 8)], mode)


class ReportBanner(unittest.TestCase):
    def test_template_shows_the_stale_text(self):
        with open(os.path.join(HERE, "template.html")) as f:
            page = f.read()
        self.assertRegex(page, r'id="garmin-banner" hidden')
        self.assertTrue(re.search(r'"#garmin-banner"\)\.textContent = D\.garmin_stale', page))


if __name__ == "__main__":
    unittest.main()
