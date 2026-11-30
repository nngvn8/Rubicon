import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import plot
from helpers.structures import TimingRun
from pipelinesteps import render_timing


class RenderTimingSmokeTests(unittest.TestCase):
    def test_change_ci_draws_with_and_without_interval(self):
        table = pd.DataFrame({"percent": [5.0, 1.0], "ci_low": [1.0, np.nan], "ci_high": [9.0, np.nan],
                              "status": ["ok", "too_few_observations"], "baseline_n": [10, 3], "comparison_n": [10, 3]},
                             index=["q1.pb", "q2.pb"])
        figure = render_timing.render_change_ci({"title": "t", "queries": ["q1.pb", "q2.pb"], "table": table,
                                                 "confidence": .95, "resamples": 10, "caption": ["c"]})
        self.assertEqual(len(figure.axes), 1)

    def test_every_timing_kind_renders_from_its_prepared_data(self):
        # Tiny runs with all three metrics, two queries and three rounds; cross_scale gets two scale-factor pairs.
        def make_run(role, scale, factor):
            samples = [{"round": number, "total_response_time": factor * number, "plan_duration": factor * number / 2,
                        "operator_work": factor * number / 3} for number in (1, 2, 3)]
            return TimingRun(role=role, label=role.capitalize(), directory=Path(f"/x/{role}{scale}"),
                             results_path=Path(f"/x/{role}{scale}/results.json"),
                             benchmark={"setup": {"measured_rounds": 3, "scale_factor": scale, "workers_per_cu": 1}},
                             queries={query: {"samples": samples, "failures": []} for query in ("q1.pb", "q2.pb")})
        pair = [make_run("baseline", 2, 1.0), make_run("comparison", 2, 1.1)]
        timing = {"metrics": ["total_response_time", "plan_duration", "operator_work"], "queries_per_page": 6,
                  "change_queries_per_page": 13, "min_ci_n": 10, "bootstrap": {"resamples": 100, "confidence": .95, "seed": 0},
                  "cross_scale": {"metric": "total_response_time", "scaling_interval": [2, 50]}}
        for kind, (prepare, render) in plot.TIMING_KINDS.items():
            runs = pair + [make_run("baseline", 50, 25.0), make_run("comparison", 50, 26.0)] if kind == "cross_scale" else pair
            with self.subTest(kind):
                for _, data in prepare(runs, timing, ["q1.pb", "q2.pb"]):
                    self.assertGreaterEqual(len(render({**data, "caption": ["c"]}).axes), 1)


if __name__ == "__main__":
    unittest.main()
