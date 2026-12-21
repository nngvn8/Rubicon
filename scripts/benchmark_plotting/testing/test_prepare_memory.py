import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from helpers.structures import MemoryRun, Operator, OperatorName, Plan
from pipelinesteps import prepare_memory

MIB = 1024 ** 2
COLUMNS = ["t_ns", "plan", "item", "value", "kind", "alloc_id"]
DIRECTORY = Path("/x/run")
CROSS_BENCHMARK = {"setup": {"execution_mode": "sequential", "scale_factor": 2}, "mat_merging": {"into_join": False}}


def make_run(events, plans, samples=None, benchmark=None):
    # A loaded run with curves; plans as dicts with every Plan field.
    run = MemoryRun(directory=DIRECTORY, summary_path=DIRECTORY / "memory_summary.json",
                    rss_path=DIRECTORY / "memory_samples.csv", events_path=DIRECTORY / "memtrack_events.csv",
                    benchmark=benchmark or {"setup": {}}, memory={"baseline_bytes": 100 * MIB},
                    plans=[Plan(**plan) for plan in plans], rss_samples=samples, events=events)
    return prepare_memory.prepare_curves(run)

# Plan 1, operator 1 (0..40): buffer 7 allocated 100 at t=10, shrunk by 40 at t=20, freed (60) at t=50;
# buffer 8 allocated 30 at t=30 and never shrunk, freed at t=60.
# Plan 1, operator 2 (15..20, overlapping): temporary of 50, released at t=20, the same instant as the shrink.
EVENTS = pd.DataFrame([
    (0, 1, 1, 0, 3, 0), (10, 1, 1, 100, 0, 7), (20, 1, 1, -40, 1, 7), (30, 1, 1, 30, 0, 8), (40, 1, 1, 0, 3, 0),
    (50, 1, 1, -60, 2, 0), (60, 1, 1, -30, 2, 0),
    (15, 1, 2, 50, 3, 0), (20, 1, 2, 0, 3, 0),
    (5, 9, 1, 999, 3, 0),  # other plan, must be ignored
], columns=COLUMNS)


def cross_values(table: pd.DataFrame, metric: str) -> list:
    # Values of one metric in round order.
    return table[table["metric"] == metric].sort_values("round")["value"].tolist()


def cross_rows(cells: list[tuple]) -> pd.DataFrame:
    # Long-table rows from (merged, scale, query, value), sequential mode, metric peak, numbered rounds.
    rows = [("sequential", merged, scale, query, "peak", number, value)
            for number, (merged, scale, query, value) in enumerate(cells, 1)]
    return pd.DataFrame(rows, columns=prepare_memory.CROSS_COLUMNS)


