"""Probe evaluation engine for the Agency Accountability Tracker.

A *probe* is a small live API request (1-3 URLs) plus a mechanical test:
  - ``vars``: named values extracted from the JSON responses,
  - ``published``: the originally published (wrong) values of those vars,
  - ``fixed_if``: a boolean expression over the vars that holds once the
    error is corrected (an identity, a range, a bound ...).

Everything here is pure (no network), so it is unit-tested with synthetic
responses in tests/.
"""
from __future__ import annotations

import ast
import math
import operator
import re

# Probe statuses
STILL_WRONG = "STILL_WRONG"
FIXED = "FIXED"
CHANGED_STILL_WRONG = "CHANGED_STILL_WRONG"
WITHDRAWN = "WITHDRAWN"
ERROR = "ERROR"

# Issue statuses
I_FIXED = "FIXED"
I_PARTIAL = "PARTIALLY_FIXED"
I_STILL = "STILL_WRONG"
I_REGRESSED = "REGRESSED"
I_WITHDRAWN = "WITHDRAWN"
I_UNKNOWN = "UNKNOWN"
ISSUE_ORDER = [I_FIXED, I_PARTIAL, I_STILL, I_REGRESSED, I_WITHDRAWN, I_UNKNOWN]


class ProbeError(Exception):
    """The response could not be interpreted (counts as ERROR, never as fixed)."""


# ---------------------------------------------------------------- extraction
def records(payload):
    """Return the list of records in a GHO / DHS / World Bank JSON payload."""
    if isinstance(payload, dict):
        if "value" in payload and isinstance(payload["value"], list):
            return payload["value"]  # GHO OData
        if "Data" in payload and isinstance(payload["Data"], list):
            return payload["Data"]  # DHS
        raise ProbeError("unrecognised JSON object (no 'value' or 'Data' list)")
    if isinstance(payload, list):
        if len(payload) >= 2 and isinstance(payload[0], dict) and "page" in payload[0]:
            return payload[1] or []  # World Bank: [meta, rows|null]
        if payload and isinstance(payload[0], dict) and "message" in payload[0]:
            raise ProbeError("World Bank API message: " + str(payload[0]["message"])[:200])
    raise ProbeError("unrecognised JSON payload")


def getpath(rec, path):
    cur = rec
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _norm(v):
    """Normalise a raw field value: '' -> None, numeric strings stay strings."""
    if v == "" or v is None:
        return None
    return v


def _match_one(rec, key, want):
    got = getpath(rec, key)
    if isinstance(want, list):
        return str(got) in {str(w) for w in want}
    return str(got) == str(want)


def matches(rec, match):
    return all(_match_one(rec, k, v) for k, v in (match or {}).items())


def _num(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").replace(" ", ""))
    except ValueError:
        return v  # keep strings (labels, display strings)


def extract(spec, responses):
    """Extract one var. ``spec``: {req, match, field, pick, group_by}."""
    recs = [r for r in records(responses[spec["req"]]) if matches(r, spec.get("match"))]
    pick = spec.get("pick", "one")
    field = spec.get("field")
    if pick == "count":
        return float(len(recs))
    if pick == "count_nz":  # like count, but None (withdrawn) when nothing matches
        return float(len(recs)) if recs else None
    if pick == "max_dup_distinct":
        # largest number of distinct `field` values among records sharing the
        # same key (group_by fields); None when no records (withdrawn)
        if not recs:
            return None
        groups = {}
        for r in recs:
            key = tuple(str(getpath(r, g)) for g in spec["group_by"])
            groups.setdefault(key, set()).add(str(_norm(getpath(r, field))))
        return float(max(len(s) for s in groups.values()))
    vals = [_num(_norm(getpath(r, field))) for r in recs]
    if pick == "one":
        if not vals:
            return None
        distinct = {repr(v) for v in vals}
        if len(distinct) > 1:
            raise ProbeError(f"ambiguous: {len(vals)} records match {spec.get('match')} with different {field}")
        return vals[0]
    nums = [v for v in vals if isinstance(v, float)]
    if pick == "n_nonnull":
        return float(len(nums))
    if not nums:
        return None
    if pick == "min":
        return min(nums)
    if pick == "max":
        return max(nums)
    if pick == "sum":
        return float(sum(nums))
    raise ProbeError(f"unknown pick {pick!r}")


# ---------------------------------------------------------------- expressions
def _upper_bound(s):
    """Upper bound inside a display string like '458 779 [376 020-458 779]'."""
    if not isinstance(s, str):
        return None
    m = re.search(r"\[\s*([-\d.,\s]+?)\s*-\s*([\d.,\s]+?)\s*\]", s)
    if not m:
        return None
    return _num(m.group(2))


def _lead_number(s):
    """Number at the start of a display string, thousands separators removed."""
    if isinstance(s, (int, float)):
        return float(s)
    if not isinstance(s, str):
        return None
    m = re.match(r"\s*(-?[\d,\s]*\.?\d+)", s)
    if not m:
        return None
    v = _num(m.group(1))
    return v if isinstance(v, float) else None


def _contains(s, sub):
    return isinstance(s, str) and sub.lower() in s.lower()


FUNCS = {
    "abs": abs, "min": min, "max": max, "round": round,
    "upper_bound": _upper_bound, "lead_number": _lead_number, "contains": _contains,
}
BINOPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
          ast.Div: operator.truediv}
