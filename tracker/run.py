#!/usr/bin/env python3
"""Weekly live run of the Agency Accountability Tracker.

Fetches every probe's API request(s) politely (<= 2 requests/s, timeout,
retries with backoff, generic User-Agent), evaluates the probes, rolls them up
per issue, and writes:

  status/latest.json        current state (input of build_site.py and next run)
  history/YYYY-MM-DD.json   append-only per-run record (values, diffs, statuses)
  history/changes.csv       append-only log of probe status/value changes

Usage: python tracker/run.py [--issues issues.json] [--root .] [--date YYYY-MM-DD]
                             [--validate] [--no-write]
Dependencies: Python stdlib + requests.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import sys
import time

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine  # noqa: E402

USER_AGENT = "agency-fix-tracker/1.0 (+https://github.com/Frostbyrne/agency-fix-tracker)"
MIN_INTERVAL = 0.55      # seconds between requests (< 2 req/s)
TIMEOUT = 45
MAX_ATTEMPTS = 4
BACKOFF = [3, 10, 30]
MAX_REQUESTS = 320       # hard budget per run (attempts included)


class Fetcher:
    def __init__(self, session=None, sleep=time.sleep, clock=time.monotonic):
        self.s = session or requests.Session()
        self.s.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
        self.sleep, self.clock = sleep, clock
        self.last = 0.0
        self.n_requests = 0
        self.cache = {}

    def _wait(self):
        dtm = self.clock() - self.last
        if dtm < MIN_INTERVAL:
            self.sleep(MIN_INTERVAL - dtm)
        self.last = self.clock()

    def get(self, url, as_text=False):
        key = (url, as_text)
        if key in self.cache:
            return self.cache[key]
        err = None
        for attempt in range(MAX_ATTEMPTS):
            if self.n_requests >= MAX_REQUESTS:
                err = RuntimeError("request budget exhausted")
                break
            self._wait()
            self.n_requests += 1
            try:
                r = self.s.get(url, timeout=TIMEOUT)
                if r.status_code == 429 or r.status_code >= 500:
                    raise requests.HTTPError(f"HTTP {r.status_code}")
                if r.status_code >= 400:
                    err = requests.HTTPError(f"HTTP {r.status_code}")
                    break  # client errors are not retried
                out = r.text if as_text else r.json()
                self.cache[key] = out
                return out
            except (requests.RequestException, ValueError) as e:
                err = e
                if attempt < MAX_ATTEMPTS - 1:
                    self.sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
        self.cache[key] = err
        return err


def load_json(path, default=None):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def run_probe_issue(issue, fetcher, prev_issue, today):
    prev_probes = {p["id"]: p for p in (prev_issue or {}).get("probes", [])}
    out_probes, statuses = [], []
    for probe in issue["probes"]:
        responses = {name: fetcher.get(url) for name, url in probe["requests"].items()}
        res = engine.evaluate_probe(probe, responses)
        prev = prev_probes.get(probe["id"], {})
        fixed_now = engine.counts_as_fixed(probe, res["status"])
        first_fixed = prev.get("first_fixed_on") or (today if fixed_now else None)
        prev_vals = prev.get("values") or {}
        diffs_prev = [d for d in engine.value_diffs(prev_vals, res["values"])] if prev_vals and res["status"] != engine.ERROR else []
        rec = {
            "id": probe["id"], "status": res["status"], "note": res["note"],
            "values": res["values"],
            "diffs_vs_published": engine.value_diffs(probe.get("published", {}), res["values"]) if res["status"] != engine.ERROR else [],
            "diffs_vs_previous": diffs_prev,
            "previous_status": prev.get("status"),
            "first_fixed_on": first_fixed,
            "status_since": prev.get("status_since") if prev.get("status") == res["status"] else today,
        }
        if prev.get("status") and engine.counts_as_fixed(probe, prev["status"]) and not fixed_now and res["status"] != engine.ERROR:
            rec["regressed_on"] = today
        elif prev.get("regressed_on"):
            rec["regressed_on"] = prev["regressed_on"]
        out_probes.append(rec)
        statuses.append(res["status"])
    roll = engine.rollup(issue["probes"], statuses, (prev_issue or {}).get("rollup"))
    return out_probes, roll


def run_dailymed(issue, fetcher, prev_issue, today):
    src = issue["source"]
    text = fetcher.get(src["url"], as_text=True)
    labels = []
    if isinstance(text, Exception):
        roll = engine.rollup_labels({}, (prev_issue or {}).get("rollup"))
        return [], roll, f"could not fetch {src['url']}: {text}"
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or "status" not in rows[0]:
        return [], engine.rollup_labels({}, None), "status.csv has no status column"
    counts, by_role = {}, {}
    for r in rows:
        if r.get("drug") != src["drug"]:
            continue
        st = r.get("status") or "UNKNOWN"
        counts[st] = counts.get(st, 0) + 1
        by_role.setdefault(r.get("role", ""), {}).setdefault(st, 0)
        by_role[r.get("role", "")][st] += 1
        labels.append({"setid": r.get("setid"), "labeler": r.get("labeler"), "role": r.get("role"),
                       "status": st, "version_at_finding": r.get("version_at_finding"),
                       "current_version": r.get("current_version")})
    roll = engine.rollup_labels(counts, (prev_issue or {}).get("rollup"))
    roll["label_counts"] = counts
    roll["label_counts_by_role"] = by_role
    return labels, roll, ""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--issues", default=None)
    ap.add_argument("--date", default=None, help="run date (default: today UTC)")
    ap.add_argument("--validate", action="store_true", help="print a per-probe table")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--only", default=None, help="comma-separated issue ids")
    a = ap.parse_args(argv)
    root = a.root
    issues_doc = load_json(a.issues or os.path.join(root, "issues.json"))
    today = a.date or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    latest_path = os.path.join(root, "status", "latest.json")
    prev = load_json(latest_path, {}) or {}
    prev_issues = {i["id"]: i for i in prev.get("issues", [])}

    t0 = time.monotonic()
    started = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    fetcher = Fetcher()
    out_issues = []
    only = set(a.only.split(",")) if a.only else None
    for issue in issues_doc["issues"]:
        if only and issue["id"] not in only:
            continue
        pi = prev_issues.get(issue["id"])
        if issue.get("kind") == "dailymed":
            labels, roll, note = run_dailymed(issue, fetcher, pi, today)
            rec = {"id": issue["id"], "rollup": roll, "labels": labels, "note": note}
        else:
            probes, roll = run_probe_issue(issue, fetcher, pi, today)
            rec = {"id": issue["id"], "rollup": roll, "probes": probes, "note": ""}
        p = (pi or {})
        rec["first_fixed_on"] = p.get("first_fixed_on") or (today if roll["status"] == engine.I_FIXED else None)
        rec["first_progress_on"] = p.get("first_progress_on") or (today if roll["n_fixed"] > 0 else None)
        rec["status_since"] = p.get("status_since") if p.get("rollup", {}).get("status") == roll["status"] else today
        rec["previous_status"] = p.get("rollup", {}).get("status")
        out_issues.append(rec)
        if a.validate:
            print(f"{issue['id']:<14} {roll['status']:<16} fixed {roll['n_fixed']}/{roll['n_probes']}", flush=True)
            for pr in rec.get("probes", []):
                print(f"    {pr['id']:<20} {pr['status']:<20} {json.dumps(pr['values'], default=str)[:150]} {pr['note']}", flush=True)
            if issue.get("kind") == "dailymed":
                print("    labels:", roll.get("label_counts"), rec["note"], flush=True)

    elapsed = time.monotonic() - t0
    run = {"date": today, "started_utc": started,
           "finished_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "n_requests": fetcher.n_requests, "elapsed_s": round(elapsed, 1),
           "issues_file_version": issues_doc.get("version")}
    print(f"run {today}: {fetcher.n_requests} HTTP requests in {elapsed:.0f}s", file=sys.stderr)
    counts = {}
    for i in out_issues:
        counts[i["rollup"]["status"]] = counts.get(i["rollup"]["status"], 0) + 1
    print("issue statuses:", counts, file=sys.stderr)
    if a.no_write or only:
        return 0
    latest = {"run": run, "issues": out_issues}
    os.makedirs(os.path.join(root, "status"), exist_ok=True)
    with open(latest_path, "w", encoding="utf-8") as f:
        json.dump(latest, f, indent=1, ensure_ascii=False, default=str)
        f.write("\n")
    hist_dir = os.path.join(root, "history")
    os.makedirs(hist_dir, exist_ok=True)
    hp = os.path.join(hist_dir, f"{today}.json")
    k = 2
    while os.path.exists(hp):  # append-only: never overwrite an earlier run
        hp = os.path.join(hist_dir, f"{today}_{k}.json")
        k += 1
    with open(hp, "w", encoding="utf-8") as f:
        json.dump(latest, f, indent=1, ensure_ascii=False, default=str)
        f.write("\n")
    # change log
    cp = os.path.join(hist_dir, "changes.csv")
    new = not os.path.exists(cp)
    with open(cp, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "issue", "probe", "previous_status", "status", "var", "previous_value", "value"])
        for i in out_issues:
            for pr in i.get("probes", []):
                if pr["previous_status"] is None:
                    w.writerow([today, i["id"], pr["id"], "", pr["status"], "", "", ""])
                    continue
                if pr["previous_status"] != pr["status"] and not pr["diffs_vs_previous"]:
                    w.writerow([today, i["id"], pr["id"], pr["previous_status"], pr["status"], "", "", ""])
                for d in pr["diffs_vs_previous"]:
                    w.writerow([today, i["id"], pr["id"], pr["previous_status"], pr["status"], d["var"], d["published"], d["current"]])
            if i.get("labels") is not None and i["previous_status"] != i["rollup"]["status"]:
                w.writerow([today, i["id"], "", i["previous_status"] or "", i["rollup"]["status"], "label_counts", "", json.dumps(i["rollup"].get("label_counts"))])
    return 0


if __name__ == "__main__":
    sys.exit(main())
