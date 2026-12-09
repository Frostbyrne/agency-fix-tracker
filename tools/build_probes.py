#!/usr/bin/env python3
"""One-off builder for issues.json (run locally, not in CI).

Needs the local audit repos (~/healthdata-audit, ~/dhs-audit, ~/wdi-audit) for
corrections files, and live API access. For every probe it fetches the live
response(s), extracts the vars, checks them against the audit's published
(snapshot) values where those are known, sets ``published`` and checks that the
probe currently evaluates as not fixed. Random cells are drawn from the
corrections files with a fixed seed.

    python tools/build_probes.py > issues.json   # report on stderr
"""
from __future__ import annotations

import csv
import gzip
import json
import math
import os
import random
import sys
import time
from urllib.parse import quote

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tracker"))
import engine  # noqa: E402

HOME = os.path.expanduser("~")
SEED = 20261209
UA = {"User-Agent": "agency-fix-tracker/1.0 (+https://github.com/Frostbyrne/agency-fix-tracker)"}
CACHE = {}
NREQ = [0]
REPORT = []


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def fetch(url):
    if url in CACHE:
        return CACHE[url]
    cdir = os.environ.get("BUILD_CACHE")
    if cdir:
        import hashlib
        cp = os.path.join(cdir, hashlib.sha1(url.encode()).hexdigest() + ".json")
        if os.path.exists(cp):
            with open(cp) as f:
                CACHE[url] = json.load(f)
            return CACHE[url]
    for i in range(4):
        time.sleep(0.6)
        NREQ[0] += 1
        try:
            r = requests.get(url, headers=UA, timeout=60)
            r.raise_for_status()
            CACHE[url] = r.json()
            if cdir:
                with open(cp, "w") as f:
                    json.dump(CACHE[url], f)
            return CACHE[url]
        except Exception as e:  # noqa: BLE001
            log("  retry", url, e)
            time.sleep(3 * (i + 1))
    raise RuntimeError(url)


# ------------------------------------------------------------------ URL helpers
GHO = "https://ghoapi.azureedge.net/api/"


def gho_url(ind, key):
    parts = []
    for k, v in key.items():
        parts.append(f"{k} eq {v}" if isinstance(v, int) else f"{k} eq '{v}'")
    return GHO + ind + "?$filter=" + quote(" and ".join(parts), safe="'")


def gho_label_url(ind):
    return GHO + "Indicator?$filter=" + quote(f"IndicatorCode eq '{ind}'", safe="'")


def dhs_url(inds, survey):
    return (f"https://api.dhsprogram.com/rest/dhs/data?indicatorIds={inds}&surveyIds={survey}"
            f"&breakdown=all&f=json&perpage=5000")


def dhs_html(inds, survey):
    return (f"https://api.dhsprogram.com/rest/dhs/data?indicatorIds={inds}&surveyIds={survey}"
            f"&breakdown=all&f=html")


def wb_url(countries, inds, date):
    c = ";".join(countries) if isinstance(countries, (list, tuple)) else countries
    i = ";".join(inds) if isinstance(inds, (list, tuple)) else inds
    src = "&source=2" if ";" in i else ""
    return f"https://api.worldbank.org/v2/country/{c}/indicator/{i}?date={date}&format=json&per_page=1000{src}"


# ------------------------------------------------------------------ probe factory
def make_probe(pid, desc, requests_, vars_, fixed_if, expect=None, withdrawn_is_fix=False,
               links=None, source="", fixed_means=""):
    """Fetch live, extract, verify against expected snapshot values, set published."""
    probe = {"id": pid, "desc": desc, "source": source, "requests": requests_, "vars": vars_,
             "fixed_if": fixed_if, "fixed_means": fixed_means, "withdrawn_is_fix": withdrawn_is_fix,
             "links": links or list(requests_.values())}
    responses = {}
    for k, u in requests_.items():
        responses[k] = fetch(u)
    vals = {k: engine.extract(s, responses) for k, s in vars_.items()}
    for k, v in (expect or {}).items():
        got = vals.get(k)
        ok = (got is not None and isinstance(got, float) and isinstance(v, (int, float))
              and math.isclose(got, v, rel_tol=2e-4, abs_tol=0.051)) or str(got) == str(v)
        if not ok:
            raise AssertionError(f"{pid}: {k} live={got!r} expected snapshot {v!r}")
    probe["published"] = vals
    res = engine.evaluate_probe(probe, responses)
    REPORT.append((pid, res["status"], vals))
    if res["status"] != engine.STILL_WRONG:
        log(f"  !! {pid} evaluates {res['status']} now: {vals} {res['note']}")
    return probe


def try_probe(*a, **k):
    try:
        return make_probe(*a, **k)
    except (AssertionError, engine.ProbeError, KeyError, RuntimeError) as e:
        log("  skip:", e)
        return None


def V(req, field, match=None, pick="one", **kw):
    d = {"req": req, "field": field, "pick": pick}
    if match:
        d["match"] = match
    d.update(kw)
    return d