CMPOPS = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
          ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}


class Missing(Exception):
    """A var used by the expression is None (record removed or value null)."""


def names_in(expr):
    return {n.id for n in ast.walk(ast.parse(expr, mode="eval")) if isinstance(n, ast.Name)} - set(FUNCS)


def evaluate(expr, env):
    """Evaluate a restricted boolean/arithmetic expression (no attribute access, no calls
    except FUNCS). Raises Missing if a referenced var is None."""
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float, str)):
            return n.value
        if isinstance(n, ast.Name):
            if n.id not in env:
                raise ProbeError(f"unknown var {n.id}")
            v = env[n.id]
            if v is None:
                raise Missing(n.id)
            return v
        if isinstance(n, ast.BinOp) and type(n.op) in BINOPS:
            return BINOPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -ev(n.operand)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return not ev(n.operand)
        if isinstance(n, ast.BoolOp):
            if isinstance(n.op, ast.And):
                return all(ev(v) for v in n.values)
            return any(ev(v) for v in n.values)
        if isinstance(n, ast.Compare):
            left = ev(n.left)
            for op, rc in zip(n.ops, n.comparators):
                right = ev(rc)
                if type(op) not in CMPOPS or not CMPOPS[type(op)](left, right):
                    return False
                left = right
            return True
        if isinstance(n, ast.IfExp):
            return ev(n.body) if ev(n.test) else ev(n.orelse)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in FUNCS and not n.keywords:
            args = [ev(a) for a in n.args]
            out = FUNCS[n.func.id](*args)
            if out is None:
                raise Missing(n.func.id + "()")
            return out
        raise ProbeError(f"disallowed expression node {type(n).__name__}")
    return ev(ast.parse(expr, mode="eval"))


# ---------------------------------------------------------------- probe status
def same(a, b):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, float) and isinstance(b, (int, float)):
        return math.isclose(a, float(b), rel_tol=1e-7, abs_tol=1e-9)
    return str(a) == str(b)


def evaluate_probe(probe, responses):
    """Evaluate a probe against already-fetched JSON responses.

    ``responses`` maps request name -> parsed JSON, or an Exception instance
    if fetching failed. Returns a dict with status, values and a note."""
    for name in probe["requests"]:
        r = responses.get(name)
        if r is None or isinstance(r, Exception):
            return {"status": ERROR, "values": {}, "note": f"request {name} failed: {r!s}"[:300]}
    try:
        values = {k: extract(spec, responses) for k, spec in probe["vars"].items()}
    except ProbeError as e:
        return {"status": ERROR, "values": {}, "note": str(e)[:300]}
    try:
        ok = bool(evaluate(probe["fixed_if"], values))
    except Missing as e:
        return {"status": WITHDRAWN, "values": values, "note": f"value missing: {e}"}
    except (ProbeError, TypeError, ZeroDivisionError, ValueError) as e:
        return {"status": ERROR, "values": values, "note": f"predicate could not be evaluated: {e}"[:300]}
    if ok:
        return {"status": FIXED, "values": values, "note": ""}
    pub = probe.get("published", {})
    unchanged = all(same(values.get(k), v) for k, v in pub.items())
    return {"status": STILL_WRONG if unchanged else CHANGED_STILL_WRONG, "values": values, "note": ""}


