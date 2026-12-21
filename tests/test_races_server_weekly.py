"""races.py (distance words, alerts, cache), server.py (plan, proposals, file serving) and weekly.py rules."""
import datetime as dt
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, HERE)
import config  # noqa: E402
import races  # noqa: E402


class TempState(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._cfg = {k: getattr(config, k) for k in ("STATE", "RACES_FILE", "PLAN_FILE", "PROPOSALS_FILE", "APPROVALS_FILE")}
        config.STATE = self.tmp.name
        config.RACES_FILE = os.path.join(self.tmp.name, "races.json")
        config.PLAN_FILE = os.path.join(self.tmp.name, "training-plan.json")
        config.PROPOSALS_FILE = os.path.join(self.tmp.name, "proposals.json")
        config.APPROVALS_FILE = os.path.join(self.tmp.name, "approvals.json")

    def tearDown(self):
        for k, v in self._cfg.items():
            setattr(config, k, v)
        self.tmp.cleanup()


class Races(TempState):
    def test_distance_words(self):
        cases = {"Harbour Olympic": "Olympic", "Bay 70.3": "70.3", "Coast Ironman": "Ironman",
                 "Club SPRINT": "Sprint", "Standard distance tri": "Olympic", "IM Northport": "Ironman",
                 "IRONMAN 70.3 Sunshine Coast": "70.3"}
        for name, kind in cases.items():
            self.assertEqual(races.parse_kind(name)[0], kind, name)
        self.assertIsNone(races.parse_kind("Bay Classic")[0])
        self.assertIsNone(races.parse_kind("Sprint and Olympic double")[0])
        self.assertIsNone(races.parse_kind("Swim 1700m")[0], "no partial-word matches")
        self.assertIsNone(races.parse_kind("Imperial Duathlon")[0], "'im' must be a whole word")

    def test_only_race_events_and_not_our_own(self):
        evs = [{"category": "RACE_A", "name": "A Olympic", "start_date_local": "2027-04-18T00:00:00", "id": 1},
               {"category": "WORKOUT", "name": "Olympic prep", "start_date_local": "2027-04-10T00:00:00"},
               {"category": "RACE_B", "name": "B 70.3", "start_date_local": "2027-03-07T00:00:00", "uid": "triplan-x"},
               {"category": "RACE_C", "name": "C Sprint", "start_date_local": "2027-02-01T00:00:00", "id": 3}]
        got, problems = races.to_races(evs)
        self.assertEqual([(r["priority"], r["kind"]) for r in got], [("C", "Sprint"), ("A", "Olympic")])
        self.assertEqual(problems, [])

    def test_alert_is_short_and_lists_the_words(self):
        _, problems = races.to_races([{"category": "RACE_B", "name": "Bay Classic", "start_date_local": "2027-03-07T00:00:00"}])
        text = races.alert_text(problems)
        self.assertIn('"Bay Classic" (B, 7 Mar)', text)
        self.assertIn("sprint · standard/olympic · 70.3 · ironman/im", text)
        self.assertLessEqual(len(text.splitlines()), 2)

    def test_problem_keeps_last_good_list(self):
        races.write_cache({"fetched": "x", "races": [{"date": "2027-04-18", "name": "Good Olympic", "kind": "Olympic", "priority": "A"}]})
        orig = races.push.api
        races.push.api = lambda *a, **k: [{"category": "RACE_A", "name": "No distance", "start_date_local": "2027-05-01T00:00:00"}]
        try:
            cache, problems, changes = races.fetch(dt.date(2027, 1, 1))
        finally:
            races.push.api = orig
        self.assertEqual(changes, {})
        self.assertEqual(len(problems), 1)
        self.assertEqual(cache["races"][0]["name"], "Good Olympic")
        self.assertIn("No distance", cache["error"])

    def test_unreachable_uses_cache_and_says_so(self):
        races.write_cache({"fetched": "2026-12-20T10:00:00", "races": [{"date": "2027-04-18", "name": "Cached Olympic", "kind": "Olympic", "priority": "A"}]})
        orig = races.push.api

        def boom(*a, **k):
            raise urllib.error.URLError("no route")
        races.push.api = boom
        try:
            cache, problems, changes = races.fetch(dt.date(2027, 1, 1))
        finally:
            races.push.api = orig
        self.assertEqual((problems, changes), ([], {}))
        self.assertTrue(cache["stale"])
        self.assertEqual(cache["races"][0]["name"], "Cached Olympic")
        self.assertIn("unreachable", cache["error"])


class RaceChanges(TempState):
    A = {"date": "2027-04-18", "name": "Harbour Olympic", "kind": "Olympic", "priority": "A", "icu_id": 1}
    B = {"date": "2027-03-07", "name": "Bay 70.3", "kind": "70.3", "priority": "B", "icu_id": 2}

    def test_diff_kinds(self):
        self.assertEqual(races.diff([self.A], [self.A]), {})
        self.assertEqual(races.diff([self.A], [{**self.A, "name": "Harbour Olympic (renamed)"}]), {}, "renames don't count")
        d = races.diff([self.A], [self.A, self.B])
        self.assertEqual([r["name"] for r in d["added"]], ["Bay 70.3"])
        d = races.diff([self.A, self.B], [{**self.A, "date": "2027-04-25"}, {**self.B, "priority": "C"}])
        self.assertEqual(d["moved"][0]["from"], "2027-04-18")
        self.assertEqual(d["changed"][0]["was"], "B 70.3")
        self.assertIn("moved Harbour Olympic to 25 Apr", races.diff_text(d))
        self.assertEqual([r["name"] for r in races.diff([self.A, self.B], [self.A])["removed"]], ["Bay 70.3"])

    def test_fetch_reports_changes_and_keeps_previous(self):
        races.write_cache({"fetched": "x", "races": [self.A]})
        orig = races.push.api
        races.push.api = lambda *a, **k: [
            {"category": "RACE_A", "name": "Harbour Olympic", "start_date_local": "2027-04-18T00:00:00", "id": 1},
            {"category": "RACE_B", "name": "Bay 70.3", "start_date_local": "2027-03-07T00:00:00", "id": 2}]
        try:
            cache, problems, changes = races.fetch(dt.date(2027, 1, 1))
        finally:
            races.push.api = orig
        self.assertEqual([r["name"] for r in changes["added"]], ["Bay 70.3"])
        self.assertEqual([r["name"] for r in cache["previous"]], ["Harbour Olympic"])

    def test_refresh_replans_only_when_the_calendar_changed(self):
        import weekly
        calls = []
        orig = (weekly.refresh, weekly.replan)
        weekly.replan = lambda **k: calls.append(k) or 0
        try:
            weekly.refresh = lambda: ({}, {}, [], {})
            self.assertEqual(weekly.main(["--refresh"]), 0)
            self.assertEqual(calls, [])
            weekly.refresh = lambda: ({}, {}, [], {"added": [self.B], "removed": [], "moved": [], "changed": []})
            self.assertEqual(weekly.main(["--refresh"]), 0)
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0]["prev_races"])
            self.assertIn("added Bay 70.3", calls[0]["reason"])
        finally:
            weekly.refresh, weekly.replan = orig

    def test_replan_request_handled_once(self):
        import weekly
        config.REPLAN_REQUEST_FILE = os.path.join(self.tmp.name, "replan-request.json")
        config.REPLAN_DONE_FILE = os.path.join(self.tmp.name, "replan-done.json")
        json.dump({"id": "abc", "days": 3, "fresh": True}, open(config.REPLAN_REQUEST_FILE, "w"))
        calls = []
        orig = (weekly.refresh, weekly.replan)
        weekly.refresh = lambda: ({}, {}, [], {})
        weekly.replan = lambda **k: calls.append(k) or 0
        try:
            weekly.replan_request()
            weekly.replan_request()
        finally:
            weekly.refresh, weekly.replan = orig
        self.assertEqual(len(calls), 1)
        self.assertEqual((calls[0]["days"], calls[0]["fresh"]), (3, True))


