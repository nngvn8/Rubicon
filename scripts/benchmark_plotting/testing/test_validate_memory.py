import contextlib
import io
import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from helpers import notices
from pipelinesteps import validate

EVENT_COLUMNS = ["t_ns", "plan", "item", "value", "kind", "alloc_id"]


def make_run(samples=None, events=None, plans=None):
    samples = samples if samples is not None else [(1, 10), (2, 20)]
    events = events if events is not None else [(1, 1, 1, 0, 3, 0)]
    return {"directory": Path("/x/run"),
            "summary": {"metadata": {"baseline_bytes": 5}, "plans": plans or []},
            "samples": pd.DataFrame(samples, columns=["timestamp_ns", "rss_bytes"]),
            "events": pd.DataFrame(events, columns=EVENT_COLUMNS),
            "curves": {"plans": {plan["plan_id"]: {} for plan in plans or []}}}


def benchmark_run(mode="sequential", scale=100, merged=None):
    # A valid run with benchmark metadata; merged=None leaves the variant unrecorded.
    run = make_run()
    run["summary"]["metadata"]["benchmark"] = {"execution_mode": mode, "scale_factor": scale}
    if merged is not None:
        run["summary"]["metadata"]["benchmark"]["variant"] = {"materialize_into_join": merged}
    return run


class ValidateMemoryTests(unittest.TestCase):
    def test_valid_run_passes(self):
        validate.validate_memory_loaded([make_run()], ["timeline"])

    def test_unordered_samples_raise(self):
        with self.assertRaises(ValueError):
            validate.validate_memory_loaded([make_run(samples=[(2, 10), (1, 20)])], ["timeline"])

    def test_empty_samples_raise(self):
        with self.assertRaises(ValueError):
            validate.validate_memory_loaded([make_run(samples=[])], ["timeline"])

    def test_alloc_without_buffer_id_raises(self):
        with self.assertRaises(ValueError):
            validate.validate_memory_loaded([make_run(events=[(1, 1, 1, 8, 0, 0)])], ["timeline"])

    def test_broken_summary_samples_or_events_raise(self):
        def drop_plans(run): run["summary"].pop("plans")
        def negative_baseline(run): run["summary"]["metadata"]["baseline_bytes"] = -1
        def negative_rss(run): run["samples"].loc[0, "rss_bytes"] = -1
        def missing_sample_column(run): run["samples"] = run["samples"].drop(columns="rss_bytes")
        def missing_event_column(run): run["events"] = run["events"].drop(columns="alloc_id")
        def unknown_event_kind(run): run["events"].loc[0, "kind"] = 7
        for breaks in (drop_plans, negative_baseline, negative_rss, missing_sample_column, missing_event_column,
                       unknown_event_kind):
            run = make_run()
            breaks(run)
            with self.subTest(breaks.__name__), self.assertRaises(ValueError):
                validate.validate_memory_loaded([run], ["timeline"])

    def test_dropped_events_are_a_notice(self):
        notices.take_notices()
        with contextlib.redirect_stderr(io.StringIO()):
            validate.validate_memory_loaded([make_run(events=[(1, 0, 0, 3, 4, 0)])], ["timeline"])
        self.assertEqual(len(notices.take_notices()), 1)

    def test_overview_rejects_two_variants_of_one_scale_even_with_cross_scale(self):
        # Merged and non-merged at the same SF are valid for cross_scale but would overwrite each other in overview.
        runs = [benchmark_run(merged=False), benchmark_run(merged=True)]
        validate.validate_memory_loaded(runs, ["cross_scale"])
        with self.assertRaises(ValueError):
            validate.validate_memory_loaded(runs, ["overview", "cross_scale"])

    def test_comparison_kinds_need_mode_scale_variant_and_matching_scales(self):
        cases = (("no mode", [benchmark_run(mode=None)], ["overview"]),
                 ("no variant", [benchmark_run()], ["cross_scale"]),
                 ("merged SF 50 without non-merged", [benchmark_run(scale=2, merged=False), benchmark_run(scale=2, merged=True),
                                                      benchmark_run(scale=50, merged=True)], ["cross_scale"]))
        for name, runs, plots in cases:
            with self.subTest(name), self.assertRaises(ValueError):
                validate.validate_memory_loaded(runs, plots)

    def test_mean_view_skipped_with_one_round(self):
        notices.take_notices()
        plans = [{"plan_id": 1, "round": 1, "warmup": False, "end_ns": 5}]
        with contextlib.redirect_stderr(io.StringIO()):
            kept = validate.validate_memory_prepared(make_run(plans=plans), ["mean", "stacked"])
        self.assertEqual(kept, ["stacked"])
        self.assertEqual(len(notices.take_notices()), 1)

    def test_mean_view_skipped_when_rounds_have_different_plan_counts(self):
        # The mean aligns rounds on plan boundaries, so every round needs the same number of plans.
        notices.take_notices()
        plans = [{"plan_id": 1, "round": 2, "warmup": False, "end_ns": 5},
                 {"plan_id": 2, "round": 2, "warmup": False, "end_ns": 6},
                 {"plan_id": 3, "round": 3, "warmup": False, "end_ns": 9}]
        with contextlib.redirect_stderr(io.StringIO()):
            kept = validate.validate_memory_prepared(make_run(plans=plans), ["mean", "stacked"])
        self.assertEqual(kept, ["stacked"])
        self.assertEqual(len(notices.take_notices()), 1)

    def test_measured_plan_without_curve_is_a_notice(self):
        notices.take_notices()
        plans = [{"plan_id": 1, "query": "q1", "round": 1, "warmup": False, "end_ns": 5},
                 {"plan_id": 2, "query": "q2", "round": 1, "warmup": False, "end_ns": 9}]
        run = make_run(plans=plans)
        del run["curves"]["plans"][2]
        with contextlib.redirect_stderr(io.StringIO()):
            kept = validate.validate_memory_prepared(run, ["stacked"])
        self.assertEqual(kept, ["stacked"])
        self.assertEqual(notices.take_notices(), [
            "run: no memtrack events for 1 measured plan(s), left out of allocation, estimate and medians: q2 round 1"])


if __name__ == "__main__":
    unittest.main()