def value_diffs(published, values):
    """List of {var, published, current} for vars whose value differs from the published one."""
    out = []
    for k, v in published.items():
        cur = values.get(k)
        if not same(cur, v):
            out.append({"var": k, "published": v, "current": cur})
    return out


def counts_as_fixed(probe, status):
    return status == FIXED or (status == WITHDRAWN and probe.get("withdrawn_is_fix", False))


# ---------------------------------------------------------------- roll-up
def rollup(probes, statuses, previous=None):
    """Issue status from probe statuses.

    probes: list of probe dicts; statuses: list of probe statuses (same order);
    previous: optional dict {status, n_fixed} from the last run.

    FIXED            every probe fixed (or withdrawn where withdrawal is the documented fix)
    PARTIALLY_FIXED  some, not all, probes fixed (no API errors among the rest, or at least one still wrong)
    STILL_WRONG      no probe fixed and at least one still wrong (unchanged or changed)
    WITHDRAWN        every non-error probe withdrawn (records removed) without that being the fix
    UNKNOWN          API errors prevent a verdict
    REGRESSED        last run was FIXED/PARTIALLY_FIXED and fewer probes are fixed now (no errors)
    """
    n = len(statuses)
    fixed = sum(counts_as_fixed(p, s) for p, s in zip(probes, statuses))
    err = sum(s == ERROR for s in statuses)
    wrong = sum(s in (STILL_WRONG, CHANGED_STILL_WRONG) for s in statuses)
    wd = sum(s == WITHDRAWN and not counts_as_fixed(p, s) for p, s in zip(probes, statuses))
    if n == 0 or err == n:
        status = I_UNKNOWN
    elif fixed == n:
        status = I_FIXED
    elif fixed > 0 and (wrong > 0 or wd > 0):
        status = I_PARTIAL
    elif fixed > 0:  # the rest are errors
        status = I_UNKNOWN
    elif wrong > 0:
        status = I_STILL
    elif wd > 0 and err == 0:
        status = I_WITHDRAWN
    else:
        status = I_UNKNOWN
    if (previous and previous.get("status") in (I_FIXED, I_PARTIAL, I_REGRESSED)
            and status != I_UNKNOWN and err == 0 and fixed < previous.get("n_fixed", 0)):
        status = I_REGRESSED
    return {"status": status, "n_probes": n, "n_fixed": fixed, "n_wrong": wrong,
            "n_withdrawn": wd, "n_error": err}


# ---------------------------------------------------------------- DailyMed roll-up
LABEL_FIXED = {"UPDATED", "WITHDRAWN"}
LABEL_WRONG = {"STILL_STALE", "MIXED"}


def rollup_labels(counts, previous=None):
    """counts: {label_status: n}. UPDATED or WITHDRAWN (setid retired) count as resolved."""
    n = sum(counts.values())
    fixed = sum(v for k, v in counts.items() if k in LABEL_FIXED)
    wrong = sum(v for k, v in counts.items() if k in LABEL_WRONG)
    unknown = n - fixed - wrong
    if n == 0 or unknown == n:
        status = I_UNKNOWN
    elif fixed == n:
        status = I_FIXED
    elif fixed > 0 and wrong > 0:
        status = I_PARTIAL
    elif fixed > 0:
        status = I_UNKNOWN
    else:
        status = I_STILL
    if (previous and previous.get("status") in (I_FIXED, I_PARTIAL, I_REGRESSED)
            and status != I_UNKNOWN and unknown == 0 and fixed < previous.get("n_fixed", 0)):
        status = I_REGRESSED
    return {"status": status, "n_probes": n, "n_fixed": fixed, "n_wrong": wrong,
            "n_withdrawn": 0, "n_error": unknown}
