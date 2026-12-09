"""Unit tests for probe status logic and issue roll-up (synthetic API responses, no network)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tracker"))
import engine as E  # noqa: E402


def gho(*recs):
    return {"@odata.context": "x", "value": list(recs)}


def wb(*recs):
    return [{"page": 1, "pages": 1, "per_page": 1000, "total": len(recs)}, list(recs) or None]


def dhs(*recs):
    return {"Data": list(recs)}


YLD_PROBE = {
    "id": "T-1", "requests": {"yld": "u1", "daly": "u2", "yll": "u3"},
    "vars": {k: {"req": k, "field": "NumericValue", "pick": "one"} for k in ("yld", "daly", "yll")},
    "fixed_if": "abs(yld - (daly - yll)) <= 0.05*yll + 0.1",
    "published": {"yld": 20304.57, "daly": 20304.6, "yll": 18376.6},
}


def yld_resp(yld, daly=20304.6, yll=18376.6):
    return {"yld": gho({"NumericValue": yld}) if yld is not None else gho(),
            "daly": gho({"NumericValue": daly}), "yll": gho({"NumericValue": yll})}


class ProbeStatus(unittest.TestCase):
    def test_still_wrong(self):
        self.assertEqual(E.evaluate_probe(YLD_PROBE, yld_resp(20304.57))["status"], E.STILL_WRONG)

    def test_fixed(self):
        r = E.evaluate_probe(YLD_PROBE, yld_resp(1928.0))
        self.assertEqual(r["status"], E.FIXED)

    def test_changed_still_wrong(self):
        r = E.evaluate_probe(YLD_PROBE, yld_resp(20000.0))
        self.assertEqual(r["status"], E.CHANGED_STILL_WRONG)
        diffs = E.value_diffs(YLD_PROBE["published"], r["values"])
        self.assertEqual(diffs, [{"var": "yld", "published": 20304.57, "current": 20000.0}])

    def test_withdrawn_record_removed(self):
        self.assertEqual(E.evaluate_probe(YLD_PROBE, yld_resp(None))["status"], E.WITHDRAWN)

    def test_withdrawn_null_value(self):
        self.assertEqual(E.evaluate_probe(YLD_PROBE, {**yld_resp(1.0), "yld": gho({"NumericValue": None})})["status"],
                         E.WITHDRAWN)

    def test_error_is_never_fixed(self):
        resp = yld_resp(1928.0)
        resp["daly"] = RuntimeError("HTTP 503")
        r = E.evaluate_probe(YLD_PROBE, resp)
        self.assertEqual(r["status"], E.ERROR)
        self.assertFalse(E.counts_as_fixed(YLD_PROBE, r["status"]))

    def test_error_on_unrecognised_payload(self):
        resp = yld_resp(1928.0)
        resp["yll"] = {"error": "oops"}
        self.assertEqual(E.evaluate_probe(YLD_PROBE, resp)["status"], E.ERROR)

    def test_ambiguous_match_is_error(self):
        resp = yld_resp(1928.0)
        resp["yld"] = gho({"NumericValue": 1928.0}, {"NumericValue": 5.0})
        self.assertEqual(E.evaluate_probe(YLD_PROBE, resp)["status"], E.ERROR)

    def test_identical_duplicates_not_ambiguous(self):
        resp = yld_resp(1928.0)
        resp["yld"] = gho({"NumericValue": 1928.0}, {"NumericValue": 1928.0})
        self.assertEqual(E.evaluate_probe(YLD_PROBE, resp)["status"], E.FIXED)

    def test_world_bank_message_is_error(self):
        p = {"id": "w", "requests": {"r": "u"}, "vars": {"v": {"req": "r", "field": "value"}}, "fixed_if": "v >= 0",
             "published": {"v": -53.74}}
        r = E.evaluate_probe(p, {"r": [{"message": [{"id": "120", "value": "Invalid value"}]}]})
        self.assertEqual(r["status"], E.ERROR)


class Extraction(unittest.TestCase):
    def test_world_bank_match_and_sum(self):
        resp = {"r": wb({"countryiso3code": "AFW", "country": {"id": "B3"}, "indicator": {"id": "X"}, "value": 90.0},
                        {"countryiso3code": "BEN", "country": {"id": "BJ"}, "indicator": {"id": "X"}, "value": 60.0},
                        {"countryiso3code": "TGO", "country": {"id": "TG"}, "indicator": {"id": "X"}, "value": 40.0},
                        {"countryiso3code": "NER", "country": {"id": "NE"}, "indicator": {"id": "X"}, "value": None})}
        p = {"id": "a", "requests": {"r": "u"},
             "vars": {"agg": {"req": "r", "field": "value", "match": {"countryiso3code": "AFW"}},
                      "msum": {"req": "r", "field": "value", "pick": "sum", "match": {"countryiso3code": ["BEN", "TGO", "NER"]}},
                      "n": {"req": "r", "field": "value", "pick": "n_nonnull", "match": {"countryiso3code": ["BEN", "TGO", "NER"]}}},
             "fixed_if": "agg >= 0.999*msum", "published": {"agg": 90.0, "msum": 100.0, "n": 2.0}}
        r = E.evaluate_probe(p, resp)
        self.assertEqual(r["values"], {"agg": 90.0, "msum": 100.0, "n": 2.0})
        self.assertEqual(r["status"], E.STILL_WRONG)
        resp["r"][1][0]["value"] = 100.0
        self.assertEqual(E.evaluate_probe(p, resp)["status"], E.FIXED)

    def test_aggregate_match_by_country_id(self):
        resp = {"r": wb({"countryiso3code": "", "country": {"id": "XM"}, "value": 527086})}
        v = E.extract({"req": "r", "field": "value", "match": {"country.id": "XM"}}, resp)
        self.assertEqual(v, 527086.0)

    def test_dhs_empty_string_is_missing(self):
        resp = {"r": dhs({"IndicatorId": "A", "CharacteristicCategory": "Residence", "CharacteristicLabel": "Urban",
                          "Value": 0, "DenominatorUnweighted": ""})}
        v = E.extract({"req": "r", "field": "DenominatorUnweighted",
                       "match": {"IndicatorId": "A", "CharacteristicLabel": "Urban"}}, resp)
        self.assertIsNone(v)

    def test_dhs_preferred_count(self):
        rows = [{"IndicatorId": "A", "CharacteristicCategory": "Total", "IsPreferred": 1, "Value": 99.5},
                {"IndicatorId": "A", "CharacteristicCategory": "Total", "IsPreferred": 1, "Value": 96.5},
                {"IndicatorId": "A", "CharacteristicCategory": "Total", "IsPreferred": 0, "Value": 1.0}]
        m = {"IndicatorId": "A", "CharacteristicCategory": "Total", "IsPreferred": 1}
        self.assertEqual(E.extract({"req": "r", "field": "Value", "match": m, "pick": "count_nz"}, {"r": dhs(*rows)}), 2.0)
        self.assertIsNone(E.extract({"req": "r", "field": "Value", "match": m, "pick": "count_nz"}, {"r": dhs()}))

    def test_max_dup_distinct(self):
        g = ["SpatialDim", "Dim1"]
        resp = {"r": gho({"SpatialDim": "GLOBAL", "Dim1": "A", "NumericValue": 1.0},
                         {"SpatialDim": "GLOBAL", "Dim1": "A", "NumericValue": 2.0},
                         {"SpatialDim": "GLOBAL", "Dim1": "B", "NumericValue": 2.0})}
        spec = {"req": "r", "field": "NumericValue", "pick": "max_dup_distinct", "group_by": g}
        self.assertEqual(E.extract(spec, resp), 2.0)
        self.assertIsNone(E.extract(spec, {"r": gho()}))


class Expressions(unittest.TestCase):
    def test_upper_bound_and_lead_number(self):
        env = {"v": "458 779 [376 020-458 779]", "high": 559969.4}
        self.assertFalse(E.evaluate("abs(upper_bound(v) - high) <= max(1, 0.001*high)", env))
        env["v"] = "458 779 [376 020-559 969]"
        self.assertTrue(E.evaluate("abs(upper_bound(v) - high) <= max(1, 0.001*high)", env))
        self.assertEqual(E.evaluate("lead_number(v)", {"v": "210,831"}), 210831.0)

    def test_contains_label(self):
        self.assertTrue(E.evaluate("not contains(n, 'millions') or v < 1000",
                                   {"n": "Wasted numbers (thousands)", "v": 44157.8}))
        self.assertFalse(E.evaluate("not contains(n, 'millions') or v < 1000",
                                    {"n": "Wasted numbers (millions)", "v": 44157.8}))

    def test_rejects_unsafe_code(self):
        for bad in ("__import__('os')", "v.real", "[1][0]", "open('x')"):
            with self.assertRaises(E.ProbeError):
                E.evaluate(bad, {"v": 1.0})

    def test_missing_var_raises(self):
        with self.assertRaises(E.Missing):
            E.evaluate("v >= 0", {"v": None})


def P(wfix=False):
    return {"id": "p", "withdrawn_is_fix": wfix}


class Rollup(unittest.TestCase):
    def r(self, statuses, prev=None, wfix=False):
        return E.rollup([P(wfix)] * len(statuses), statuses, prev)["status"]

    def test_all_fixed(self):
        self.assertEqual(self.r([E.FIXED, E.FIXED]), E.I_FIXED)

    def test_withdrawn_as_fix(self):
        self.assertEqual(self.r([E.FIXED, E.WITHDRAWN], wfix=True), E.I_FIXED)
        self.assertEqual(self.r([E.WITHDRAWN, E.WITHDRAWN], wfix=True), E.I_FIXED)

    def test_withdrawn_not_fix(self):
        self.assertEqual(self.r([E.WITHDRAWN, E.WITHDRAWN]), E.I_WITHDRAWN)
        self.assertEqual(self.r([E.FIXED, E.WITHDRAWN]), E.I_PARTIAL)

    def test_partial(self):
        self.assertEqual(self.r([E.FIXED, E.STILL_WRONG, E.CHANGED_STILL_WRONG]), E.I_PARTIAL)

    def test_still_wrong(self):
        self.assertEqual(self.r([E.STILL_WRONG, E.CHANGED_STILL_WRONG]), E.I_STILL)
        self.assertEqual(self.r([E.STILL_WRONG, E.ERROR]), E.I_STILL)

    def test_unknown(self):
        self.assertEqual(self.r([E.ERROR, E.ERROR]), E.I_UNKNOWN)
        self.assertEqual(self.r([E.FIXED, E.ERROR]), E.I_UNKNOWN)  # errors never count as fixed
        self.assertEqual(self.r([]), E.I_UNKNOWN)

    def test_regressed(self):
        prev = {"status": E.I_FIXED, "n_fixed": 2}
        self.assertEqual(self.r([E.FIXED, E.STILL_WRONG], prev), E.I_REGRESSED)
        self.assertEqual(self.r([E.STILL_WRONG, E.STILL_WRONG], prev), E.I_REGRESSED)
        prev = {"status": E.I_PARTIAL, "n_fixed": 1}
        self.assertEqual(self.r([E.STILL_WRONG, E.STILL_WRONG], prev), E.I_REGRESSED)

    def test_not_regressed_when_errors_or_improving(self):
        prev = {"status": E.I_FIXED, "n_fixed": 2}
        self.assertEqual(self.r([E.FIXED, E.ERROR], prev), E.I_UNKNOWN)
        prev = {"status": E.I_PARTIAL, "n_fixed": 1}
        self.assertEqual(self.r([E.FIXED, E.FIXED], prev), E.I_FIXED)
        prev = {"status": E.I_STILL, "n_fixed": 0}
        self.assertEqual(self.r([E.STILL_WRONG, E.STILL_WRONG], prev), E.I_STILL)

    def test_counts(self):
        out = E.rollup([P()] * 4, [E.FIXED, E.STILL_WRONG, E.WITHDRAWN, E.ERROR])
        self.assertEqual((out["n_fixed"], out["n_wrong"], out["n_withdrawn"], out["n_error"]), (1, 1, 1, 1))
        self.assertEqual(out["status"], E.I_PARTIAL)


class LabelRollup(unittest.TestCase):
    def test_label_statuses(self):
        self.assertEqual(E.rollup_labels({"STILL_STALE": 79})["status"], E.I_STILL)
        self.assertEqual(E.rollup_labels({"STILL_STALE": 70, "UPDATED": 9})["status"], E.I_PARTIAL)
        self.assertEqual(E.rollup_labels({"UPDATED": 5, "WITHDRAWN": 2})["status"], E.I_FIXED)
        self.assertEqual(E.rollup_labels({"UNKNOWN": 3})["status"], E.I_UNKNOWN)
        self.assertEqual(E.rollup_labels({})["status"], E.I_UNKNOWN)
        self.assertEqual(E.rollup_labels({"STILL_STALE": 79}, {"status": E.I_PARTIAL, "n_fixed": 3})["status"],
                         E.I_REGRESSED)


if __name__ == "__main__":
    unittest.main()
