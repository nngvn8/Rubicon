import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from helpers.structures import OperatorSegment, PlanBar, Trace
from pipelinesteps import render_memory


class RenderMemorySmokeTests(unittest.TestCase):
    def test_trace_figure_draws_stacked_and_single(self):
        trace = Trace(t=np.array([0.0, 1.0, 2.0]), rss=np.array([1.0, 2.0, 3.0]),
                      allocation=np.array([0.0, 5.0, 5.0]), estimate=np.array([0.0, 2.5, 5.0]),
                      plans=[PlanBar("q1-1_1.pb", 0.0, 2.0, False)], operators=[OperatorSegment("q1-1_1.pb", 0.5, 1.5)])
        for stacked, axes in ((False, 2), (True, 4)):
            figure = render_memory.render_memory({"trace": trace, "title": "t", "stacked": stacked, "max_gap_s": 0.1})
            self.assertEqual(len(figure.axes), axes)

    def test_cross_scale_draws_every_view_with_missing_cell(self):
        matrix = pd.DataFrame([[-4000.0, np.nan]], index=["q1-1_1.pb"], columns=[2, 50])
        for view, panels, limits, operator_kinds in (("relative", [("Sequential", matrix)], (-20, 20), None),
                                                     ("absolute", [("Sequential", matrix)], (-4000, 4000), None),
                                                     ("spread", [("Sequential, merged (n=10)", matrix.abs())] * 2,
                                                      (0, 50), ["MATERIALIZE", "HASHJOIN_MAT"])):
            data = {"metric": "integral", "view": view, "panels": panels, "limits": limits,
                    "operator_kinds": operator_kinds}
            with self.subTest(view=view):
                self.assertEqual(len(render_memory.render_cross_scale(data).axes), len(panels) + 1)

    def test_overview_draws_with_one_and_two_scale_factors(self):
        runs = {2: {"q1-1_1.pb": {"retained": 1.0, "peak": 4.0}}, 50: {"q1-1_1.pb": {"retained": 25.0, "peak": 100.0}}}
        for scale_factors, ratios in (([50], {}), ([2, 50], {"retained": [25.0], "peak": [25.0]})):
            data = {"mode": "sequential", "runs": {scale: runs[scale] for scale in scale_factors},
                    "scale_factors": scale_factors, "queries": ["q1-1_1.pb"], "ratios": ratios}
            with self.subTest(scale_factors=scale_factors):
                self.assertEqual(len(render_memory.render_overview(data).axes), 3)


if __name__ == "__main__":
    unittest.main()