class Server(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.site = os.path.join(self.tmp.name, "site")
        self.state = os.path.join(self.tmp.name, "state")
        os.makedirs(self.site)
        os.makedirs(self.state)
        open(os.path.join(self.site, "report.html"), "w").write("<h1>report</h1>")
        open(os.path.join(self.state, "secret.txt"), "w").write("nope")
        import server
        self.srv_mod = server
        server.SITE, server.STATE = self.site, self.state
        server.PLAN = os.path.join(self.state, "training-plan.json")
        server.PROPOSALS = os.path.join(self.state, "proposals.json")
        server.APPROVALS = os.path.join(self.state, "approvals.json")
        self.httpd = server.make_server(0, "127.0.0.1")
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def req(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_serves_report_and_blocks_traversal(self):
        self.assertEqual(self.req("GET", "/report.html"), (200, b"<h1>report</h1>"))
        self.assertEqual(self.req("GET", "/../state/secret.txt")[0], 404)
        self.assertEqual(self.req("GET", "/%2e%2e/state/secret.txt")[0], 404)

    def test_plan_round_trip_and_stale_write_rejected(self):
        plan = {"format": "training-analysis-plan", "version": 2, "plan": {"style": "personal", "weeks": []}}
        code, body = self.req("PUT", "/api/plan", plan, {"If-Match": "*"})
        self.assertEqual(code, 200)
        mod = json.loads(body)["modified"]
        code, body = self.req("GET", "/api/plan")
        self.assertEqual(json.loads(body)["plan"]["modified"], mod)
        self.assertEqual(self.req("PUT", "/api/plan", plan, {"If-Match": "2000-01-01T00:00:00"})[0], 409)
        self.assertEqual(self.req("PUT", "/api/plan", plan, {"If-Match": mod})[0], 200)
        self.assertEqual(self.req("PUT", "/api/plan", {"plan": "nope"})[0], 400)

    def test_replan_request_validated_and_written(self):
        self.srv_mod.REPLAN = os.path.join(self.state, "replan-request.json")
        self.assertEqual(self.req("POST", "/api/replan", {"days": 9})[0], 400)
        self.assertEqual(self.req("POST", "/api/replan", {"days": 3, "fresh": "yes"})[0], 400)
        code, body = self.req("POST", "/api/replan", {"days": 3, "fresh": True})
        self.assertEqual(code, 202)
        req = json.load(open(self.srv_mod.REPLAN))
        self.assertEqual((req["days"], req["fresh"], req["id"]), (3, True, json.loads(body)["id"]))

    def test_approve_writes_approvals(self):
        json.dump([{"id": "recovery-2027-01-04", "kind": "recovery", "status": "pending"}], open(os.path.join(self.state, "proposals.json"), "w"))
        self.assertEqual(self.req("POST", "/api/proposals/recovery-2027-01-04/approve")[0], 200)
        self.assertEqual(self.req("POST", "/api/proposals/unknown/approve")[0], 404)
        approvals = json.load(open(os.path.join(self.state, "approvals.json")))
        self.assertEqual([(a["id"], a["action"]) for a in approvals], [("recovery-2027-01-04", "approve")])


class WeeklyRules(TempState):
    def data(self, recent_hrv, recent_rhr, done_h=8.0):
        days = {}
        d0 = dt.date(2026, 12, 1)
        for i in range(33):
            d = (d0 + dt.timedelta(days=i)).isoformat()
            days[d] = {"hrv": 70 + (i % 3), "rhr": 47, "sleep_h": 7}
        for i, d in enumerate(sorted(days)[-5:]):
            days[d] = {"hrv": recent_hrv, "rhr": recent_rhr, "sleep_h": 6}
        return {"wellness_daily": days, "weeks": ["2026-12-28"],
                "features": [{"total_h": done_h, "z_low": 6, "z_mid": 1, "z_high": 0.2}]}

    def plan(self):
        return {"plan": {"weeks": [{"week": "2026-12-28", "swim": 1, "bike": 5, "run": 2, "strength": 1, "hard": 16}]}}

    def test_recovery_proposed_only_when_hrv_low_and_rhr_up(self):
        import weekly
        monday = dt.date(2027, 1, 4)
        props, _ = weekly.proposals_for(self.data(55, 52), self.plan(), monday)
        self.assertEqual([p["kind"] for p in props], ["recovery"])
        props, _ = weekly.proposals_for(self.data(55, 47), self.plan(), monday)
        self.assertEqual(props, [], "low HRV alone isn't enough")

    def test_missed_week_proposes_repeat_and_apply_locks_it(self):
        import weekly
        monday = dt.date(2027, 1, 4)
        props, _ = weekly.proposals_for(self.data(70, 47, done_h=3.0), self.plan(), monday)
        rep = next(p for p in props if p["kind"] == "repeat")
        bundle = {"plan": {"weeks": [{"week": "2027-01-04", "swim": 2, "bike": 7, "run": 2.5, "strength": 1, "hard": 18}]}}
        self.assertTrue(weekly.apply_proposal(bundle, rep))
        w = bundle["plan"]["weeks"][0]
        self.assertEqual((w["bike"], w["hard"], w["locked"]), (5, 16, True))

    def test_next_monday(self):
        import weekly
        self.assertEqual(weekly.next_monday(dt.date(2027, 1, 3)), dt.date(2027, 1, 4))   # Sunday → tomorrow
        self.assertEqual(weekly.next_monday(dt.date(2027, 1, 4)), dt.date(2027, 1, 11))  # Monday → next week


if __name__ == "__main__":
    unittest.main()