class MemoryCurvesTests(unittest.TestCase):
    def test_operator_curves(self):
        operators, _ = prepare_memory.memory_curves(EVENTS, [1])
        operator = operators[(1, 1)]
        self.assertEqual(operator.t.tolist(), [0, 10, 20, 30, 40, 50, 60])
        self.assertEqual(operator.allocation.tolist(), [0, 100, 60, 90, 90, 30, 0])

        # Buffer 7 ramps 10..20 to its final 60; buffer 8 is never shrunk and ramps 30..40 (operator end) to 30.
        # The frees are vertical: two points each, before and after.
        self.assertEqual(operator.estimate_t.tolist(), [0, 10, 20, 30, 40, 50, 50, 60, 60])
        self.assertEqual(operator.estimate.tolist(), [0, 0, 60, 60, 90, 90, 30, 30, 0])
        self.assertEqual((operator.start_ns, operator.end_ns, operator.retained), (0, 40, 90))
        self.assertEqual(operators[(1, 2)].estimate_t.tolist(), [15, 15, 20, 20])
        self.assertEqual(operators[(1, 2)].estimate.tolist(), [0, 50, 50, 0])
        self.assertNotIn((9, 1), operators)

    def test_plan_curves_sum_operators_once_per_instant(self):
        plan = prepare_memory.memory_curves(EVENTS, [1])[1][1]
        self.assertEqual(plan.t.tolist(), [0, 10, 15, 20, 30, 40, 50, 60])
        self.assertEqual(plan.allocation.tolist(), [0, 100, 150, 60, 90, 90, 30, 0])

        # The temporary of operator 2 adds on top of buffer 7's ramp. At t=20 it ends exactly when buffer 7
        # reaches 60: 110 just before, 60 after.
        self.assertEqual(plan.estimate_t.tolist(), [0, 10, 15, 15, 20, 20, 30, 40, 50, 50, 60, 60])
        self.assertEqual(plan.estimate.tolist(), [0, 0, 30, 80, 110, 60, 60, 90, 90, 30, 30, 0])

        # Span over both operators (0..40 and 15..20); retained outputs summed (90 + 0).
        self.assertEqual((plan.start_ns, plan.end_ns, plan.retained), (0, 40, 90))

    def test_summed_operator_estimates_equal_the_plan_estimate(self):
        # Operator 2's temporary ends at t=20 exactly when buffer 7's ramp ends: the sum keeps 110 before, 60 after.
        operators, plans = prepare_memory.memory_curves(EVENTS, [1])
        t, values = prepare_memory.summed_estimate(list(operators.values()))
        self.assertEqual(t.tolist(), plans[1].estimate_t.tolist())
        self.assertEqual(values.tolist(), plans[1].estimate.tolist())

    def test_estimate_ramps_each_buffer_over_its_own_lifetime(self):
        # Two buffers allocated together at t=0, shrunk to 60 at t=10 and t=20: at t=10 the second one is
        # half way (30), not still at 0.
        events = pd.DataFrame([(0, 1, 1, 0, 3, 0), (0, 1, 1, 100, 0, 1), (0, 1, 1, 100, 0, 2),
                               (10, 1, 1, -40, 1, 1), (20, 1, 1, -40, 1, 2), (30, 1, 1, 0, 3, 0)], columns=COLUMNS)
        plan = prepare_memory.memory_curves(events, [1])[1][1]
        self.assertEqual(plan.estimate_t.tolist(), [0, 10, 20, 30])
        self.assertEqual(plan.estimate.tolist(), [0, 90, 120, 120])

    def test_estimate_on_grid_is_a_straight_line(self):
        plan = prepare_memory.memory_curves(EVENTS, [1])[1][1]
        grid = np.array([-5, 0, 17.5, 20, 45, 70])
        self.assertEqual(prepare_memory.line_sum([plan], grid).tolist(), [0, 0, 95, 60, 90, 0])

    def test_plan_metrics_and_cross_metrics(self):
        events = EVENTS.copy()
        events[["value"]] = events[["value"]] * MIB
        run = make_run(events, [{"plan_id": 1, "query": "q1-1_1.pb", "round": 1, "warmup": False,
                                 "start_ns": 6, "end_ns": 40}], benchmark=CROSS_BENCHMARK)

        # Overview: retained outputs at operator end and the allocation peak.
        metrics = prepare_memory.plan_metrics(run)["q1-1_1.pb"]
        self.assertAlmostEqual(metrics["retained"], 90)
        self.assertAlmostEqual(metrics["peak"], 150)

        # Cross-scale: estimate peak (110 just before t=20); trapezoids over the window 6..40 on the points
        # 6:0, 10:0, 15:30|80, 20:110|60, 30:60, 40:90:
        # (0+30)/2*5 + (80+110)/2*5 + 60*10 + (60+90)/2*10 = 1900 MiB-ns.
        table = prepare_memory.plan_cross_metrics(run, None)
        self.assertEqual(cross_values(table, "peak"), [110])
        self.assertAlmostEqual(cross_values(table, "integral")[0], 1900 / 1e9)
        self.assertAlmostEqual(cross_values(table, "average")[0], 1900 / 34)
        self.assertEqual(table.iloc[0][["mode", "merged", "scale", "query", "round"]].tolist(),
                         ["sequential", False, 2, "q1-1_1.pb", 1])

    def test_cross_metrics_per_round_of_the_plan_and_of_selected_operators(self):
        # Plan 2 repeats plan 1's events in round 2 with the window 20..40: on the points 20:110|60, 30:60, 40:90
        # 60*10 + (60+90)/2*10 = 1350 MiB-ns.
        events = pd.concat([EVENTS, EVENTS[EVENTS["plan"] == 1].assign(plan=2)])
        events[["value"]] = events[["value"]] * MIB
        structure = {1: Operator(1, OperatorName.MATERIALIZE, ()), 2: Operator(2, OperatorName.HASHJOIN, (1,))}
        run = make_run(events, [{"plan_id": 1, "query": "q", "round": 1, "warmup": False, "start_ns": 6, "end_ns": 40,
                                 "operators": structure},
                                {"plan_id": 2, "query": "q", "round": 2, "warmup": False, "start_ns": 20, "end_ns": 40,
                                 "operators": structure}], benchmark=CROSS_BENCHMARK)
        table = prepare_memory.plan_cross_metrics(run, None)
        self.assertEqual([round(value * 1e9, 6) for value in cross_values(table, "integral")], [1900, 1350])
        self.assertEqual(cross_values(table, "peak"), [110, 110])

        # Only the HASHJOIN operator 2: its temporary of 50 from 15 to 20, inside round 1's window only.
        table = prepare_memory.plan_cross_metrics(run, {OperatorName.HASHJOIN})
        self.assertEqual(cross_values(table, "peak"), [50, 50])
        self.assertEqual([round(value * 1e9, 6) for value in cross_values(table, "integral")], [250, 0])

    def test_cell_functions(self):
        # Non-merged rounds 40, 60, 50 (median 50); merged rounds 30, 45 (median 37.5).
        rows = cross_rows([(False, 2, "q", 40), (False, 2, "q", 60), (False, 2, "q", 50),
                           (True, 2, "q", 30), (True, 2, "q", 45)])
        self.assertAlmostEqual(prepare_memory.relative_change(rows), 100 * (37.5 / 50 - 1))
        self.assertAlmostEqual(prepare_memory.absolute_change(rows), -12.5)

        # Spread of the non-merged run: (60 - 40) / 50; a comparison without non-merged rows is NaN.
        self.assertAlmostEqual(prepare_memory.round_spread(rows[~rows["merged"]]), 40)
        self.assertTrue(np.isnan(prepare_memory.relative_change(rows[rows["merged"]])))

    def test_view_matrix_selects_panel_runs_and_leaves_missing_cells_nan(self):
        # q at SF 2 on both sides, at SF 50 only merged; r nowhere; another metric and mode must be ignored.
        table = cross_rows([(False, 2, "q", 50), (True, 2, "q", 30), (True, 50, "q", 9)])
        table = pd.concat([table, table.assign(metric="integral", value=1.0), table.assign(mode="concurrent")])
        matrix = prepare_memory.view_matrix(table, [("sequential", False), ("sequential", True)], "peak",
                                            prepare_memory.absolute_change, ["q", "r"], [2, 50])
        self.assertEqual((list(matrix.index), list(matrix.columns)), (["q", "r"], [2, 50]))
        self.assertEqual(matrix.loc["q", 2], -20)
        self.assertTrue(np.isnan(matrix.loc["q", 50]))
        self.assertTrue(matrix.loc["r"].isna().all())

        # A spread panel sees only its own run: the merged run has one round at SF 2 and SF 50, spread 0.
        spread = prepare_memory.view_matrix(table, [("sequential", True)], "peak", prepare_memory.round_spread,
                                            ["q"], [2, 50])
        self.assertEqual(spread.loc["q"].tolist(), [0, 0])

    def test_limits_from_config_or_data(self):
        panels = [("a", pd.DataFrame([[-3.0, np.nan], [2.0, 1.0]]))]
        self.assertEqual(prepare_memory.cross_scale_limits([-20, 20], panels, True), (-20, 20))
        self.assertEqual(prepare_memory.cross_scale_limits(None, panels, True), (-3, 3))
        self.assertEqual(prepare_memory.cross_scale_limits(None, panels, False), (0, 3))

    def test_cross_metrics_window_cuts_a_ramp_and_ends_on_a_jump(self):
        # Buffer ramps 10..30 to 60 and is freed at t=40, exactly at the window end. Window 20..40:
        # (30+60)/2*10 + 60*10 = 1050 MiB-ns; the free at the edge must not pull the last piece down.
        events = pd.DataFrame([(0, 1, 1, 0, 3, 0), (10, 1, 1, 100, 0, 1), (30, 1, 1, -40, 1, 1),
                               (40, 1, 1, -60, 2, 0), (40, 1, 1, 0, 3, 0)], columns=COLUMNS)
        events[["value"]] = events[["value"]] * MIB
        run = make_run(events, [{"plan_id": 1, "query": "q", "round": 1, "warmup": False, "start_ns": 20, "end_ns": 40}],
                       benchmark=CROSS_BENCHMARK)
        table = prepare_memory.plan_cross_metrics(run, None)
        self.assertAlmostEqual(cross_values(table, "peak")[0], 60)
        self.assertAlmostEqual(cross_values(table, "integral")[0], 1050 / 1e9)
        self.assertAlmostEqual(cross_values(table, "average")[0], 1050 / 20)