def corr_rows(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ================================================================== GHO
GHO_CORR = os.path.join(HOME, "healthdata-audit", "corrections", "corrections.csv.gz")


def gho_key(row):
    key = {"SpatialDim": row["location"], "TimeDim": int(float(row["year"]))}
    dims = [d.strip() for d in row["dims"].split(";") if d.strip()]
    for i, d in enumerate(dims):
        key[f"Dim{i + 1}"] = d.split("=", 1)[1]
    return key


def gho_web(ind):
    return f"https://ghoapi.azureedge.net/api/{ind}"


def keydesc(key):
    return ", ".join(str(v) for v in key.values())


def gho_rc01(pid, key, expect_yld=None, source=""):
    reqs = {k: gho_url(f"GHE_{k.upper()}RATE", key) for k in ("yld", "daly", "yll")}
    return try_probe(pid, f"GHE_YLDRATE vs GHE_DALYRATE − GHE_YLLRATE, {keydesc(key)}", reqs,
                     {k: V(k, "NumericValue") for k in reqs},
                     "abs(yld - (daly - yll)) <= 0.05*yll + 0.1",
                     expect={"yld": expect_yld} if expect_yld is not None else None, source=source,
                     fixed_means="YLD rate = DALY rate − YLL rate (within 5% of the YLL rate)")


def gho_rc04(pid, key, source=""):
    reqs = {k: gho_url(f"GHE_{k.upper()}NUM", key) for k in ("daly", "yll", "yld")}
    return try_probe(pid, f"GHE_DALYNUM vs GHE_YLLNUM + GHE_YLDNUM, {keydesc(key)}", reqs,
                     {k: V(k, "NumericValue") for k in reqs},
                     "abs(daly - yll - yld) <= 0.01*daly + 2", source=source,
                     fixed_means="DALY = YLL + YLD (within 1%)")


def build_gho():
    rows = corr_rows(GHO_CORR)
    rng = random.Random(SEED)
    by = {}
    for r in rows:
        by.setdefault(r["root_cause_id"], []).append(r)

    def sample(rc, pred, k, used=()):
        cand = [r for r in by[rc] if pred(r)]
        rng.shuffle(cand)
        return [c for c in cand if (c["IndicatorCode"], c["location"], c["year"], c["dims"]) not in used][:k * 4]

    issues = {}
    # ---- RC01
    P = [gho_rc01("GHO-RC01-P1", {"SpatialDim": "GLOBAL", "TimeDim": 2000, "Dim1": "SEX_BTSX",
                                  "Dim2": "AGEGROUP_AGEAll", "Dim3": "GHECAUSES_GHE001"},
                  20304.57031, source="CONFIRMED.md example")]
    for r in sample("RC01", lambda r: r["action"] == "replace" and r["field"] == "NumericValue", 4):
        if len([p for p in P if p]) >= 5:
            break
        P.append(gho_rc01(f"GHO-RC01-P{len([p for p in P if p]) + 1}", gho_key(r), float(r["published_value"]),
                          source=f"random corrections row (seed {SEED}), corrected {r['corrected_value']}"))
    issues["GHO-RC01"] = [p for p in P if p]

    # ---- RC02
    def rc02(pid, key, expect_v=None, source=""):
        u = gho_url("NCD_DTH_TOT", key)
        return try_probe(pid, f"NCD_DTH_TOT display upper bound vs High, {keydesc(key)}", {"r": u},
                         {"v": V("r", "Value"), "high": V("r", "High")},
                         "abs(upper_bound(v) - high) <= max(1, 0.001*high)",
                         expect={"v": expect_v} if expect_v else None, source=source,
                         fixed_means="upper bound shown in Value equals the High field")
    P = [rc02("GHO-RC02-P1", {"SpatialDim": "FRA", "TimeDim": 2001, "Dim1": "SEX_BTSX", "Dim2": "GHECAUSES_GHE060"},
              "458 779 [376 020-458 779]", "CONFIRMED.md example")]
    for r in sample("RC02", lambda r: True, 4):
        if len([p for p in P if p]) >= 5:
            break
        P.append(rc02(f"GHO-RC02-P{len([p for p in P if p]) + 1}", gho_key(r), r["published_value"],
                      f"random corrections row (seed {SEED})"))
    issues["GHO-RC02"] = [p for p in P if p]

    # ---- RC03
    def rc03(pid, ind, key, expect_n=None, source=""):
        u = gho_url(ind, key)
        return try_probe(pid, f"{ind} NumericValue vs Value, {keydesc(key)}", {"r": u},
                         {"n": V("r", "NumericValue"), "v": V("r", "Value")},
                         "n >= 1000 and abs(n - lead_number(v)) <= 0.001*n",
                         expect={"n": expect_n} if expect_n is not None else None, source=source,
                         fixed_means="NumericValue equals the thousands-separated Value (≥ 1,000 thousand hl)")
    P = [rc03("GHO-RC03-P1", "SA_0000001678", {"SpatialDim": "USA", "TimeDim": 2005}, 210.831, "CONFIRMED.md example")]
    for r in sample("RC03", lambda r: True, 4):
        if len([p for p in P if p]) >= 5:
            break
        P.append(rc03(f"GHO-RC03-P{len([p for p in P if p]) + 1}", r["IndicatorCode"], gho_key(r),
                      float(r["published_value"]), f"random corrections row (seed {SEED}), corrected {r['corrected_value']}"))
    issues["GHO-RC03"] = [p for p in P if p]

    # ---- RC04
    P = [gho_rc04("GHO-RC04-P1", {"SpatialDim": "REG7_AHIGH", "TimeDim": 2012, "Dim1": "SEX_MLE",
                                  "Dim2": "AGEGROUP_AGEAll", "Dim3": "GHECAUSES_GHE001"}, "CONFIRMED.md example"),
         gho_rc04("GHO-RC04-P2", {"SpatialDim": "GLOBAL", "TimeDim": 2000, "Dim1": "SEX_BTSX",
                                  "Dim2": "AGEGROUP_AGEAll", "Dim3": "GHECAUSES_GHE001"}, "CONFIRMED.md example (YLL > DALY)")]
    for r in sample("RC04", lambda r: r["IndicatorCode"] == "GHE_DALYNUM", 4):
        if len([p for p in P if p]) >= 5:
            break
        P.append(gho_rc04(f"GHO-RC04-P{len([p for p in P if p]) + 1}", gho_key(r), f"random corrections row (seed {SEED})"))
    issues["GHO-RC04"] = [p for p in P if p]

    # ---- RC05
    def rc05(pid, ind, key, source=""):
        u = gho_url(ind, key)
        return try_probe(pid, f"{ind} records sharing one key with different values, {keydesc(key)}", {"r": u},
                         {"maxdup": V("r", "NumericValue", pick="max_dup_distinct",
                                      group_by=["SpatialDim", "TimeDim", "Dim1", "Dim2", "Dim3", "DataSourceDim", "Comments"]),
                          "n": V("r", "NumericValue", pick="count")},
                         "maxdup <= 1", withdrawn_is_fix=True, source=source,
                         fixed_means="no two records with the same key carry different values (or records withdrawn)")
    P = []
    for r in sample("RC05", lambda r: r["action"] == "withdraw", 6):
        if len([p for p in P if p]) >= 4:
            break
        key = gho_key(r)
        P.append(rc05(f"GHO-RC05-P{len([p for p in P if p]) + 1}", r["IndicatorCode"], key, f"random corrections row (seed {SEED})"))
    issues["GHO-RC05"] = [p for p in P if p]

    # ---- RC06
    def rc06(pid, ind, key, expect_n=None, source=""):
        u = gho_url(ind, key)
        return try_probe(pid, f"{ind} NumericValue vs percentage Value, {keydesc(key)}", {"r": u},
                         {"n": V("r", "NumericValue"), "v": V("r", "Value")},
                         "n >= 1 and abs(n - lead_number(v)) <= 0.01*n",
                         expect={"n": expect_n} if expect_n is not None else None, source=source,
                         fixed_means="NumericValue equals the percentage shown in Value")
    P = [rc06("GHO-RC06-P1", "TOTENV_5", {"SpatialDim": "BHR", "TimeDim": 2012, "Dim1": "ENVCAUSE_ENVCAUSE000"}, 0.16, "CONFIRMED.md example")]
    seen_ind = {"TOTENV_5"}
    for r in sample("RC06", lambda r: True, 10):
        if len([p for p in P if p]) >= 5:
            break
        if r["IndicatorCode"] in seen_ind:
            continue
        seen_ind.add(r["IndicatorCode"])
        P.append(rc06(f"GHO-RC06-P{len([p for p in P if p]) + 1}", r["IndicatorCode"], gho_key(r),
                      float(r["published_value"]), f"random corrections row (seed {SEED})"))
    issues["GHO-RC06"] = [p for p in P if p]

    # ---- RC07 / RC08 (CI excludes point)
    def ci(pid, ind, key, source=""):
        u = gho_url(ind, key)
        return try_probe(pid, f"{ind} point vs 95% interval, {keydesc(key)}", {"r": u},
                         {"n": V("r", "NumericValue"), "lo": V("r", "Low"), "hi": V("r", "High")},
                         "lo <= n <= hi", withdrawn_is_fix=True, source=source,
                         fixed_means="Low ≤ estimate ≤ High (or the bounds withdrawn)")
    P = [ci("GHO-RC07-P1", "NUTRITION_ANAEMIA_CHILDREN_NUM", {"SpatialDim": "2", "TimeDim": 2019, "Dim1": "SEX_BTSX"}, "CONFIRMED.md (UN region 2, Africa)"),
         ci("GHO-RC07-P2", "NUTRITION_ANAEMIA_CHILDREN_NUM", {"SpatialDim": "142", "TimeDim": 2019, "Dim1": "SEX_BTSX"}, "CONFIRMED.md (UN region 142, Asia)"),
         ci("GHO-RC07-P3", "NUTRITION_ANAEMIA_CHILDREN_NUM", {"SpatialDim": "2", "TimeDim": 2005, "Dim1": "SEX_BTSX"}, "CONFIRMED.md (every year)"),
         ci("GHO-RC07-P4", "NUTRITION_ANAEMIA_CHILDREN_NUM", {"SpatialDim": "142", "TimeDim": 2012, "Dim1": "SEX_BTSX"}, "CONFIRMED.md (every year)")]
    issues["GHO-RC07"] = [p for p in P if p]
    P = [ci("GHO-RC08-P1", "SA_0000001822", {"SpatialDim": "BHS", "TimeDim": 2018, "Dim1": "SEX_MLE"}, "CONFIRMED.md example"),
         ci("GHO-RC08-P2", "SA_0000001822", {"SpatialDim": "THA", "TimeDim": 2018, "Dim1": "SEX_MLE"}, "CONFIRMED.md example"),
         ci("GHO-RC08-P3", "SA_0000001822", {"SpatialDim": "ATG", "TimeDim": 2018, "Dim1": "SEX_MLE"}, "CONFIRMED.md example")]
    for r in sample("RC08", lambda r: r["IndicatorCode"] == "SA_0000001409", 2)[:1] + \
            sample("RC08", lambda r: r["IndicatorCode"] == "SA_0000001822" and r["location"] not in ("BHS", "THA", "ATG"), 2)[:1]:
        P.append(ci(f"GHO-RC08-P{len([p for p in P if p]) + 1}", r["IndicatorCode"], gho_key(r), f"random corrections row (seed {SEED})"))
    issues["GHO-RC08"] = [p for p in P if p]

    # ---- RC09 / RC10 (unit labels)
    def label(pid, ind, bad, expect):
        return try_probe(pid, f"{ind} indicator name unit", {"m": gho_label_url(ind)},
                         {"name": V("m", "IndicatorName")},
                         f"not contains(name, '{bad}')", expect={"name": expect}, source="corrections relabel row",
                         fixed_means=f"indicator name no longer says '{bad}'")

    def label_data(pid, ind, key, bad, cond, desc):
        return try_probe(pid, f"{ind} {keydesc(key)}: value vs unit label ({desc})",
                         {"m": gho_label_url(ind), "r": gho_url(ind, key)},
                         {"name": V("m", "IndicatorName"), "v": V("r", "NumericValue")},
                         f"not contains(name, '{bad}') or {cond}", source="CONFIRMED.md example",
                         fixed_means=f"label no longer says '{bad}', or the value is plausible in that unit ({cond})")
    P = [label("GHO-RC09-P1", "HEPB_HBSAG_CARRIER", "per 100 000",
               "Hepatitis B surface antigen (HBsAG) carriers (per 100 000 population)"),
         label_data("GHO-RC09-P2", "HEPB_HBSAG_CARRIER", {"SpatialDim": "CHN", "TimeDim": 2020, "Dim1": "AGEGROUP_YEARSALL"},
                    "per 100 000", "v <= 20000", "87,447 per 100k would be 87% of China"),
         label_data("GHO-RC09-P3", "HEPB_HBSAG_CARRIER", {"SpatialDim": "GLOBAL", "TimeDim": 2020, "Dim1": "AGEGROUP_YEARSALL"},
                    "per 100 000", "v <= 20000", "283,245 per 100k is impossible")]
    issues["GHO-RC09"] = [p for p in P if p]
    P = [label("GHO-RC10-P1", "NUTWASTINGNUM", "millions",
               "Wasted numbers among children under 5 years of age (millions), model-based estimates"),
         label("GHO-RC10-P2", "NUTSEVWASTINGNUM", "millions",
               "Severe wasted numbers among children under 5 years of age (millions), model-based estimates"),
         label_data("GHO-RC10-P3", "NUTWASTINGNUM", {"SpatialDim": "GLOBAL", "TimeDim": 2022},
                    "millions", "v < 1000", "44,157.8 million wasted children is impossible"),
         label_data("GHO-RC10-P4", "NUTSEVWASTINGNUM", {"SpatialDim": "GLOBAL", "TimeDim": 2022},
                    "millions", "v < 1000", "12,655.6 million is impossible")]
    issues["GHO-RC10"] = [p for p in P if p]

    # ---- RC11 SEAR aggregates
    def sear(pid, ind, year):
        u = gho_url(ind, {"TimeDim": year})
        return try_probe(pid, f"{ind} {year}: SEAR aggregate vs range of SEAR members", {"r": u},
                         {"sear": V("r", "NumericValue", {"SpatialDim": "SEAR"}),
                          "mn": V("r", "NumericValue", {"ParentLocationCode": "SEAR", "SpatialDimType": "COUNTRY"}, pick="min"),
                          "mx": V("r", "NumericValue", {"ParentLocationCode": "SEAR", "SpatialDimType": "COUNTRY"}, pick="max")},
                         "mn - 1 <= sear <= mx + 1", withdrawn_is_fix=True, source="CONFIRMED.md (2013–2025)",
                         fixed_means="regional value lies within the range of its members (or is withdrawn)")
    P = [sear("GHO-RC11-P1", "HIV_ARTCOVERAGE", 2025), sear("GHO-RC11-P2", "HIV_ARTCOVERAGE", 2020),
         sear("GHO-RC11-P3", "HIV_ARTCOVERAGE", 2017), sear("GHO-RC11-P4", "HIV_STATUSKNOWNART", 2025),
         sear("GHO-RC11-P5", "HIV_STATUSKNOWNART", 2019)]
    issues["GHO-RC11"] = [p for p in P if p]

    # ---- RC12 FINPROTECTION
    def fin(pid, ind, loc, year):
        u = gho_url(ind, {"SpatialDim": loc, "TimeDim": year})
        return try_probe(pid, f"{ind} {loc} {year}: national vs urban/rural", {"r": u},
                         {"nat": V("r", "NumericValue", {"Dim1": "RESIDENCEAREATYPE_TOTL"}),
                          "urb": V("r", "NumericValue", {"Dim1": "RESIDENCEAREATYPE_URB"}),
                          "rur": V("r", "NumericValue", {"Dim1": "RESIDENCEAREATYPE_RUR"})},
                         "0 <= urb <= 100 and 0 <= rur <= 100 and min(urb, rur) - 0.01 <= nat <= max(urb, rur) + 0.01",
                         withdrawn_is_fix=True, source="CONFIRMED.md example",
                         fixed_means="shares within [0, 100] and national between urban and rural (or withdrawn)")
    yem = {"a": gho_url("FINPROTECTION_CATA_TOT_10_POP", {"SpatialDim": "YEM", "TimeDim": 1998}),
           "b": gho_url("FINPROTECTION_CATA_TOT_25_POP", {"SpatialDim": "YEM", "TimeDim": 1998})}
    P = [fin("GHO-RC12-P1", "FINPROTECTION_CATA_TOT_10_POP", "CPV", 2001),
         fin("GHO-RC12-P2", "FINPROTECTION_CATA_TOT_25_POP", "CPV", 2001),
         fin("GHO-RC12-P3", "FINPROTECTION_CATA_TOT_10_POP", "YEM", 1998),
         try_probe("GHO-RC12-P4", "YEM 1998: share >25% must not exceed share >10% (urban, rural)", yem,
                   {"u10": V("a", "NumericValue", {"Dim1": "RESIDENCEAREATYPE_URB"}),
                    "r10": V("a", "NumericValue", {"Dim1": "RESIDENCEAREATYPE_RUR"}),
                    "u25": V("b", "NumericValue", {"Dim1": "RESIDENCEAREATYPE_URB"}),
                    "r25": V("b", "NumericValue", {"Dim1": "RESIDENCEAREATYPE_RUR"})},
                   "u25 <= u10 and r25 <= r10", withdrawn_is_fix=True, source="CONFIRMED.md example",
                   fixed_means=">25% share ≤ >10% share in both areas (or withdrawn)")]
    issues["GHO-RC12"] = [p for p in P if p]
    return issues


if __name__ == "__main__" and os.environ.get("ONLY") == "gho":
    out = build_gho()
    for k, v in out.items():
        log(k, len(v))
    log("requests", NREQ[0])
    for r in REPORT:
        log(r[0], r[1], json.dumps(r[2], default=str)[:160])


# ================================================================== DHS
def dv(req, ind, cat, label, field="Value", byvar=None, pick="one", extra=None):
    m = {"IndicatorId": ind, "CharacteristicCategory": cat, "CharacteristicLabel": label}
    if byvar is not None:
        m["ByVariableLabel"] = byvar
    if extra:
        m.update(extra)
    return V(req, field, m, pick=pick)


def build_dhs():
    rng = random.Random(SEED + 1)
    issues = {}

    def P(lst):
        return [p for p in lst if p]

    # ---- RC1 residence rows from part of the sample
    def rc1(pid, ind, sv, src):
        r = {"r": dhs_url(ind, sv)}
        return try_probe(pid, f"{sv} {ind}: Total vs Urban/Rural rows (value and weighted N)", r,
                         {"t": dv("r", ind, "Total", "Total"), "u": dv("r", ind, "Residence", "Urban"),
                          "rr": dv("r", ind, "Residence", "Rural"),
                          "nt": dv("r", ind, "Total", "Total", "DenominatorWeighted"),
                          "nu": dv("r", ind, "Residence", "Urban", "DenominatorWeighted"),
                          "nr": dv("r", ind, "Residence", "Rural", "DenominatorWeighted")},
                         "min(u, rr) - 0.5 <= t <= max(u, rr) + 0.5 and abs(nu + nr - nt) <= 0.05*nt",
                         links=[dhs_html(ind, sv)], source=src,
                         fixed_means="Total lies between Urban and Rural and Urban N + Rural N ≈ Total N (5%)")
    issues["DHS-RC01"] = P([rc1("DHS-RC01-P1", "CN_BRFI_C_EVR", "VN1997DHS", "CONFIRMED.md example"),
                            rc1("DHS-RC01-P2", "AN_NUTS_W_SHT", "TZ1992DHS", "CONFIRMED.md example"),
                            rc1("DHS-RC01-P3", "CN_NUTS_C_HA3", "GH1993DHS", "CONFIRMED.md example"),
                            rc1("DHS-RC01-P4", "CN_NUTS_C_WA2", "BD1997DHS", "CONFIRMED.md example"),
                            rc1("DHS-RC01-P5", "CN_BRFI_C_EVR", "BR1996DHS", "CONFIRMED.md example"),
                            rc1("DHS-RC01-P6", "CN_BRFI_C_1HR", "TZ1996DHS", "CONFIRMED.md example")])

    # ---- RC2 SV_RESI 100/100
    def rc2(pid, ind, sv, src):
        r = {"r": dhs_url(ind, sv)}
        return try_probe(pid, f"{sv} {ind}: Total vs Urban/Rural response rates", r,
                         {"t": dv("r", ind, "Total", "Total"), "u": dv("r", ind, "Residence", "Urban"),
                          "rr": dv("r", ind, "Residence", "Rural")},
                         "min(u, rr) - 0.1 <= t <= max(u, rr) + 0.1", links=[dhs_html(ind, sv)], source=src,
                         fixed_means="Total rate lies between the Urban and Rural rates")
    pool = ['AL2017DHS', 'AM2016DHS', 'AO2015DHS', 'BJ2017DHS', 'BU2016DHS', 'CM2018DHS', 'CO2015DHS', 'ET2016DHS',
            'GM2019DHS', 'GN2018DHS', 'HT2016DHS', 'IA2020DHS', 'JO2017DHS', 'LB2019DHS', 'ML2018DHS', 'MM2016DHS',
            'MR2020DHS', 'MW2015DHS', 'NP2016DHS', 'PK2017DHS', 'SL2019DHS', 'SN2017DHS', 'SN2018DHS', 'SN2019DHS',
            'TL2016DHS', 'TZ2015DHS', 'UG2016DHS', 'ZA2016DHS', 'ZM2018DHS', 'ZW2015DHS']
    pick = rng.sample(pool, 3)
    issues["DHS-RC02"] = P([rc2("DHS-RC02-P1", "SV_RESI_M_INT", "MV2016DHS", "CONFIRMED.md example"),
                            rc2("DHS-RC02-P2", "SV_RESI_M_INT", "PG2017DHS", "CONFIRMED.md example"),
                            rc2("DHS-RC02-P3", "SV_RESI_M_ORR", "AF2015DHS", "CONFIRMED.md example")] +
                           [rc2(f"DHS-RC02-P{4 + i}", "SV_RESI_M_INT", s, f"random survey among the 33 with Urban = Rural = 100 (seed {SEED + 1})")
                            for i, s in enumerate(pick)])

    # ---- RC3 household indicators with population Ns
    def rc3(pid, sv, src):
        ind = "HC_CKPL_H_OUT"
        r = {"r": dhs_url(ind, sv)}
        return try_probe(pid, f"{sv} {ind}: N-weighted mean of Urban/Rural vs Total", r,
                         {"t": dv("r", ind, "Total", "Total"), "u": dv("r", ind, "Residence", "Urban"),
                          "rr": dv("r", ind, "Residence", "Rural"),
                          "nu": dv("r", ind, "Residence", "Urban", "DenominatorWeighted"),
                          "nr": dv("r", ind, "Residence", "Rural", "DenominatorWeighted")},
                         "abs((u*nu + rr*nr)/(nu + nr) - t) <= 0.2", links=[dhs_html(ind, sv)], source=src,
                         fixed_means="the published Ns reproduce the Total as the weighted mean of Urban and Rural (±0.2)")
    issues["DHS-RC03"] = P([rc3("DHS-RC03-P1", "NG2024DHS", "CONFIRMED.md example")] +
                           [rc3(f"DHS-RC03-P{2 + i}", s, "live scan: weighted mean off by > 0.3 pt")
                            for i, s in enumerate(["BF2021DHS", "LS2023DHS", "SN2023DHS", "ML2023DHS"])])

    # ---- RC4 DV_FMVL 15-19 unweighted N
    def rc4(pid, sv, src, ind="DV_FMVL_W_PAS"):
        r = {"r": dhs_url(ind, sv)}
        return try_probe(pid, f"{sv} {ind}: unweighted N of age 15-19 vs 15-17 + 18-19", r,
                         {"a": dv("r", ind, "Age (5-year groups)", "15-19", "DenominatorUnweighted"),
                          "b": dv("r", ind, "Age", "15-17", "DenominatorUnweighted"),
                          "c": dv("r", ind, "Age", "18-19", "DenominatorUnweighted")},
                         "abs(a - (b + c)) <= 1", links=[dhs_html(ind, sv)], source=src,
                         fixed_means="unweighted N(15-19) = N(15-17) + N(18-19)")
    pool = ['AF2015DHS', 'AM2016DHS', 'AO2015DHS', 'AO2023DHS', 'AZ2006DHS', 'BD2007DHS', 'BF2010DHS', 'BF2021DHS',
            'BJ2017DHS', 'BU2016DHS', 'CD2007DHS', 'CD2013DHS', 'CI2012DHS', 'CI2021DHS', 'CM2004DHS', 'CM2011DHS',
            'CM2018DHS', 'CO2000DHS', 'CO2005DHS', 'CO2010DHS', 'DR2002DHS', 'DR2007DHS', 'DR2013DHS', 'EG2014DHS',
            'ET2016DHS', 'ET2024DHS', 'GA2012DHS', 'GA2019DHS', 'GH2008DHS', 'GH2022DHS', 'GM2013DHS', 'GM2019DHS',
            'GN2024DHS', 'GU2015DHS', 'HN2011DHS', 'HT2000DHS', 'HT2006DHS', 'HT2012DHS', 'HT2016DHS']
    pick = rng.sample(pool, 4)
    issues["DHS-RC04"] = P([rc4("DHS-RC04-P1", "CD2023DHS", "CONFIRMED.md example")] +
                           [rc4(f"DHS-RC04-P{2 + i}", s, f"random survey among those with the misalignment (seed {SEED + 1})")
                            for i, s in enumerate(pick)])

    # ---- RC5 ever-married subgroup rows
    def rc5(pid, ind, sv, cat, src):
        r = {"r": dhs_url(ind, sv)}
        return try_probe(pid, f"{sv} {ind}: Total vs range of '{cat}' rows", r,
                         {"t": dv("r", ind, "Total", "Total"),
                          "mn": V("r", "Value", {"IndicatorId": ind, "CharacteristicCategory": cat}, pick="min"),
                          "mx": V("r", "Value", {"IndicatorId": ind, "CharacteristicCategory": cat}, pick="max")},
                         "mn - 0.5 <= t <= mx + 0.5", links=[dhs_html(ind, sv)], source=src,
                         fixed_means=f"the all-women Total lies within the range of its '{cat}' rows")
    issues["DHS-RC05"] = P([rc5("DHS-RC05-P1", "FE_TNPG_W_PRG", "PK1991DHS", "Education", "CONFIRMED.md example"),
                            rc5("DHS-RC05-P2", "FE_TNPG_W_CBR", "NP2001DHS", "Wealth quintile", "CONFIRMED.md example"),
                            rc5("DHS-RC05-P3", "FE_TNPG_W_PRG", "LK1987DHS", "Education", "CONFIRMED.md (LK1987)"),
                            rc5("DHS-RC05-P4", "FE_TNPG_W_PRG", "IA1999DHS", "Education", "CONFIRMED.md (IA1999)")])

    # ---- RC6 numerator sub-population, denominator everyone
    smk = ["HC_SMKH_H_DLY", "HC_SMKH_H_WLY", "HC_SMKH_H_MLY", "HC_SMKH_H_LES", "HC_SMKH_H_NEV", "HC_SMKH_H_DKM"]

    def rc6a(pid, cat, label):
        r = {"r": dhs_url(",".join(smk), "KE2014DHS")}
        vars_ = {f"s{i}": dv("r", ind, cat, label) for i, ind in enumerate(smk)}
        return try_probe(pid, f"KE2014DHS HC_SMKH_H_* ({label}): smoking-frequency distribution sums to 100", r, vars_,
                         "abs(" + " + ".join(vars_) + " - 100) <= 1", links=[dhs_html(",".join(smk), "KE2014DHS")],
                         source="CONFIRMED.md example", fixed_means="the six frequency categories sum to 100 (±1)")

    def rc6b(pid, cat, label):
        ind = "HC_LVAR_C_TOT"
        r = {"r": dhs_url(ind, "PE2012DHS")}
        return try_probe(pid, f"PE2012DHS {ind} ({label}): living-arrangement total", r,
                         {"tot": dv("r", ind, cat, label)}, "abs(tot - 100) <= 1",
                         links=[dhs_html(ind, "PE2012DHS")], source="CONFIRMED.md example",
                         fixed_means="'Children: Total' is 100 (±1)")
    issues["DHS-RC06"] = P([rc6a("DHS-RC06-P1", "Total", "Total"), rc6a("DHS-RC06-P2", "Residence", "Urban"),
                            rc6a("DHS-RC06-P3", "Residence", "Rural"), rc6b("DHS-RC06-P4", "Residence", "Urban"),
                            rc6b("DHS-RC06-P5", "Residence", "Rural"), rc6b("DHS-RC06-P6", "Wealth quintile", "Second")])

    # ---- RC7 one ID, two indicators
    def rc7(pid, ind, sv, src):
        u = (f"https://api.dhsprogram.com/rest/dhs/data?indicatorIds={ind}&surveyIds={sv}"
             f"&breakdown=national&f=json&perpage=5000")
        m = {"IndicatorId": ind, "CharacteristicCategory": "Total", "IsPreferred": 1}
        p = try_probe(pid, f"{sv} {ind}: preferred national Total rows under one IndicatorId", {"r": u},
                      {"n": V("r", "Value", m, pick="count_nz"), "mn": V("r", "Value", m, pick="min"),
                       "mx": V("r", "Value", m, pick="max")},
                      "n == 1", links=[u.replace("f=json", "f=html")], source=src,
                      fixed_means="exactly one preferred Total value per indicator ID and survey")
        if p and p["published"].get("mn") == p["published"].get("mx"):
            log("  skip (identical duplicate):", pid, sv)
            return None
        return p
    cands = {"CH_DIFP_C_FAL": ['AF2015DHS', 'AL2017DHS', 'AM2016DHS', 'AO2023DHS', 'BD2022DHS', 'BF2021DHS', 'BJ2017DHS', 'CD2023DHS'],
             "WS_HNDW_H_NUM": ['AF2015DHS', 'AM2016DHS', 'AO2023DHS', 'BD2022DHS', 'BF2021DHS', 'BJ2017DHS', 'CD2023DHS', 'ET2016DHS'],
             "CN_FDBF_C_UNW": ['AO2023DHS', 'BD2022DHS', 'BF2021DHS', 'CD2023DHS', 'CI2021DHS', 'GH2022DHS', 'KE2022DHS'],
             "CH_ARSS_C_NGO": ['ET2024DHS', 'KE2022DHS', 'MW2024DHS', 'NG2024DHS', 'TZ2022DHS'],
             "RH_ANCS_W_BLP": ['AF2015DHS', 'AL2017DHS', 'BD2017DHS', 'BJ2017DHS', 'CM2018DHS', 'CD2023DHS']}
    L = [rc7("DHS-RC07-P1", "RH_ANCS_W_BLP", "CO2010DHS", "CONFIRMED.md example")]
    for ind, svs in cands.items():
        svs = svs[:]
        rng.shuffle(svs)
        for s in svs[:3]:
            p = rc7(f"DHS-RC07-P{len(P(L)) + 1}", ind, s, f"random survey with duplicate preferred rows (seed {SEED + 1})")
            if p:
                L.append(p)
                break
    issues["DHS-RC07"] = P(L)

    # ---- RC8 knowledge > 100
    def rc8(pid, ind, sv, src):
        r = {"r": dhs_url(ind, sv)}
        return try_probe(pid, f"{sv} {ind}: largest published value", r,
                         {"mx": V("r", "Value", {"IndicatorId": ind}, pick="max")},
                         "mx <= 100", links=[dhs_html(ind, sv)], source=src,
                         fixed_means="no cell of this percentage indicator exceeds 100")
    issues["DHS-RC08"] = P([rc8("DHS-RC08-P1", "FP_KMTM_W_INJ", "BF2021DHS", "CONFIRMED.md example"),
                            rc8("DHS-RC08-P2", "FP_KMTU_W_OMD", "PH2008DHS", "CONFIRMED.md example"),
                            rc8("DHS-RC08-P3", "FP_KMTM_M_OTR", "RW2008DHS", "CONFIRMED.md example"),
                            rc8("DHS-RC08-P4", "FP_KMTM_W_FCN", "DR1999DHS", "CONFIRMED.md (DR1999 female condom)"),
                            rc8("DHS-RC08-P5", "FP_KMTU_W_OMD", "PH2022DHS", "CONFIRMED.md (PH2022)"),
                            rc8("DHS-RC08-P6", "FP_KMTM_M_INJ", "BF2021DHS", "live scan (men, same construction)")])

    # ---- RC9 ANY + NCU < 100
    def rc9(pid, sv, cat, label, src):
        inds = "FP_CUSM_W_ANY,FP_CUSM_W_NCU"
        r = {"r": dhs_url(inds, sv)}
        return try_probe(pid, f"{sv} {label}: any method + not using", r,
                         {"any": dv("r", "FP_CUSM_W_ANY", cat, label), "ncu": dv("r", "FP_CUSM_W_NCU", cat, label)},
                         "abs(any + ncu - 100) <= 0.15", links=[dhs_html(inds, sv)], source=src,
                         fixed_means="'any method' + 'not using' = 100 (±0.15)")
    issues["DHS-RC09"] = P([rc9("DHS-RC09-P1", "JO2007DHS", "Residence", "Urban", "CONFIRMED.md example"),
                            rc9("DHS-RC09-P2", "HN2011DHS", "Region", "El Paraíso", "CONFIRMED.md example"),
                            rc9("DHS-RC09-P3", "JO2007DHS", "Total", "Total", "live scan"),
                            rc9("DHS-RC09-P4", "JO2007DHS", "Residence", "Rural", "live scan"),
                            rc9("DHS-RC09-P5", "HN2011DHS", "Education", "Higher", "live scan")])

    # ---- RC10 single-survey construction errors
    dr = "CH_DIAT_C_ORI,CH_DIAT_C_ORT,CH_DIAT_C_INC"
    five = "Five years preceding the survey"

    def rc10a(pid, cat, label):
        r = {"r": dhs_url(dr, "DR1996DHS")}
        return try_probe(pid, f"DR1996DHS CH_DIAT_C_ORI ({label}): 'ORT or increased fluids' vs its parts", r,
                         {"ori": dv("r", "CH_DIAT_C_ORI", cat, label, byvar=five),
                          "ort": dv("r", "CH_DIAT_C_ORT", cat, label, byvar=five),
                          "inc": dv("r", "CH_DIAT_C_INC", cat, label, byvar=five)},
                         "ori >= max(ort, inc)", links=[dhs_html(dr, "DR1996DHS")], source="CONFIRMED.md example",
                         fixed_means="the union 'ORT or increased fluids' is at least each of its parts")

    def rc10b(pid, cat, label):
        ind = "RH_ANCP_W_TOT"
        r = {"r": dhs_url(ind, "IA1993DHS")}
        return try_probe(pid, f"IA1993DHS {ind} ({label}): ANC-provider distribution total", r,
                         {"tot": dv("r", ind, cat, label, extra={"IsPreferred": 1})}, "tot <= 100.5",
                         links=[dhs_html(ind, "IA1993DHS")], source="CONFIRMED.md example",
                         fixed_means="the distribution totals at most 100")

    def rc10c(pid, ind):
        r = {"r": dhs_url(ind, "ET2000DHS")}
        return try_probe(pid, f"ET2000DHS {ind}: education rows cover the sample", r,
                         {"nt": dv("r", ind, "Total", "Total", "DenominatorWeighted"),
                          "n1": dv("r", ind, "Education (2 groups)", "No education or primary", "DenominatorWeighted"),
                          "n2": dv("r", ind, "Education (2 groups)", "Secondary or higher", "DenominatorWeighted")},
                         "abs(n1 + n2 - nt) <= 0.05*nt", links=[dhs_html(ind, "ET2000DHS")], source="CONFIRMED.md example",
                         fixed_means="N('No education or primary') + N('Secondary or higher') ≈ Total N (5%)")
    issues["DHS-RC10"] = P([rc10a("DHS-RC10-P1", "Total", "Total"), rc10a("DHS-RC10-P2", "Residence", "Urban"),
                            rc10b("DHS-RC10-P3", "Total", "Total"), rc10b("DHS-RC10-P4", "Residence", "Rural"),
                            rc10c("DHS-RC10-P5", "CN_NUTS_C_HA2"), rc10c("DHS-RC10-P6", "CN_NUTS_C_WH2")])

    # ---- RC11 impossible derived statistics
    ten = "Ten years preceding the survey"

    def rc11(pid, ind, sv, cat, label, byvar, src):
        r = {"r": dhs_url(ind, sv)}
        return try_probe(pid, f"{sv} {ind} ({cat}: {label})", r, {"v": dv("r", ind, cat, label, byvar=byvar)},
                         "v >= 0", withdrawn_is_fix=True, links=[dhs_html(ind, sv)], source=src,
                         fixed_means="the statistic is non-negative or suppressed (withdrawn)")
    issues["DHS-RC11"] = P([rc11("DHS-RC11-P1", "CM_ECMR_C_PNX", "MA2003DHS", "Education", "Higher", ten, "CONFIRMED.md example"),
                            rc11("DHS-RC11-P2", "SV_INTV_M_MNI", "CD2023DHS", "Region", "..Tshopo", None, "CONFIRMED.md example"),
                            rc11("DHS-RC11-P3", "CM_ECMR_C_PNX", "AL2008DHS", "Education", "Higher", ten, "live scan"),
                            rc11("DHS-RC11-P4", "CM_ECMR_C_PNX", "BR1996DHS", "Education", "Higher", ten, "live scan"),
                            rc11("DHS-RC11-P5", "CM_ECMR_C_PNX", "CO2005DHS", "Region", "San Andrés", ten, "live scan")])
    return issues


if __name__ == "__main__" and os.environ.get("ONLY") == "dhs":
    out = build_dhs()
    for k, v in out.items():
        log(k, len(v))
    log("requests", NREQ[0])
    for r in REPORT:
        log(r[0], r[1], json.dumps(r[2], default=str, ensure_ascii=False)[:160])


# ================================================================== WDI
WDI_CORR = os.path.join(HOME, "wdi-audit", "corrections", "corrections.csv.gz")
WDI_MEMB = os.path.join(HOME, "wdi-audit", "data", "aggregate_membership.csv")


def wv(ind, c, field="value", pick="one", date=None):
    m = {"indicator.id": ind, "countryiso3code": c}
    if date is not None:
        m["date"] = str(date)
    return V("r", field, m, pick=pick)


def wb_web(c, ind):
    return f"https://data.worldbank.org/indicator/{ind}?locations={c}"


def build_wdi():
    rows = corr_rows(WDI_CORR)
    rng = random.Random(SEED + 2)
    memb = {r["aggregate"]: r["members"].split(";") for r in csv.DictReader(open(WDI_MEMB))}
    issues = {}

    def P(lst):
        return [p for p in lst if p]

    def one(pid, desc, c, ind, date, expr, src, means, expect=None, wfix=False):
        u = wb_url(c, ind, date)
        return try_probe(pid, desc, {"r": u}, {"v": wv(ind, c)}, expr, expect={"v": expect} if expect is not None else None,
                         withdrawn_is_fix=wfix, links=[u, wb_web(c, ind)], source=src, fixed_means=means)

    def multi(pid, desc, c, inds, date, names, expr, src, means, wfix=False):
        u = wb_url(c, inds, date)
        return try_probe(pid, desc, {"r": u}, {n: wv(i, c) for n, i in zip(names, inds)}, expr,
                         withdrawn_is_fix=wfix, links=[u] + [wb_web(c, i) for i in inds[:1]], source=src, fixed_means=means)

    # ---- RC1 negative non-hydro renewables
    L = [one("WDI-RC01-P1", "LUX 1990 EG.ELC.RNWX.ZS (non-hydro renewable share)", "LUX", "EG.ELC.RNWX.ZS", 1990,
             "v >= 0", "CONFIRMED.md example", "share is not negative (or withdrawn)", -53.74001452432825, True),
         one("WDI-RC01-P2", "GNQ 2008 EG.ELC.RNWX.ZS", "GNQ", "EG.ELC.RNWX.ZS", 2008, "v >= 0", "CONFIRMED.md example",
             "share is not negative (or withdrawn)", None, True)]
    src_inds = ["EG.ELC.COAL.ZS", "EG.ELC.NGAS.ZS", "EG.ELC.PETR.ZS", "EG.ELC.NUCL.ZS", "EG.ELC.HYRO.ZS", "EG.ELC.RNWX.ZS"]
    u = wb_url("TGO", src_inds, 2004)
    L.append(try_probe("WDI-RC01-P3", "TGO 2004: listed electricity source shares (coal, gas, oil, nuclear, hydro, non-hydro renewables)",
                       {"r": u}, {"tot": V("r", "value", {"countryiso3code": "TGO"}, pick="sum")}, "tot <= 100.5",
                       links=[u], source="CONFIRMED.md example (sum 213.9%)", fixed_means="listed source shares sum to at most 100.5%"))
    cand = [r for r in rows if r["root_cause_id"] == "RC1" and r["action"] in ("withdraw", "replace")
            and r["series_code"] in ("EG.ELC.RNWX.ZS", "EG.ELC.RNWX.KH") and float(r["published_value"]) < 0]
    rng.shuffle(cand)
    cand = [r for r in cand if (r["country_code"], r["year"]) not in (("LUX", "1990"), ("GNQ", "2008"))]
    for r in cand[:6]:
        if len(P(L)) >= 6:
            break
        L.append(one(f"WDI-RC01-P{len(P(L)) + 1}", f"{r['country_code']} {r['year']} {r['series_code']} (negative production)",
                     r["country_code"], r["series_code"], r["year"], "v >= 0",
                     f"random corrections row (seed {SEED + 2}, action {r['action']})",
                     "value is not negative (or withdrawn)", float(r["published_value"]), True))
    issues["WDI-RC01"] = P(L)

    # ---- RC2 phantom gas
    L = [one("WDI-RC02-P1", "TCD 2015 EG.ELC.NGAS.ZS (IEA: no gas-fired generation)", "TCD", "EG.ELC.NGAS.ZS", 2015,
             "v <= 0.5", "CONFIRMED.md example", "gas share ≈ 0 as in IEA (or withdrawn)", 77.81, True),
         one("WDI-RC02-P2", "TGO 2013 EG.ELC.NGAS.ZS", "TGO", "EG.ELC.NGAS.ZS", 2013, "v <= 0.5",
             "CONFIRMED.md example", "gas share ≈ 0 as in IEA (or withdrawn)", None, True)]
    cand = [r for r in rows if r["root_cause_id"] == "RC2" and r["action"] == "withdraw" and r["country_code"] not in ("TCD",)]
    rng.shuffle(cand)
    seen = set()
    for r in cand:
        if len(P(L)) >= 5:
            break
        if r["country_code"] in seen:
            continue
        seen.add(r["country_code"])
        L.append(one(f"WDI-RC02-P{len(P(L)) + 1}", f"{r['country_code']} {r['year']} EG.ELC.NGAS.ZS", r["country_code"],
                     "EG.ELC.NGAS.ZS", r["year"], "v <= 0.5", f"random corrections row (seed {SEED + 2})",
                     "gas share ≈ 0 as in IEA (or withdrawn)", float(r["published_value"]), True))
    issues["WDI-RC02"] = P(L)

    # ---- RC3 enrolment total vs components
    enr = ["SE.SEC.ENRL", "SE.SEC.ENRL.GC", "SE.SEC.ENRL.VO"]

    def rc3(pid, c, y, src):
        return multi(pid, f"{c} {y}: SE.SEC.ENRL vs SE.SEC.ENRL.GC + SE.SEC.ENRL.VO", c, enr, y, ["t", "gc", "vo"],
                     "abs(t - (gc + vo)) <= 1", src, "total = general + vocational")
    L = [rc3("WDI-RC03-P1", "SLV", 2013, "CONFIRMED.md example (stale total)"),
         rc3("WDI-RC03-P2", "CPV", 2013, "CONFIRMED.md example (stale total)"),
         rc3("WDI-RC03-P3", "SMR", 2008, "CONFIRMED.md example (stale components)")]
    cand = [r for r in rows if r["root_cause_id"] == "RC3" and r["action"] == "replace"]
    rng.shuffle(cand)
    used = {("SLV", "2013"), ("CPV", "2013"), ("SMR", "2008")}
    for r in cand:
        if len(P(L)) >= 5:
            break
        if (r["country_code"], r["year"]) in used:
            continue
        used.add((r["country_code"], r["year"]))
        L.append(rc3(f"WDI-RC03-P{len(P(L)) + 1}", r["country_code"], r["year"], f"random corrections row (seed {SEED + 2})"))
    issues["WDI-RC03"] = P(L)

    # ---- RC4 GNI per capita vs GNI / population
    def rc4(pid, c, y, src, kd="KD"):
        inds = [f"NY.GNP.PCAP.{kd}", f"NY.GNP.MKTP.{kd}", "SP.POP.TOTL"]
        return multi(pid, f"{c} {y}: NY.GNP.PCAP.{kd} vs NY.GNP.MKTP.{kd} / SP.POP.TOTL", c, inds, y, ["pc", "gni", "pop"],
                     "abs(pc*pop/gni - 1) <= 0.005", src, "per-capita GNI = GNI ÷ population (within 0.5%)")
    L = [rc4("WDI-RC04-P1", "DEU", 1984, "CONFIRMED.md example"), rc4("WDI-RC04-P2", "IRN", 1992, "CONFIRMED.md example"),
         rc4("WDI-RC04-P3", "NZL", 1973, "CONFIRMED.md example"), rc4("WDI-RC04-P4", "DNK", 1994, "CONFIRMED.md example")]
    cand = [r for r in rows if r["root_cause_id"] == "RC4" and r["rule"].startswith("identity violated")]
    rng.shuffle(cand)
    for r in cand[:4]:
        if len(P(L)) >= 6:
            break
        kd = "KN" if r["series_code"].endswith("KN") else "KD"
        L.append(rc4(f"WDI-RC04-P{len(P(L)) + 1}", r["country_code"], r["year"], f"random corrections row (seed {SEED + 2})", kd))
    issues["WDI-RC04"] = P(L)

    # ---- RC5 aggregate below member sum
    def rc5(pid, agg, ind, y, src):
        cs = [agg] + memb[agg]
        u = wb_url(cs, ind, y)
        # aggregates such as LIC come back with countryiso3code '' and a 2-letter country.id
        others = [r for r in engine.records(fetch(u)) if r["countryiso3code"] not in memb[agg]]
        amatch = ({"countryiso3code": agg} if any(r["countryiso3code"] == agg for r in others)
                  else {"country.id": others[0]["country"]["id"]} if len(others) == 1 else {"countryiso3code": agg})
        return try_probe(pid, f"{agg} {y} {ind}: aggregate vs sum of its {len(memb[agg])} members", {"r": u},
                         {"agg": V("r", "value", amatch),
                          "msum": V("r", "value", {"countryiso3code": memb[agg]}, pick="sum"),
                          "nrep": V("r", "value", {"countryiso3code": memb[agg]}, pick="n_nonnull")},
                         "agg >= 0.999*msum", links=[wb_url(agg, ind, y), wb_web(agg, ind)], source=src,
                         fixed_means="aggregate ≥ sum of its reporting members (0.1% tolerance)")
    L = [rc5("WDI-RC05-P1", "AFW", "AG.LND.FRST.K2", 2020, "CONFIRMED.md example"),
         rc5("WDI-RC05-P2", "LIC", "SH.DTH.NMRT", 2020, "CONFIRMED.md example"),
         rc5("WDI-RC05-P3", "MNA", "IT.MLT.MAIN", 2000, "CONFIRMED.md example"),
         rc5("WDI-RC05-P4", "PST", "DC.DAC.ISLL.CD", 2020, "CONFIRMED.md example (published as 0)")]
    cand = [r for r in rows if r["root_cause_id"] == "RC5" and r["action"] == "replace" and r["country_code"] in memb]
    rng.shuffle(cand)
    for r in cand[:5]:
        if len(P(L)) >= 6:
            break
        L.append(rc5(f"WDI-RC05-P{len(P(L)) + 1}", r["country_code"], r["series_code"], r["year"],
                     f"random corrections row (seed {SEED + 2}); member sum {float(r['corrected_value']):,.0f}"))
    issues["WDI-RC05"] = P(L)

    # ---- RC6 stale vs current source
    def between(pid, c, base, y, src, sexed=None):
        inds = sexed or [base, base.replace(base.split(".")[-1], "MA." + base.split(".")[-1]) if False else base + ".MA", base + ".FE"]
        return multi(pid, f"{c} {y}: {inds[0]} total vs male/female", c, inds, y, ["t", "m", "f"],
                     "min(m, f) - 0.05 <= t <= max(m, f) + 0.05", src, "total lies between the male and female values")
    L = [between("WDI-RC06-P1", "MNG", "SE.PRM.TENR", 2005, "CONFIRMED.md example (UIS 90.68/90.73/90.62)"),
         between("WDI-RC06-P2", "MUS", None, 1984, "CONFIRMED.md example (sex values are contributions)",
                 ["SL.TLF.CACT.NE.ZS", "SL.TLF.CACT.MA.NE.ZS", "SL.TLF.CACT.FE.NE.ZS"]),
         one("WDI-RC06-P3", "DOM 2013 SE.SEC.UNER.LO.ZS vs current UIS (2.31)", "DOM", "SE.SEC.UNER.LO.ZS", 2013,
             "abs(v - 2.31) <= 0.05", "CONFIRMED.md example", "matches the current UIS value 2.31 (±0.05)", 0.9782195196),
         one("WDI-RC06-P4", "ABW 2014 SE.PRM.ENRR.MA vs current UIS (115.92)", "ABW", "SE.PRM.ENRR.MA", 2014,
             "abs(v - 115.92) <= 0.05", "CONFIRMED.md example", "matches the current UIS value 115.92 (±0.05)", 117.5531914894),
         one("WDI-RC06-P5", "GMB 2013 SE.SEC.CMPT.LO.MA.ZS vs current UIS (53.70)", "GMB", "SE.SEC.CMPT.LO.MA.ZS", 2013,
             "abs(v - 53.70) <= 0.05", "CONFIRMED.md example", "matches the current UIS value 53.70 (±0.05)", 54.4721831859)]
    issues["WDI-RC06"] = P(L)

    # ---- RC7 upstream impossible values
    L = [between("WDI-RC07-P1", "PRY", None, 1993, "CONFIRMED.md (ILOSTAT)",
                 ["SL.UEM.TOTL.NE.ZS", "SL.UEM.TOTL.MA.NE.ZS", "SL.UEM.TOTL.FE.NE.ZS"]),
         between("WDI-RC07-P2", "SGP", None, 2005, "CONFIRMED.md (ILOSTAT)",
                 ["SL.UEM.TOTL.NE.ZS", "SL.UEM.TOTL.MA.NE.ZS", "SL.UEM.TOTL.FE.NE.ZS"]),
         between("WDI-RC07-P3", "PRI", None, 2002, "CONFIRMED.md (ILOSTAT, ages 15-24)",
                 ["SL.UEM.1524.NE.ZS", "SL.UEM.1524.MA.NE.ZS", "SL.UEM.1524.FE.NE.ZS"]),
         between("WDI-RC07-P4", "MNE", None, 2006, "CONFIRMED.md (UIS)",
                 ["SE.PRM.UNER.ZS", "SE.PRM.UNER.MA.ZS", "SE.PRM.UNER.FE.ZS"]),
         multi("WDI-RC07-P5", "AZE 2002: out-of-pocket vs domestic private health spending (% of CHE)", "AZE",
               ["SH.XPD.OOPC.CH.ZS", "SH.XPD.PVTD.CH.ZS"], 2002, ["oop", "pvt"], "oop <= pvt + 0.01",
               "CONFIRMED.md (WHO GHED)", "out-of-pocket ≤ domestic private (its parent)"),
         one("WDI-RC07-P6", "BRN 2010 ER.H2O.FWDM.ZS (domestic share of withdrawal)", "BRN", "ER.H2O.FWDM.ZS", 2010,
             "v <= 100", "CONFIRMED.md (AQUASTAT)", "share ≤ 100%", 164.673913)]
    issues["WDI-RC07"] = P(L)

    # ---- RC8 Bolivia water
    sh = ["ER.H2O.FWAG.ZS", "ER.H2O.FWDM.ZS", "ER.H2O.FWIN.ZS"]
    L = [multi("WDI-RC08-P1", "BOL 2020: agricultural + domestic + industrial withdrawal shares", "BOL", sh, 2020,
               ["ag", "dm", "ind"], "abs(ag + dm + ind - 100) <= 1.5", "CONFIRMED.md example", "sector shares sum to 100%"),
         multi("WDI-RC08-P2", "BOL 2021: agricultural + domestic + industrial withdrawal shares", "BOL", sh, 2021,
               ["ag", "dm", "ind"], "abs(ag + dm + ind - 100) <= 1.5", "CONFIRMED.md example", "sector shares sum to 100%")]
    for k, y in ((3, 2020), (4, 2022)):
        u = wb_url("BOL", "ER.H2O.FWTL.K3", f"2019:{y}")
        L.append(try_probe(f"WDI-RC08-P{k}", f"BOL ER.H2O.FWTL.K3: {y} total withdrawal vs 2019", {"r": u},
                           {"y0": wv("ER.H2O.FWTL.K3", "BOL", date=2019), "y1": wv("ER.H2O.FWTL.K3", "BOL", date=y)},
                           "y1 >= 0.5*y0", links=[u, wb_web("BOL", "ER.H2O.FWTL.K3")], source="CONFIRMED.md example",
                           fixed_means=f"{y} total is no longer a ~6× drop from 2019 (≥ half of 2019)"))
    issues["WDI-RC08"] = P(L)
    return issues


if __name__ == "__main__" and os.environ.get("ONLY") == "wdi":
    out = build_wdi()
    for k, v in out.items():
        log(k, len(v))
    log("requests", NREQ[0])
    for r in REPORT:
        log(r[0], r[1], json.dumps(r[2], default=str, ensure_ascii=False)[:160])


# ================================================================== metadata + main
GHO_AUDIT = {"audit": "WHO GHO integrity audit", "audit_repo": "https://github.com/Frostbyrne/gho-integrity-audit",
             "evidence": "https://github.com/Frostbyrne/gho-integrity-audit/blob/main/verify/CONFIRMED.md",
             "agency": "WHO (Global Health Observatory)", "reported_on": "2026-12-07",
             "reported_via": "Email to the GHO team (gho_info@who.int), all 12 root causes with evidence and corrections links"}
DHS_AUDIT = {"audit": "DHS STATcompiler API audit", "audit_repo": "https://github.com/Frostbyrne/dhs-api-audit",
             "evidence": "https://github.com/Frostbyrne/dhs-api-audit/blob/main/verify/CONFIRMED.md",
             "agency": "The DHS Program", "reported_on": "2026-12-07",
             "reported_via": "Email to api@dhsprogram.com linking the evidence for all 11 root causes (no DHS User Forum post yet)"}
WDI_AUDIT = {"audit": "World Bank WDI integrity audit", "audit_repo": "https://github.com/Frostbyrne/wdi-integrity-audit",
             "evidence": "https://github.com/Frostbyrne/wdi-integrity-audit/blob/main/verify/CONFIRMED.md",
             "agency": "World Bank (World Development Indicators)", "reported_on": "2026-12-07",
             "reported_via": "Email to data@worldbank.org (WDI team), items 1-6 and 8"}
DM_AUDIT = {"audit": "Drug label dosing audit (DailyMed)", "audit_repo": "https://github.com/Frostbyrne/drug-label-dosing-audit",
            "evidence": "https://github.com/Frostbyrne/drug-label-dosing-audit",
            "agency": "FDA / DailyMed (label holders)", "reported_on": "2026-12-07",
            "reported_via": "Email to FDA CDER Division of Drug Information (druginfo@fda.hhs.gov); labelers not contacted (no verified address)"}

META = {
    "GHO-RC01": (GHO_AUDIT, "GHE_YLDRATE (YLDs per 100,000) mostly contains DALY rates", "HIGH"),
    "GHO-RC02": (GHO_AUDIT, "NCD_DTH_TOT: displayed upper bound replaced by the point estimate", "MEDIUM"),
    "GHO-RC03": (GHO_AUDIT, "Alcohol production & trade (8 indicators): NumericValue 1000× too small", "HIGH"),
    "GHO-RC04": (GHO_AUDIT, "GHE burden counts don't add up (DALY ≠ YLL + YLD)", "HIGH"),
    "GHO-RC05": (GHO_AUDIT, "Foodborne disease burden (14 indicators): duplicate keys, hazard identity dropped", "DATA LOSS"),
    "GHO-RC06": (GHO_AUDIT, "Percentages stored as fractions (TOTENV, LEAD, SHS indicators)", "HIGH"),
    "GHO-RC07": (GHO_AUDIT, "Anaemia counts: UN-region uncertainty bounds lost a digit", "MEDIUM"),
    "GHO-RC08": (GHO_AUDIT, "Alcohol consumption (SDG 3.5.2 family): 95% CIs that exclude their own estimate", "MEDIUM"),
    "GHO-RC09": (GHO_AUDIT, "Hepatitis B carriers labelled “per 100 000” are counts in thousands", "MEDIUM"),
    "GHO-RC10": (GHO_AUDIT, "Child wasting counts labelled “millions” are thousands", "MEDIUM"),
    "GHO-RC11": (GHO_AUDIT, "SEAR regional HIV treatment coverage is impossible (below every member)", "HIGH"),
    "GHO-RC12": (GHO_AUDIT, "SDG 3.8.2 financial hardship: corrupt urban/rural cells", "HIGH"),
    "DHS-RC01": (DHS_AUDIT, "Urban/rural rows built from part of the sample (older surveys)", "HIGH"),
    "DHS-RC02": (DHS_AUDIT, "Men's response rates of 100% by residence, computed on the wrong base", "HIGH"),
    "DHS-RC03": (DHS_AUDIT, "Household indicators carry population denominators (wrong base)", "MEDIUM"),
    "DHS-RC04": (DHS_AUDIT, "Domestic-violence indicators: misaligned unweighted N for ages 15-19", "MEDIUM"),
    "DHS-RC05": (DHS_AUDIT, "Ever-married samples: subgroup rows not adjusted to all women", "HIGH"),
    "DHS-RC06": (DHS_AUDIT, "Numerator from a sub-population divided by everyone", "HIGH"),
    "DHS-RC07": (DHS_AUDIT, "One indicator ID carries two different indicators", "HIGH"),
    "DHS-RC08": (DHS_AUDIT, "“Knowledge of a method” above 100%: components summed instead of combined", "HIGH"),
    "DHS-RC09": (DHS_AUDIT, "Contraceptive use: 'any method' recalculated, 'not using' left unchanged", "MEDIUM"),
    "DHS-RC10": (DHS_AUDIT, "Single-survey construction errors (DR1996, IA1993, ET2000)", "HIGH"),
    "DHS-RC11": (DHS_AUDIT, "Impossible derived statistics published instead of suppressed", "MEDIUM"),
    "WDI-RC01": (WDI_AUDIT, "Non-hydro renewable electricity derived by subtracting mismatched inputs (negative shares)", "HIGH"),
    "WDI-RC02": (WDI_AUDIT, "Gas-fired electricity that IEA does not report", "HIGH"),
    "WDI-RC03": (WDI_AUDIT, "Secondary enrolment total and its components from two different UIS vintages", "MEDIUM"),
    "WDI-RC04": (WDI_AUDIT, "Constant-price GNI per capita ≠ constant-price GNI ÷ population", "HIGH"),
    "WDI-RC05": (WDI_AUDIT, "Regional and income-group totals below the sum of their own members", "HIGH"),
    "WDI-RC06": (WDI_AUDIT, "Values that no longer match the current source (UIS, ILOSTAT)", "MEDIUM"),
    "WDI-RC07": (dict(WDI_AUDIT, agency="Upstream sources via WDI (ILOSTAT, UNESCO UIS, WHO GHED, FAO AQUASTAT)",
                      reported_on=None,
                      reported_via="not yet reported: drafts to ILOSTAT, UIS, WHO GHED and AQUASTAT are unsent; "
                                   "the World Bank email only noted the item as upstream"),
                 "Impossible values already in the source agencies' data (republished by WDI)", "MEDIUM"),
    "WDI-RC08": (WDI_AUDIT, "Bolivia's water withdrawal understated six-fold in 2020-2022", "HIGH"),
}

DM_URL = "https://raw.githubusercontent.com/Frostbyrne/drug-label-dosing-audit/main/tracker/status.csv"
DRUGS = [
    ("DM-METFORMIN", "metformin", "Metformin IR: 79 labels still define the renal contraindication by serum creatinine (no eGFR)", "HIGH"),
    ("DM-FAMOTIDINE", "famotidine", "Famotidine: 27 labels still adjust the dose only below CrCl 50 mL/min (pre-2018 text)", "MEDIUM"),
    ("DM-ALLOPURINOL", "allopurinol", "Allopurinol: 56 labels still use the pre-2023 CrCl dosing bands", "MEDIUM"),
]


def main():
    built = {}
    built.update(build_gho())
    built.update(build_dhs())
    built.update(build_wdi())
    issues = []
    for iid, (aud, title, sev) in META.items():
        probes = built.get(iid, [])
        if not 3 <= len(probes) <= 10:
            log(f"!! {iid} has {len(probes)} probes")
        issues.append({"id": iid, "kind": "probes", "title": title, "severity": sev, **aud, "probes": probes})
    for iid, drug, title, sev in DRUGS:
        issues.append({"id": iid, "kind": "dailymed", "title": title, "severity": sev, **DM_AUDIT,
                       "source": {"url": DM_URL, "drug": drug,
                                  "note": "Per-label status from the drug-label-dosing-audit weekly CI (Wednesdays 06:37 UTC)"}})
    doc = {"version": "1.0.0", "built": time.strftime("%Y-%m-%d"), "seed": SEED,
           "note": "Probes and published values built by tools/build_probes.py and validated against the live APIs.",
           "issues": issues}
    json.dump(doc, sys.stdout, indent=1, ensure_ascii=False)
    sys.stdout.write("\n")
    log("requests", NREQ[0], "probes", sum(len(i.get("probes", [])) for i in issues))
    bad = [r for r in REPORT if r[1] != engine.STILL_WRONG]
    log("probes not STILL_WRONG at build:", bad)


if __name__ == "__main__" and not os.environ.get("ONLY"):
    main()
