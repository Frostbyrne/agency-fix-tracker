"""Tests for the runner: politeness (rate limit, retries, budget) and history/first_fixed_on bookkeeping."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tracker"))
import engine as E  # noqa: E402
import run  # noqa: E402


class FakeResp:
    def __init__(self, status, payload):
        self.status_code, self._p = status, payload
        self.text = json.dumps(payload) if not isinstance(payload, str) else payload

    def json(self):
        if isinstance(self._p, str):
            raise ValueError("not json")
        return self._p


class FakeSession:
    def __init__(self, script):
        self.script, self.calls, self.headers = list(script), [], {}

    def get(self, url, timeout=None):
        self.calls.append(url)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class Clock:
    def __init__(self):
        self.t, self.slept = 0.0, []

    def sleep(self, s):
        self.slept.append(s)
        self.t += s

    def now(self):
        return self.t


class FetcherTests(unittest.TestCase):
    def test_retry_then_success_and_rate_limit(self):
        import requests
        c = Clock()
        s = FakeSession([FakeResp(503, {}), requests.ConnectionError("x"), FakeResp(200, {"value": []})])
        f = run.Fetcher(session=s, sleep=c.sleep, clock=c.now)
        self.assertEqual(f.get("u"), {"value": []})
        self.assertEqual(f.n_requests, 3)
        self.assertIn("agency-fix-tracker", f.s.headers["User-Agent"])
        # cached: no new request
        f.get("u")
        self.assertEqual(f.n_requests, 3)

    def test_min_interval_between_requests(self):
        c = Clock()
        s = FakeSession([FakeResp(200, {"value": []}), FakeResp(200, {"value": []})])
        f = run.Fetcher(session=s, sleep=c.sleep, clock=c.now)
        f.get("a")
        f.get("b")
        self.assertGreaterEqual(c.t, run.MIN_INTERVAL)
        self.assertGreaterEqual(run.MIN_INTERVAL, 0.5)  # <= 2 requests per second

    def test_client_error_not_retried_and_returns_exception(self):
        c = Clock()
        s = FakeSession([FakeResp(404, {})])
        f = run.Fetcher(session=s, sleep=c.sleep, clock=c.now)
        self.assertIsInstance(f.get("u"), Exception)
        self.assertEqual(f.n_requests, 1)

    def test_persistent_failure_gives_exception(self):
        c = Clock()
        s = FakeSession([FakeResp(500, {})] * run.MAX_ATTEMPTS)
        f = run.Fetcher(session=s, sleep=c.sleep, clock=c.now)
        self.assertIsInstance(f.get("u"), Exception)
        self.assertEqual(f.n_requests, run.MAX_ATTEMPTS)


PROBE = {"id": "X-P1", "requests": {"r": "u"}, "vars": {"v": {"req": "r", "field": "value"}},
         "fixed_if": "v >= 0", "published": {"v": -5.0}, "withdrawn_is_fix": True}
ISSUE = {"id": "X", "kind": "probes", "probes": [PROBE]}


class StubFetcher:
    def __init__(self, payload):
        self.payload, self.n_requests = payload, 0

    def get(self, url, as_text=False):
        self.n_requests += 1
        return self.payload


def wbv(v):
    return [{"page": 1}, [{"value": v}]]


class BookkeepingTests(unittest.TestCase):
    def test_first_fixed_on_and_regression(self):
        probes, roll = run.run_probe_issue(ISSUE, StubFetcher(wbv(-5.0)), None, "2026-12-10")
        self.assertEqual((probes[0]["status"], roll["status"], probes[0]["first_fixed_on"]), (E.STILL_WRONG, E.I_STILL, None))
        prev = {"rollup": roll, "probes": probes}
        probes, roll = run.run_probe_issue(ISSUE, StubFetcher(wbv(1.0)), prev, "2026-12-17")
        self.assertEqual((probes[0]["status"], roll["status"], probes[0]["first_fixed_on"]), (E.FIXED, E.I_FIXED, "2026-12-17"))
        self.assertEqual(probes[0]["diffs_vs_previous"], [{"var": "v", "published": -5.0, "current": 1.0}])
        prev = {"rollup": roll, "probes": probes}
        probes, roll = run.run_probe_issue(ISSUE, StubFetcher(wbv(-5.0)), prev, "2026-12-24")
        self.assertEqual(roll["status"], E.I_REGRESSED)
        self.assertEqual(probes[0]["first_fixed_on"], "2026-12-17")
        self.assertEqual(probes[0]["regressed_on"], "2026-12-24")

    def test_dailymed_counts(self):
        csv_text = ("drug,role,labeler,setid,version_at_finding,application,status,current_version,note\n"
                    "metformin,original,A,s1,1,,STILL_STALE,1,\n"
                    "metformin,repackager,B,s2,1,,UPDATED,2,\n"
                    "famotidine,original,C,s3,1,,STILL_STALE,1,\n")
        issue = {"id": "DM", "kind": "dailymed", "source": {"url": "u", "drug": "metformin"}}
        labels, roll, note = run.run_dailymed(issue, StubFetcher(csv_text), None, "2026-12-10")
        self.assertEqual(len(labels), 2)
        self.assertEqual(roll["label_counts"], {"STILL_STALE": 1, "UPDATED": 1})
        self.assertEqual(roll["status"], E.I_PARTIAL)

    def test_dailymed_fetch_failure_is_unknown(self):
        issue = {"id": "DM", "kind": "dailymed", "source": {"url": "u", "drug": "metformin"}}
        labels, roll, note = run.run_dailymed(issue, StubFetcher(RuntimeError("HTTP 500")), None, "2026-12-10")
        self.assertEqual(roll["status"], E.I_UNKNOWN)
        self.assertTrue(note)

    def test_main_writes_append_only_history(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "issues.json"), "w") as f:
                json.dump({"version": "t", "issues": [ISSUE]}, f)
            orig = run.Fetcher
            run.Fetcher = lambda: StubFetcher(wbv(-5.0))
            try:
                run.main(["--root", d, "--date", "2026-12-10"])
                run.main(["--root", d, "--date", "2026-12-10"])
            finally:
                run.Fetcher = orig
            hist = sorted(os.listdir(os.path.join(d, "history")))
            self.assertEqual(hist, ["2026-12-10.json", "2026-12-10_2.json", "changes.csv"])
            with open(os.path.join(d, "status", "latest.json")) as fh:
                latest = json.load(fh)
            self.assertEqual(latest["issues"][0]["rollup"]["status"], E.I_STILL)


if __name__ == "__main__":
    unittest.main()