def samples_frame(seconds: list[float], rss_mib: list[float]) -> pd.DataFrame:
    return pd.DataFrame({"timestamp_ns": [int(s * 1e9) for s in seconds], "rss_bytes": [v * MIB for v in rss_mib]})


class TraceTests(unittest.TestCase):
    def test_round_trace_starts_at_first_plan_and_pads_half_a_second(self):
        # Plan 1.0..2.0 s; buffer of 100 MiB allocated at 1.0 s, shrunk to 60 MiB at 2.0 s. Baseline 100 MiB.
        events = pd.DataFrame([(1_000_000_000, 1, 1, 0, 3, 0), (1_000_000_000, 1, 1, 100 * MIB, 0, 1),
                               (2_000_000_000, 1, 1, -40 * MIB, 1, 1), (2_000_000_000, 1, 1, 0, 3, 0)], columns=COLUMNS)
        plans = [{"plan_id": 1, "query": "q", "round": 1, "warmup": False,
                  "start_ns": 1_000_000_000, "end_ns": 2_000_000_000}]
        samples = samples_frame([0.4, 0.6, 1.0, 1.5, 2.0, 2.4, 2.6], [100, 110, 120, 130, 140, 150, 160])
        trace = prepare_memory.round_trace(make_run(events, plans, samples), 1)

        # Samples in 0.5..2.5 s, relative to the plan start; allocation as steps, estimate ramps 1.0..2.0 s to 60.
        np.testing.assert_allclose(trace.t, [-0.4, 0, 0.5, 1.0, 1.4])
        np.testing.assert_allclose(trace.rss, [10, 20, 30, 40, 50])
        np.testing.assert_allclose(trace.allocation, [0, 100, 100, 60, 60])
        np.testing.assert_allclose(trace.estimate, [0, 0, 30, 60, 60])
        self.assertEqual((trace.plans, trace.operators), ([("q", 0.0, 1.0, False)], [("q", 0.0, 1.0)]))

    def test_mean_trace_warps_rounds_onto_mean_plan_boundaries(self):
        # Round 2: A 1..2 s, B 2..3 s. Round 3: A 5..7 s (twice as long), B 7..8 s. One sample per anchor.
        plans = [{"plan_id": 1, "query": "A", "round": 2, "start_ns": 1e9, "end_ns": 2e9},
                 {"plan_id": 2, "query": "B", "round": 2, "start_ns": 2e9, "end_ns": 3e9},
                 {"plan_id": 3, "query": "A", "round": 3, "start_ns": 5e9, "end_ns": 7e9},
                 {"plan_id": 4, "query": "B", "round": 3, "start_ns": 7e9, "end_ns": 8e9}]
        for plan in plans:
            plan.update(warmup=False, start_ns=int(plan["start_ns"]), end_ns=int(plan["end_ns"]))
        samples = samples_frame([0.5, 1, 2, 3, 3.5, 4.5, 5, 7, 8, 8.5], [100, 110, 120, 130, 100, 100, 130, 140, 150, 100])
        run = make_run(pd.DataFrame([], columns=COLUMNS), plans, samples,
                       benchmark={"setup": {"execution_mode": "sequential"}})
        trace = prepare_memory.mean_trace(run)

        # Anchors -0.5, 0, 1|1, 2, 2.5 and -0.5, 0, 2|2, 3, 3.5 average to -0.5, 0, 1.5, 2.5, 3.0; RSS 10/30, 20/40,
        # 30/50 at the plan boundaries average to 20, 30, 40.
        self.assertAlmostEqual(trace.t[0], -0.5)
        for seconds, mean in ((0, 20), (1.5, 30), (2.5, 40)):
            self.assertAlmostEqual(float(np.interp(seconds, trace.t, trace.rss)), mean, places=6)
        self.assertEqual(trace.plans, [("A", 0.0, 1.5, False), ("B", 1.5, 2.5, False)])
        self.assertIsNone(trace.allocation)


if __name__ == "__main__":
    unittest.main()
