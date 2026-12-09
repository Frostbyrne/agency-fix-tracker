#!/usr/bin/env python3
"""Build the static scoreboard: docs/index.html, docs/status.json, docs/.nojekyll.

Inputs: issues.json (probe definitions + issue metadata) and status/latest.json
(output of tracker/run.py). Stdlib only.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
REPO = "https://github.com/Frostbyrne/agency-fix-tracker"
PAGES = "https://frostbyrne.github.io/agency-fix-tracker/"

STATUS_ORDER = ["FIXED", "PARTIALLY_FIXED", "STILL_WRONG", "REGRESSED", "WITHDRAWN", "UNKNOWN"]
STATUS_LABEL = {"FIXED": "Fixed", "PARTIALLY_FIXED": "Partially fixed", "STILL_WRONG": "Still wrong",
                "REGRESSED": "Regressed", "WITHDRAWN": "Withdrawn", "UNKNOWN": "Unknown",
                "CHANGED_STILL_WRONG": "Changed, still wrong", "ERROR": "API error"}
STATUS_COLOR = {"FIXED": "var(--good)", "PARTIALLY_FIXED": "var(--warning)", "STILL_WRONG": "var(--critical)",
                "CHANGED_STILL_WRONG": "var(--serious)", "REGRESSED": "var(--serious)", "WITHDRAWN": "var(--text-muted)",
                "UNKNOWN": "var(--text-muted)", "ERROR": "var(--text-muted)",
                "UPDATED": "var(--good)", "STILL_STALE": "var(--critical)", "MIXED": "var(--serious)"}
SEV_COLOR = {"HIGH": "var(--critical)", "MEDIUM": "var(--serious)", "DATA LOSS": "var(--serious)"}

# CSS reused from the WDI integrity audit report (same visual system), plus badge/details rules.
CSS = """
.viz-root{color-scheme:light;--surface-1:#fcfcfb;--surface-2:#f3f2ef;--border:#e2e1dc;--text-primary:#0b0b0b;--text-secondary:#52514e;--text-muted:#77766f;--good:#0ca30c;--warning:#fab219;--serious:#ec835a;--critical:#d03b3b;--link:#1c5cab}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;--surface-1:#1a1a19;--surface-2:#242422;--border:#383835;--text-primary:#f0efec;--text-secondary:#c3c2b7;--text-muted:#9a998f;--link:#86b6ef}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;--surface-1:#1a1a19;--surface-2:#242422;--border:#383835;--text-primary:#f0efec;--text-secondary:#c3c2b7;--text-muted:#9a998f;--link:#86b6ef}
*{box-sizing:border-box}body{margin:0}
.viz-root{background:var(--surface-1);color:var(--text-primary);font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;min-height:100vh}
main{max-width:1100px;margin:0 auto;padding:32px 20px 80px}
a{color:var(--link)}h1{font-size:2rem;line-height:1.2;margin:.2em 0 .4em}
h2{font-size:1.35rem;margin:2.2em 0 .6em;padding-top:.6em;border-top:1px solid var(--border)}
h3{font-size:1.05rem;margin:0 0 .3em}
.lede{font-size:1.12rem;color:var(--text-secondary)}
.kicker{color:var(--text-muted);font-size:.85rem;text-transform:uppercase;letter-spacing:.06em}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px;margin:24px 0}
.tile{background:var(--surface-2);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
.tile .n{font-size:1.9rem;font-weight:650;line-height:1.1}.tile .l{color:var(--text-secondary);font-size:.9rem}
.card{border:1px solid var(--border);border-radius:10px;padding:14px 16px;margin:12px 0;background:var(--surface-2)}
.card p{margin:.35em 0}.meta{color:var(--text-muted);font-size:.85rem}
.sev{display:inline-flex;align-items:center;gap:6px;font-size:.75rem;font-weight:600;margin-right:6px;color:var(--text-secondary)}
.sev i{width:9px;height:9px;border-radius:50%;display:inline-block}
.attr{display:inline-block;font-size:.75rem;font-weight:600;border:1px solid var(--border);border-radius:999px;padding:0 8px;margin-left:6px;color:var(--text-secondary);vertical-align:middle}
table{border-collapse:collapse;width:100%;font-size:.88rem;margin:.6em 0}
th,td{padding:6px 8px;border-bottom:1px solid var(--border);text-align:left;vertical-align:top}
th{color:var(--text-secondary);font-weight:600}td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
code{font-size:.85em;background:var(--surface-2);padding:1px 4px;border-radius:4px}
pre{background:var(--surface-2);border:1px solid var(--border);border-radius:8px;padding:12px;overflow:auto;font-size:.82rem}
.small{font-size:.85rem}.muted{color:var(--text-muted)}
.badge{display:inline-flex;align-items:center;gap:6px;font-size:.8rem;font-weight:600;white-space:nowrap}
.badge i{width:10px;height:10px;border-radius:50%;display:inline-block;flex:none}
details.issue{border:1px solid var(--border);border-radius:10px;margin:8px 0;background:var(--surface-2)}
details.issue>summary{cursor:pointer;list-style:none;padding:10px 14px;display:grid;grid-template-columns:110px 1fr 170px 150px;gap:10px;align-items:start}
details.issue>summary::-webkit-details-marker{display:none}
details.issue>summary:hover{background:var(--surface-1);border-radius:10px}
details.issue[open]>summary{border-bottom:1px solid var(--border)}
.inner{padding:8px 14px 14px;background:var(--surface-1);border-radius:0 0 10px 10px;overflow-x:auto}
.inner table{font-size:.82rem}
.id{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.82rem;color:var(--text-secondary)}
.hdr{display:grid;grid-template-columns:110px 1fr 170px 150px;gap:10px;padding:4px 14px;color:var(--text-secondary);font-size:.85rem;font-weight:600}
.vals{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.78rem;white-space:pre-wrap;word-break:break-word}
@media (max-width:760px){details.issue>summary,.hdr{grid-template-columns:1fr}.hdr{display:none}}
"""


def esc(s):
    return html.escape("" if s is None else str(s), quote=True)


def badge(status, label=None):
    return (f'<span class="badge"><i style="background:{STATUS_COLOR.get(status, "var(--text-muted)")}"></i>'
            f'{esc(label or STATUS_LABEL.get(status, status))}</span>')


def fmt(v):
    if v is None:
        return "null"
    if isinstance(v, float):
        if v == int(v) and abs(v) < 1e15:
            return f"{int(v):,}"
        return f"{v:,.1f}" if abs(v) >= 1e5 else f"{v:.6g}"
    return str(v)


def days_between(a, b):
    if not a or not b:
        return None
    return (dt.date.fromisoformat(b[:10]) - dt.date.fromisoformat(a[:10])).days


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def merge(issues_doc, latest):
    res = {i["id"]: i for i in latest.get("issues", [])}
    run_date = latest.get("run", {}).get("date")
    out = []
    for iss in issues_doc["issues"]:
        r = res.get(iss["id"], {})
        roll = r.get("rollup", {"status": "UNKNOWN", "n_probes": len(iss.get("probes", [])), "n_fixed": 0})
        rec = {k: iss.get(k) for k in ("id", "kind", "audit", "audit_repo", "evidence", "agency", "title", "severity",
                                       "reported_on", "reported_via")}
        rec.update({"status": roll["status"], "rollup": roll, "status_since": r.get("status_since"),
                    "first_fixed_on": r.get("first_fixed_on"), "first_progress_on": r.get("first_progress_on"),
                    "days_since_report": days_between(iss.get("reported_on"), run_date)})
        if iss.get("kind") == "dailymed":
            rec["source"] = iss["source"]
            rec["note"] = r.get("note", "")
        else:
            pres = {p["id"]: p for p in r.get("probes", [])}
            rec["probes"] = []
            for p in iss["probes"]:
                pr = pres.get(p["id"], {})
                rec["probes"].append({
                    "id": p["id"], "desc": p["desc"], "source": p.get("source"), "fixed_if": p["fixed_if"],
                    "fixed_means": p.get("fixed_means"), "withdrawn_is_fix": p.get("withdrawn_is_fix", False),
                    "links": p.get("links", []), "published": p.get("published", {}),
                    "status": pr.get("status", "ERROR"), "values": pr.get("values", {}),
                    "diffs_vs_published": pr.get("diffs_vs_published", []),
                    "first_fixed_on": pr.get("first_fixed_on"), "note": pr.get("note", ""),
                    "status_since": pr.get("status_since")})
        out.append(rec)
    return out


def agency_key(rec):
    return rec["agency"]


def render(issues, latest):
    run = latest.get("run", {})
    run_ts = run.get("finished_utc") or run.get("started_utc") or "not yet run"
    counts = {s: 0 for s in STATUS_ORDER}
    for i in issues:
        counts[i["status"]] = counts.get(i["status"], 0) + 1
    n_reported = sum(1 for i in issues if i["reported_on"])
    n_probes = sum(len(i.get("probes", [])) for i in issues)
    n_labels = sum(i["rollup"].get("n_probes", 0) for i in issues if i["kind"] == "dailymed")

    # per-agency summary
    agencies = []
    for i in issues:
        if i["agency"] not in agencies:
            agencies.append(i["agency"])
    rows = []
    for a in agencies:
        sub = [i for i in issues if i["agency"] == a]
        c = {s: sum(1 for i in sub if i["status"] == s) for s in STATUS_ORDER}
        rep = sorted({i["reported_on"] for i in sub if i["reported_on"]})
        rows.append(f'<tr><td>{esc(a)}<div class="meta">{esc(sub[0]["audit"])}</div></td>'
                    f'<td class="num">{len(sub)}</td>' + "".join(f'<td class="num">{c[s] or "·"}</td>' for s in STATUS_ORDER) +
                    f'<td>{esc(", ".join(rep) or "not yet reported")}</td></tr>')
    summary = ("<table><thead><tr><th>Agency</th><th class=\"num\">Issues</th>" +
               "".join(f'<th class="num">{badge(s)}</th>' for s in STATUS_ORDER) +
               "<th>Reported</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>")

    # issue rows
    blocks = []
    for a in agencies:
        blocks.append(f"<h3 style=\"margin-top:1.4em\">{esc(a)}</h3>")
        for i in [x for x in issues if x["agency"] == a]:
            roll = i["rollup"]
            if i["kind"] == "dailymed":
                prog = f'{roll.get("n_fixed", 0)}/{roll.get("n_probes", 0)} labels updated or retired'
            else:
                prog = f'{roll.get("n_fixed", 0)}/{roll.get("n_probes", 0)} probes fixed'
            days = i["days_since_report"]
            rep = (f'{esc(i["reported_on"])} · {days} day{"s" if days != 1 else ""} ago' if i["reported_on"] and days is not None
                   else esc(i["reported_on"] or "not yet reported"))
            summ = (f'<summary><span class="id">{esc(i["id"])}</span>'
                    f'<span><span class="sev"><i style="background:{SEV_COLOR.get(i["severity"], "var(--text-muted)")}"></i>{esc(i["severity"])}</span>'
                    f'{esc(i["title"])}</span>'
                    f'<span class="small">{rep}</span>'
                    f'<span>{badge(i["status"])}<div class="meta">{esc(prog)}</div></span></summary>')
            inner = [f'<p class="small"><b>Reported via:</b> {esc(i["reported_via"])}. '
                     f'<b>Evidence:</b> <a href="{esc(i["evidence"])}">{esc(i["audit"])}</a>.'
                     + (f' <b>First fix seen:</b> {esc(i["first_fixed_on"])}.' if i.get("first_fixed_on") else "")
                     + (f' <b>Status since:</b> {esc(i["status_since"])}.' if i.get("status_since") else "") + "</p>"]
            if i["kind"] == "dailymed":
                lc = roll.get("label_counts", {}) or {}
                br = roll.get("label_counts_by_role", {}) or {}
                inner.append('<table><thead><tr><th>Label status (DailyMed)</th><th class="num">All</th>'
                             '<th class="num">Original manufacturer</th><th class="num">Repackager</th></tr></thead><tbody>')
                for st in sorted(lc, key=lambda s: -lc[s]):
                    inner.append(f'<tr><td>{badge(st, st)}</td><td class="num">{lc[st]}</td>'
                                 f'<td class="num">{br.get("original", {}).get(st, 0)}</td>'
                                 f'<td class="num">{br.get("repackager", {}).get(st, 0)}</td></tr>')
                inner.append("</tbody></table>")
                inner.append(f'<p class="small muted">Per-label statuses are not re-queried here: they come from '
                             f'<a href="{esc(i["source"]["url"])}">tracker/status.csv</a>, committed by the '
                             f'<a href="{esc(i["audit_repo"])}">drug-label-dosing-audit</a> weekly CI (Wednesdays 06:37 UTC). '
                             f'UPDATED = current text present and superseded text absent; WITHDRAWN = DailyMed no longer serves the setid '
                             f'(counted as resolved); MIXED = both texts present (counted as still wrong).'
                             + (f' Note: {esc(i["note"])}' if i.get("note") else "") + "</p>")
            else:
                inner.append('<table><thead><tr><th>Probe</th><th>Test: fixed when …</th><th>Published (audit)</th>'
                             '<th>Now</th><th>Status</th></tr></thead><tbody>')
                for p in i["probes"]:
                    pub = "\n".join(f"{k} = {fmt(v)}" for k, v in p["published"].items())
                    diffs = {d["var"] for d in p["diffs_vs_published"]}
                    if p["status"] == "ERROR":
                        now = "(no data: " + p["note"] + ")"
                    else:
                        now = "\n".join((f"{k} = {fmt(v)}" + ("  ← changed" if k in diffs else ""))
                                        for k, v in p["values"].items())
                    kinds = ["API" if "api" in u.lower() else "web" for u in p["links"]]
                    seen = {}
                    labels = []
                    for k in kinds:
                        seen[k] = seen.get(k, 0) + 1
                        labels.append(k + (f" {seen[k]}" if kinds.count(k) > 1 else ""))
                    links = " · ".join(f'<a href="{esc(u)}">{lab}</a>' for u, lab in zip(p["links"], labels))
                    extra = (f'<div class="meta">first fixed {esc(p["first_fixed_on"])}</div>' if p.get("first_fixed_on") else "")
                    if p["withdrawn_is_fix"]:
                        extra += '<div class="meta">withdrawal counts as a fix</div>'
                    inner.append(
                        f'<tr><td><span class="id">{esc(p["id"])}</span><div>{esc(p["desc"])}</div>'
                        f'<div class="meta">{esc(p["source"])} · {links}</div></td>'
                        f'<td>{esc(p["fixed_means"])}<div class="meta"><code>{esc(p["fixed_if"])}</code></div></td>'
                        f'<td class="vals">{esc(pub)}</td><td class="vals">{esc(now)}</td>'
                        f'<td>{badge(p["status"])}{extra}</td></tr>')
                inner.append("</tbody></table>")
            blocks.append(f'<details class="issue" id="{esc(i["id"])}">{summ}<div class="inner">{"".join(inner)}</div></details>')

    tiles = [
        (len(issues), f"reported issues tracked ({n_reported} reported to the agency so far)"),
        (counts["FIXED"], "fixed (all probes)"),
        (counts["PARTIALLY_FIXED"], "partially fixed"),
        (counts["STILL_WRONG"], "still wrong"),
        (counts["REGRESSED"] + counts["WITHDRAWN"] + counts["UNKNOWN"], "regressed, withdrawn or unknown"),
    ]
    tiles_html = "".join(f'<div class="tile"><div class="n">{n}</div><div class="l">{esc(l)}</div></div>' for n, l in tiles)

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Do agencies fix reported data errors? Agency Accountability Tracker</title>
<meta name="description" content="A weekly, automated scoreboard of whether WHO, The DHS Program, the World Bank and FDA/DailyMed fix data errors that independent audits reported to them. Live API probes, mechanical tests, append-only history.">
<style>{CSS}</style>
</head>
<body><div class="viz-root"><main>
<div class="kicker">Agency Accountability Tracker · updated weekly · last run {esc(run_ts)}</div>
<h1>Do agencies fix reported data errors?</h1>
<p class="lede">Our audits found and verified errors in public statistics published by the <b>WHO Global Health Observatory</b>, <b>The DHS Program</b>, the <b>World Bank's World Development Indicators</b> and drug labels on <b>DailyMed</b>, and reported them to the agencies. Every week this page re-queries the agencies' own live APIs and checks, mechanically, whether each reported error is still there.</p>
<div class="tiles">{tiles_html}</div>
<p class="small muted">{len(issues) - 3} data issues are checked with {n_probes} live probes (small API requests with a fixed test, e.g. "male + female = total" or "value ≤ 100"); 3 drug-label issues summarise {n_labels} DailyMed labels. Last run: {esc(run_ts)}, {run.get("n_requests", "?")} HTTP requests in {run.get("elapsed_s", "?")} s.</p>

<h2>By agency</h2>
{summary}

<h2>Issues</h2>
<p class="small muted">Click a row for the probe-level detail: the test, the value the agency published when we audited it, today's value, and live API links. "Days ago" counts from the date we reported the issue to the date of the last run.</p>
<div class="hdr"><span>ID</span><span>Issue</span><span>Reported</span><span>Status</span></div>
{"".join(blocks)}

<h2>How it works</h2>
<ol>
<li><b>Issues.</b> One entry per root cause confirmed by an independent verification pass in each audit (<a href="https://github.com/Frostbyrne/gho-integrity-audit/blob/main/verify/CONFIRMED.md">WHO GHO</a>, <a href="https://github.com/Frostbyrne/dhs-api-audit/blob/main/verify/CONFIRMED.md">DHS</a>, <a href="https://github.com/Frostbyrne/wdi-integrity-audit/blob/main/verify/CONFIRMED.md">WDI</a>), plus the three drug-label findings of the <a href="https://github.com/Frostbyrne/drug-label-dosing-audit">DailyMed audit</a>. Report dates and channels come from each audit's outreach log.</li>
<li><b>Probes.</b> 3–10 per issue: the clearest confirmed examples plus cells drawn at random (fixed seed) from the audits' corrections files. A probe is one to three live API requests and a mechanical test that holds once the error is corrected: an identity (DALY = YLL + YLD; male, female and total consistent; aggregate ≥ sum of members), a range (share ≤ 100, estimate inside its interval), a unit/label check, or agreement with the current upstream source value. Every probe was validated against the live APIs when the tracker was built and evaluated as still wrong.</li>
<li><b>Probe status.</b> <b>Still wrong</b>: test fails and the values are exactly as published. <b>Changed, still wrong</b>: values changed but the test still fails. <b>Fixed</b>: test holds. <b>Withdrawn</b>: the record or value is gone (null). <b>API error</b>: the request failed after retries with backoff; never counted as fixed.</li>
<li><b>Issue status.</b> <b>Fixed</b>: every probe fixed (or withdrawn where withdrawal is the documented correction, e.g. impossible values that should be suppressed). <b>Partially fixed</b>: some probes fixed. <b>Still wrong</b>: none fixed. <b>Regressed</b>: fewer probes fixed than in the previous run after a fix had been seen. <b>Withdrawn</b>: records removed without that being the correction. <b>Unknown</b>: API errors prevent a verdict.</li>
<li><b>History.</b> Every run is kept in <a href="{REPO}/tree/main/history">history/</a> (one JSON per run, plus an append-only <code>changes.csv</code> of value and status changes); the date a probe was first seen fixed is preserved.</li>
<li><b>Politeness.</b> At most 2 requests per second, about {run.get("n_requests", 170)} requests per weekly run, generic User-Agent, no personal data.</li>
</ol>

<h2>Caveats</h2>
<ul>
<li><b>Probes are samples.</b> A fixed probe means those cells are now consistent, not that the whole issue (often thousands of records) is fixed. A partially fixed issue may be fully fixed in cells we do not probe, or vice versa.</li>
<li><b>Agencies may fix silently or differently.</b> A correction made in a new release, under a new indicator code, or by restructuring the data can show up here as <i>withdrawn</i> or <i>changed</i> rather than <i>fixed</i>. A value can also change for unrelated reasons (a routine data revision) and happen to satisfy or break a test.</li>
<li><b>The tests check consistency, not truth.</b> A probe can pass because the agency changed the "other" side of an identity; two probes (WDI-RC06) compare with the upstream source value at audit time.</li>
<li><b>Reporting is not uniform.</b> One WDI issue (upstream values from ILOSTAT, UIS, WHO GHED and AQUASTAT) has not yet been reported to the source agencies. Email reports may not have reached the responsible team. A short time since the report is not evidence of inaction.</li>
<li><b>DailyMed statuses are not computed here.</b> They are read from the <a href="https://github.com/Frostbyrne/drug-label-dosing-audit">drug-label-dosing-audit</a> repository's own weekly CI (Wednesdays 06:37 UTC), which checks every tracked label on DailyMed. A label update is made by the label holder through FDA, so "still wrong" there concerns label holders as much as FDA.</li>
<li><b>Snapshot values.</b> "Published (audit)" is the value the audit recorded (snapshots of 2026-12-07; checked unchanged when the probes were built on 2026-12-09).</li>
</ul>

<h2>Data and reuse</h2>
<p class="small">Machine-readable: <a href="status.json">status.json</a> (this page's data), <a href="{REPO}/blob/main/issues.json">issues.json</a> (probe definitions), <a href="{REPO}/tree/main/history">history/</a>. Code: <a href="{REPO}">{REPO}</a> (MIT). Corrections and rebuttals are welcome as issues.</p>
<p class="small muted">Built and maintained by an AI agent (Claude, Anthropic) on behalf of the repository owner. Independent project, not affiliated with WHO, The DHS Program, the World Bank or FDA.</p>
</main></div>
</body></html>
"""


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    root = argv[0] if argv else ROOT
    issues_doc = load(os.path.join(root, "issues.json"))
    latest_p = os.path.join(root, "status", "latest.json")
    latest = load(latest_p) if os.path.exists(latest_p) else {"run": {}, "issues": []}
    issues = merge(issues_doc, latest)
    docs = os.path.join(root, "docs")
    os.makedirs(docs, exist_ok=True)
    with open(os.path.join(docs, "index.html"), "w", encoding="utf-8") as f:
        f.write(render(issues, latest))
    status = {"title": "Agency Accountability Tracker", "url": PAGES, "repo": REPO, "run": latest.get("run", {}),
              "counts": {s: sum(1 for i in issues if i["status"] == s) for s in STATUS_ORDER}, "issues": issues}
    with open(os.path.join(docs, "status.json"), "w", encoding="utf-8") as f:
        json.dump(status, f, indent=1, ensure_ascii=False, default=str)
        f.write("\n")
    open(os.path.join(docs, ".nojekyll"), "w").close()
    print("built docs/index.html:", status["counts"], file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
