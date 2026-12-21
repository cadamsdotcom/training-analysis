"""push.py against an in-memory fake intervals.icu (no network)."""
import contextlib
import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import push  # noqa: E402


class FakeIcu:
    """Behaves like intervals.icu as observed: it assigns its own id and a random uid (ignoring ours), keeps
    external_id, and POST /events/bulk always creates (no matching)."""
    def __init__(self):
        self.store, self.posts, self.next_id = {}, [], 1000   # id -> event

    def by_ext(self, ext):
        return [e for e in self.store.values() if e.get("external_id") == ext]

    def __call__(self, method, path, body=None, query=""):
        if method == "POST" and path == "/events/bulk":
            self.posts.append(len(body))
            out = []
            for e in body:
                self.next_id += 1
                ev = dict(e, id=self.next_id, uid=f"rnd-{self.next_id}", workout_doc={"steps": [1]})
                self.store[ev["id"]] = ev
                out.append(ev)
            return out
        if method == "PUT" and path.startswith("/events/") and path != "/events/bulk-delete":
            eid = int(path.rsplit("/", 1)[1])
            ev = dict(self.store[eid], **body)
            ev["id"], ev["uid"] = eid, self.store[eid]["uid"]
            self.store[eid] = ev
            return ev
        if method == "GET" and path == "/events":
            # intervals.icu changes 'updated' itself after syncing to devices: must not look like an edit
            return [dict(v, updated="later") for v in self.store.values()]
        if method == "PUT" and path == "/events/bulk-delete":
            n = 0
            for d in body:
                ids = [d["id"]] if "id" in d else [e["id"] for e in self.by_ext(d["external_id"])]
                for i in ids:
                    n += self.store.pop(i, None) is not None
            return {"eventsDeleted": n}
        if path.startswith("/sport-settings/"):
            sport = path.rsplit("/", 1)[1]
            self.settings = getattr(self, "settings", {"Run": {"lthr": 170}, "Ride": {"ftp": 230}, "Swim": {"threshold_pace": 0.9}})
            if method == "GET":
                if sport not in self.settings:
                    raise SystemExit("HTTP 404")
                return self.settings[sport]
            self.settings[sport].update(body)
            return self.settings[sport]
        raise AssertionError(f"unexpected call {method} {path}")

    def exts(self):
        return sorted(e["external_id"] for e in self.store.values())


class PushTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.plan_path = os.path.join(self.tmp.name, "plan.json")
        self.icu = FakeIcu()
        self._api, push.api = push.api, self.icu
        self._cfg = (push.config.STATE, push.config.PUSHED_FILE)
        push.config.STATE = self.tmp.name
        push.config.PUSHED_FILE = os.path.join(self.tmp.name, "pushed.json")
        self._key = os.environ.get("INTERVALS_API_KEY")
        os.environ["INTERVALS_API_KEY"] = "fake"
        self.today = dt.date.today()

    def tearDown(self):
        push.api = self._api
        push.config.STATE, push.config.PUSHED_FILE = self._cfg
        if self._key is None:
            os.environ.pop("INTERVALS_API_KEY", None)
        else:
            os.environ["INTERVALS_API_KEY"] = self._key
        self.tmp.cleanup()

    def d(self, k):
        return (self.today + dt.timedelta(days=k)).isoformat()

    def ev(self, day, role, name):
        uid = f"triplan-{self.d(day)}-run-{role}"
        return {"uid": uid, "external_id": uid, "category": "WORKOUT", "start_date_local": self.d(day) + "T00:00:00",
                "type": "Run", "name": name, "description": "- 30m 85-89% LTHR", "moving_time": 1800}

    def push(self, events, start=None, days=7, send=True):
        json.dump({"plan": {"race": self.d(60), "kind": "Olympic", "style": "personal"}, "events": events},
                  open(self.plan_path, "w"))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            push.push_plan(self.plan_path, send, False, start or self.today.isoformat(), days)
        return out.getvalue()

    def plan_a(self):
        return [self.ev(1, "easy", "Easy"), self.ev(3, "quality", "Q1"), self.ev(5, "easy", "Easy 2"), self.ev(6, "long", "Long")]

    def test_first_push_then_identical_push_sends_nothing(self):
        a = self.plan_a()
        self.push(a)
        self.assertEqual(len(self.icu.store), 4)
        out = self.push(a)
        self.assertIn("0 to create, 0 to update, 4 unchanged", out)
        self.assertEqual(self.icu.posts, [4])
        self.assertEqual(len(self.icu.store), 4, "no duplicates on a second push")

    def test_dry_run_changes_nothing(self):
        out = self.push(self.plan_a(), send=False)
        self.assertIn("Dry run", out)
        self.assertEqual(self.icu.store, {})

    def test_hand_edits_replaced_and_deletions_recreated(self):
        a = self.plan_a()
        self.push(a)
        edited = self.icu.by_ext(a[1]["external_id"])[0]
        edited["description"] = "- 20m 90% LTHR"                                   # edited in intervals.icu
        self.icu.store.pop(self.icu.by_ext(a[2]["external_id"])[0]["id"])         # deleted in intervals.icu
        out = self.push(a)
        self.assertEqual(self.icu.by_ext(a[1]["external_id"])[0]["description"], "- 30m 85-89% LTHR", "workouts are output only")
        self.assertEqual(self.icu.by_ext(a[1]["external_id"])[0]["id"], edited["id"], "updated in place, not re-created")
        self.assertEqual(len(self.icu.by_ext(a[2]["external_id"])), 1)
        self.assertIn("1 to create, 1 to update, 2 unchanged", out)

    def test_existing_duplicates_are_cleaned_up(self):
        a = self.plan_a()
        self.push(a)
        self.icu(  "POST", "/events/bulk", [dict(e) for e in a])                   # a buggy earlier push
        self.assertEqual(len(self.icu.store), 8)
        self.push(a)
        self.assertEqual(self.icu.exts(), sorted(e["external_id"] for e in a))

    def test_changed_plan_updates_in_place(self):
        a = self.plan_a()
        self.push(a)
        ids = {e["external_id"]: e["id"] for e in self.icu.store.values()}
        self.push([dict(a[0], name="Easy v2")] + a[1:])
        self.assertEqual(self.icu.by_ext(a[0]["external_id"])[0]["name"], "Easy v2")
        self.assertEqual({e["external_id"]: e["id"] for e in self.icu.store.values()}, ids)

    def test_days_limits_the_window(self):
        evs = [self.ev(k, "easy", f"Day {k}") for k in range(1, 10)]
        self.push(evs, days=3)
        days = sorted(e["start_date_local"][:10] for e in self.icu.store.values())
        self.assertEqual(days, [self.d(1), self.d(2), self.d(3)])
        self.push(evs, days=99)
        self.assertEqual(len(self.icu.store), 7, "never more than 7 days")

    def test_dropped_sessions_deleted_but_only_from_start_date(self):
        a = self.plan_a()
        self.push(a)
        self.push([a[0], a[3]], start=self.d(4))   # Q1 (day 3) is before --from: untouched
        self.assertTrue(self.icu.by_ext(a[1]["external_id"]))
        self.assertFalse(self.icu.by_ext(a[2]["external_id"]))  # Easy 2 (day 5) dropped and inside the window
        self.assertTrue(self.icu.by_ext(a[0]["external_id"]))

    def test_past_sessions_never_pushed(self):
        past = self.ev(-3, "easy", "Past")
        self.push([past] + self.plan_a())
        self.assertFalse(self.icu.by_ext(past["external_id"]))

    def test_never_more_than_seven_days_or_today(self):
        evs = [self.ev(k, "easy", f"Day {k}") for k in range(0, 12)]
        self.push(evs)
        days = sorted(e["start_date_local"][:10] for e in self.icu.store.values())
        self.assertEqual(days[0], self.d(1), "today is never programmed")
        self.assertEqual(days[-1], self.d(7), "at most 7 days")
        self.assertEqual(len(days), 7)

    def test_from_date_window_and_idempotent(self):
        evs = [self.ev(k, "easy", f"Day {k}") for k in range(0, 20)]
        self.push(evs, start=self.d(10))
        days = sorted(e["start_date_local"][:10] for e in self.icu.store.values())
        self.assertEqual((days[0], days[-1], len(days)), (self.d(10), self.d(16), 7))
        out = self.push(evs, start=self.d(10))
        self.assertIn("0 to create, 0 to update, 7 unchanged", out)

    def test_zones_include_swim_css(self):
        data = os.path.join(self.tmp.name, "data.json")
        json.dump({"zones": {"run_lthr": 171, "bike_lthr": 162, "max_hr": 189, "ftp": 247, "run_threshold_pace": 285,
                             "swim_css": 105.0}}, open(data, "w"))
        with contextlib.redirect_stdout(io.StringIO()):
            push.sync_zones(data, send=True)
        self.assertEqual(self.icu.settings["Ride"]["ftp"], 247)
        self.assertAlmostEqual(self.icu.settings["Swim"]["threshold_pace"], 100 / 105, places=3)
        del self.icu.settings["Swim"]                     # no swim settings in intervals.icu: skipped, not fatal
        with contextlib.redirect_stdout(io.StringIO()) as out:
            push.sync_zones(data, send=True)
        self.assertIn("Swim: no sport settings", out.getvalue())

    def test_dotenv_parsing(self):
        p = os.path.join(self.tmp.name, ".env")
        open(p, "w").write('# comment\nexport FOO_TEST_A="quoted value"\nFOO_TEST_B=plain\n')
        os.chmod(p, 0o600)
        push.load_dotenv(p)
        self.assertEqual(os.environ.pop("FOO_TEST_A"), "quoted value")
        self.assertEqual(os.environ.pop("FOO_TEST_B"), "plain")


if __name__ == "__main__":
    unittest.main()
