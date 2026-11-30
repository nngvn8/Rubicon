import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from helpers.structures import TimingRun
from pipelinesteps import prepare_timing as prep


def make_run(role, values, scale=2, label=None, metric="total_response_time", rounds=None):
    samples = [{"round": i + 1, metric: value} for i, value in enumerate(values)]
    return TimingRun(role=role, label=label or role, directory=Path(f"/x/{role}"),
                     results_path=Path(f"/x/{role}/results.json"),
                     benchmark={"setup": {"measured_rounds": rounds or len(values), "scale_factor": scale,
                                          "workers_per_cu": 1}},
                     queries={"q1.pb": {"samples": samples, "failures": []}})


class PrepareTimingTests(unittest.TestCase):
    def test_percent_change_uses_medians_and_guards_zero_baseline(self):
        self.assertEqual(prep.percent_change(2.0, 3.0), 50)
        self.assertTrue(np.isnan(prep.percent_change(0.0, 3.0)))
        self.assertTrue(np.isnan(prep.percent_change(float("nan"), 3.0)))

    def test_paginate_splits_in_order(self):
        self.assertEqual(prep.paginate(["a", "b", "c"], 2), [["a", "b"], ["c"]])

    def test_series_leaves_gaps_for_null_values(self):
        run = make_run("baseline", [1, None, 3])
        series = prep.timing_series(run, "q1.pb", "total_response_time")
        self.assertEqual(series.dropna().median(), 2)
        self.assertEqual(len(series), 3)

    def test_observation_counts(self):
        run = make_run("baseline", [1, None, 5], rounds=4)
        row = prep.observation_counts([run], ["Base"], ["q1.pb"], ["total_response_time"])[0]
        self.assertEqual((row["n"], row["expected"], row["median"]), (2, 4, 3))

    def test_bootstrap_interval_of_constant_samples_is_the_point(self):
        settings = {"resamples": 2000, "confidence": .95}
        result = prep.bootstrap_change(np.full(10, 2.0), np.full(10, 3.0), settings, seed=1, min_ci_n=10)
        self.assertEqual((result["status"], result["percent"], result["ci_low"], result["ci_high"]), ("ok", 50, 50, 50))

    def test_bootstrap_omits_interval_below_min_ci_n(self):
        settings = {"resamples": 100, "confidence": .95}
        result = prep.bootstrap_change(np.full(9, 2.0), np.full(10, 3.0), settings, seed=1, min_ci_n=10)
        self.assertEqual(result["status"], "too_few_observations")
        self.assertEqual(result["percent"], 50)
        self.assertTrue(np.isnan(result["ci_low"]))

    def test_metric_comparison_changes(self):
        runs = [make_run("baseline", [1, 3]), make_run("comparison", [3, 5])]
        timing = {"metrics": ["total_response_time"]}
        data = prep.prepare_metric_comparison(runs, timing, ["q1.pb"])[0][1]
        self.assertEqual(data["percent"]["total_response_time"][0], 100)

    def test_duration_exceedance_counts_strictly_greater_rounds(self):
        samples = [{"round": 1, "plan_duration": 2, "operator_work": 1},
                   {"round": 2, "plan_duration": 1, "operator_work": 1},
                   {"round": 3, "plan_duration": 3, "operator_work": None}]
        run = make_run("baseline", [])
        run.queries["q1.pb"]["samples"] = samples
        panel = prep.prepare_duration_exceedance([run, run], {}, ["q1.pb"])[0][1]["panels"][0]
        self.assertEqual((panel["counts"], panel["totals"]), ([1], [2]))

    def test_cross_scale_heat_and_ratios(self):
        runs = [make_run("baseline", [2, 2], scale=2), make_run("comparison", [1, 1], scale=2),
                make_run("baseline", [4, 4], scale=4), make_run("comparison", [4, 4], scale=4)]
        timing = {"cross_scale": {"metric": "total_response_time", "scaling_interval": [2, 4]}}
        data = prep.prepare_cross_scale(runs, timing, ["q1.pb"])[0][1]
        self.assertEqual(data["heat"].tolist(), [[-50.0, 0.0]])
        self.assertEqual([ratio[0] for ratio in data["ratios"]], [2.0, 4.0])

    def test_rounds_share_the_baseline_median_and_keep_failure_gaps(self):
        runs = [make_run("baseline", [1, 3]), make_run("comparison", [4, None])]
        timing = {"metrics": ["total_response_time"], "queries_per_page": 6}
        path, data = prep.prepare_rounds(runs, timing, ["q1.pb"])[0]
        baseline, comparison = data["panels"][0]["series"]
        self.assertEqual((path, data["panels"][0]["reference"]), ("rounds/total_response_time_01.png", 2))
        self.assertEqual((baseline["percent"].tolist(), baseline["median_percent"]), ([-50, 50], 0))
        self.assertEqual(comparison["percent"][0], 100)
        self.assertTrue(np.isnan(comparison["percent"][1]))
        self.assertEqual((comparison["n"], comparison["median_percent"]), (1, 100))

    def test_metric_relationships_use_own_plan_duration_and_shared_label_unit(self):
        # 0.2 s and 0.5 s fit both ms and s; the larger unit wins and is shared. Response time is 1.5 x plan duration.
        run = make_run("baseline", [])
        run.queries = {query: {"samples": [{"round": 1, "plan_duration": duration,
                                               "total_response_time": 1.5 * duration}], "failures": []}
                          for query, duration in (("q1.pb", 0.2), ("q2.pb", 0.5))}
        timing = {"metrics": ["plan_duration", "total_response_time"]}
        panel = prep.prepare_metric_relationships([run, run], timing, ["q1.pb", "q2.pb"])[0][1]["panels"][0]
        self.assertEqual(panel["labels"], ["q1 · 0.200 s", "q2 · 0.500 s"])
        np.testing.assert_allclose(panel["positions"]["plan_duration"], [0, 0])
        np.testing.assert_allclose(panel["positions"]["total_response_time"], [50, 50])


if __name__ == "__main__":
    unittest.main()
