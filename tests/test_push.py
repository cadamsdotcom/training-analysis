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
    def __init__(self):
        self.store, self.posts = {}, []

    def __call__(self, method, path, body=None, query=""):
        if method == "POST" and path == "/events/bulk":
            self.posts.append(len(body))
            out = []
            for e in body:
                ev = dict(e, id=1, workout_doc={"steps": [1]})
                self.store[e["uid"]] = ev
                out.append(ev)
            return out
        if method == "GET" and path == "/events":
            # intervals.icu changes 'updated' itself after syncing to devices: must not look like an edit
            return [dict(v, updated="later") for v in self.store.values()]
        if method == "PUT" and path == "/events/bulk-delete":
            return {"eventsDeleted": sum(1 for d in body if self.store.pop(d["external_id"], None))}
        raise AssertionError(f"unexpected call {method} {path}")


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

    def push(self, events, start=None, overwrite=False, send=True):
        json.dump({"plan": {"race": self.d(60), "kind": "Olympic", "style": "personal"}, "events": events},
                  open(self.plan_path, "w"))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            push.push_plan(self.plan_path, send, False, start or self.today.isoformat(), overwrite)
        return out.getvalue()

    def plan_a(self):
        return [self.ev(1, "easy", "Easy"), self.ev(3, "quality", "Q1"), self.ev(5, "easy", "Easy 2"), self.ev(6, "long", "Long")]

    def test_first_push_then_identical_push_sends_nothing(self):
        a = self.plan_a()
        self.push(a)
        self.assertEqual(len(self.icu.store), 4)
        out = self.push(a)
        self.assertIn("Pushed 0 events", out)
        self.assertEqual(self.icu.posts, [4])

    def test_dry_run_changes_nothing(self):
        out = self.push(self.plan_a(), send=False)
        self.assertIn("Dry run", out)
        self.assertEqual(self.icu.store, {})

    def test_hand_edit_and_delete_are_kept_across_pushes(self):
        a = self.plan_a()
        self.push(a)
        self.icu.store[a[1]["uid"]]["description"] = "- 20m 90% LTHR"   # edited in intervals.icu
        del self.icu.store[a[2]["uid"]]                                   # deleted in intervals.icu
        changed = [dict(e, name=e["name"] + " v2") for e in a]
        out = self.push(changed)
        self.assertIn("Edited in intervals.icu", out)
        self.assertEqual(self.icu.store[a[1]["uid"]]["description"], "- 20m 90% LTHR")
        self.assertNotIn(a[2]["uid"], self.icu.store)
        self.assertEqual(self.icu.store[a[0]["uid"]]["name"], "Easy v2")
        self.push(changed)  # a second push must still respect both
        self.assertEqual(self.icu.store[a[1]["uid"]]["description"], "- 20m 90% LTHR")
        self.assertNotIn(a[2]["uid"], self.icu.store)

    def test_overwrite_edits_restores_plan(self):
        a = self.plan_a()
        self.push(a)
        self.icu.store[a[1]["uid"]]["description"] = "edited"
        del self.icu.store[a[2]["uid"]]
        self.push(a, overwrite=True)
        self.assertEqual(self.icu.store[a[1]["uid"]]["description"], "- 30m 85-89% LTHR")
        self.assertIn(a[2]["uid"], self.icu.store)

    def test_dropped_sessions_deleted_but_only_from_start_date(self):
        a = self.plan_a()
        self.push(a)
        self.push([a[0], a[3]], start=self.d(4))   # Q1 (day 3) is before --from: untouched
        self.assertIn(a[1]["uid"], self.icu.store)
        self.assertNotIn(a[2]["uid"], self.icu.store)  # Easy 2 (day 5) dropped and inside the window
        self.assertIn(a[0]["uid"], self.icu.store)

    def test_past_sessions_never_pushed(self):
        past = self.ev(-3, "easy", "Past")
        self.push([past] + self.plan_a())
        self.assertNotIn(past["uid"], self.icu.store)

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
        self.assertIn("Pushed 0 events", out)

    def test_dotenv_parsing(self):
        p = os.path.join(self.tmp.name, ".env")
        open(p, "w").write('# comment\nexport FOO_TEST_A="quoted value"\nFOO_TEST_B=plain\n')
        os.chmod(p, 0o600)
        push.load_dotenv(p)
        self.assertEqual(os.environ.pop("FOO_TEST_A"), "quoted value")
        self.assertEqual(os.environ.pop("FOO_TEST_B"), "plain")


if __name__ == "__main__":
    unittest.main()
