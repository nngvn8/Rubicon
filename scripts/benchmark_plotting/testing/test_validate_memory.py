import contextlib
import io
import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from helpers import notices
from helpers.structures import MemoryRun, Plan
from pipelinesteps import validate

EVENT_COLUMNS = ["t_ns", "plan", "item", "value", "kind", "alloc_id"]
DIRECTORY = Path("/x/run")


def make_plan(plan_id, round_number, end_ns, query="q"):
    return Plan(plan_id=plan_id, query=query, round=round_number, warmup=False, start_ns=0, end_ns=end_ns)


def make_run(samples=None, events=None, plans=None):
    # Every measured plan has a curve; the curves themselves are not read by validate.
    samples = samples if samples is not None else [(1, 10), (2, 20)]
    events = events if events is not None else [(1, 1, 1, 0, 3, 0)]
    return MemoryRun(directory=DIRECTORY, summary_path=DIRECTORY / "memory_summary.json",
                     rss_path=DIRECTORY / "memory_samples.csv", events_path=DIRECTORY / "memtrack_events.csv",
                     benchmark={"setup": {}}, memory={"baseline_bytes": 5}, plans=plans or [],
                     rss_samples=pd.DataFrame(samples, columns=["timestamp_ns", "rss_bytes"]),
                     events=pd.DataFrame(events, columns=EVENT_COLUMNS),
                     plan_curves={plan.plan_id: None for plan in plans or []})


def benchmark_run(mode="sequential", scale=100, merged=None):
    # A valid run with benchmark metadata; merged=None leaves mat_merging unrecorded.
    run = make_run()
    run.benchmark = {"setup": {"execution_mode": mode, "scale_factor": scale}}
    if merged is not None:
        run.benchmark["mat_merging"] = {"into_join": merged}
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
        def drop_plans(run): run.plans = None
        def drop_memory_metadata(run): run.memory = None
        def drop_setup(run): run.benchmark.pop("setup")
        def negative_baseline(run): run.memory["baseline_bytes"] = -1
        def negative_rss(run): run.rss_samples.loc[0, "rss_bytes"] = -1
        def missing_sample_column(run): run.rss_samples = run.rss_samples.drop(columns="rss_bytes")
        def missing_event_column(run): run.events = run.events.drop(columns="alloc_id")
        def unknown_event_kind(run): run.events.loc[0, "kind"] = 7
        for breaks in (drop_plans, drop_memory_metadata, drop_setup, negative_baseline, negative_rss, missing_sample_column,
                       missing_event_column, unknown_event_kind):
            run = make_run()
            breaks(run)
            with self.subTest(breaks.__name__), self.assertRaises(ValueError):
                validate.validate_memory_loaded([run], ["timeline"])

    def test_dropped_events_are_a_notice(self):
        notices.take_notices()
        with contextlib.redirect_stderr(io.StringIO()):
            validate.validate_memory_loaded([make_run(events=[(1, 0, 0, 3, 4, 0)])], ["timeline"])
        self.assertEqual(len(notices.take_notices()), 1)

    def test_overview_rejects_two_mat_mergings_of_one_scale_even_with_cross_scale(self):
        # Merged and non-merged at the same SF are valid for cross_scale but would overwrite each other in overview.
        runs = [benchmark_run(merged=False), benchmark_run(merged=True)]
        validate.validate_memory_loaded(runs, ["cross_scale"])
        with self.assertRaises(ValueError):
            validate.validate_memory_loaded(runs, ["overview", "cross_scale"])

    def test_comparison_kinds_need_mode_scale_mat_merging_and_matching_scales(self):
        cases = (("no mode", [benchmark_run(mode=None)], ["overview"]),
                 ("no mat_merging", [benchmark_run()], ["cross_scale"]),
                 ("merged SF 50 without non-merged", [benchmark_run(scale=2, merged=False), benchmark_run(scale=2, merged=True),
                                                      benchmark_run(scale=50, merged=True)], ["cross_scale"]))
        for name, runs, plots in cases:
            with self.subTest(name), self.assertRaises(ValueError):
                validate.validate_memory_loaded(runs, plots)

    def test_cross_scale_settings_need_known_names_and_plan_structure(self):
        # A merged and a non-merged run with one measured plan each, without plan_structure.json.
        runs = [benchmark_run(merged=False), benchmark_run(merged=True)]
        for run in runs:
            run.plans = [make_plan(1, 1, 5)]
        valid = {"metrics": ["peak"], "views": ["relative"], "limits": {"relative": [-20, 20]}, "operators": None}
        cases = (("unknown metric", {"metrics": ["median"]}),
                 ("unknown view", {"views": ["peak_diff"]}),
                 ("limits for an unknown view", {"limits": {"ratio": [0, 1]}}),
                 ("unknown operator", {"operators": ["JOIN"]}),
                 ("no plan_structure.json", {"operators": ["MATERIALIZE"]}))
        validate.validate_memory_loaded(runs, ["cross_scale"], valid)
        for name, change in cases:
            with self.subTest(name), self.assertRaises(ValueError):
                validate.validate_memory_loaded(runs, ["cross_scale"], {**valid, **change})

    def test_mean_view_skipped_with_one_round(self):
        notices.take_notices()
        plans = [make_plan(1, 1, 5)]
        with contextlib.redirect_stderr(io.StringIO()):
            kept = validate.validate_memory_prepared(make_run(plans=plans), ["mean", "stacked"])
        self.assertEqual(kept, ["stacked"])
        self.assertEqual(len(notices.take_notices()), 1)

    def test_mean_view_skipped_when_rounds_have_different_plan_counts(self):
        # The mean aligns rounds on plan boundaries, so every round needs the same number of plans.
        notices.take_notices()
        plans = [make_plan(1, 2, 5), make_plan(2, 2, 6), make_plan(3, 3, 9)]
        with contextlib.redirect_stderr(io.StringIO()):
            kept = validate.validate_memory_prepared(make_run(plans=plans), ["mean", "stacked"])
        self.assertEqual(kept, ["stacked"])
        self.assertEqual(len(notices.take_notices()), 1)

    def test_measured_plan_without_curve_is_a_notice(self):
        notices.take_notices()
        plans = [make_plan(1, 1, 5, query="q1"), make_plan(2, 1, 9, query="q2")]
        run = make_run(plans=plans)
        del run.plan_curves[2]
        with contextlib.redirect_stderr(io.StringIO()):
            kept = validate.validate_memory_prepared(run, ["stacked"])
        self.assertEqual(kept, ["stacked"])
        self.assertEqual(notices.take_notices(), [
            "run: no memtrack events for 1 measured plan(s), left out of allocation, estimate and medians: q2 round 1"])


if __name__ == "__main__":
    unittest.main()
