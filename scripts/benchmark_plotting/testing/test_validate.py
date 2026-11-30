import contextlib
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from helpers import notices
from helpers.structures import TimingRun
from pipelinesteps import validate


def make_run(role, queries=("q1.pb",), scale=2, rounds=2, mat_merging=None, **setup):
    samples = [{"round": 1, "total_response_time": 1.0}, {"round": 2, "total_response_time": 2.0}]
    setup = {"session_id": role, "created_at": f"{role}-{scale}", "workers_per_cu": 1, "scale_factor": scale,
             "measured_rounds": rounds, **setup}
    return TimingRun(role=role, label=role, directory=Path(f"/x/{role}"), results_path=Path(f"/x/{role}/results.json"),
                     benchmark={"setup": setup, "mat_merging": mat_merging or {}},
                     queries={query: {"samples": list(samples), "failures": []} for query in queries})


TIMING = {"baseline": {"label": "A"}, "comparison": {"label": "B"}, "metrics": ["total_response_time"]}


class ValidateLoadedTests(unittest.TestCase):
    def check(self, baseline, comparison, timing=TIMING):
        validate.validate_loaded([baseline, comparison], timing)

    def test_valid_pair_passes(self):
        self.check(make_run("baseline"), make_run("comparison"))

    def test_missing_structure_raises(self):
        broken = make_run("baseline")
        broken.queries = None
        with self.assertRaises(ValueError):
            self.check(broken, make_run("comparison"))

    def test_duplicate_round_raises(self):
        broken = make_run("baseline")
        broken.queries["q1.pb"]["samples"][1]["round"] = 1
        with self.assertRaises(ValueError):
            self.check(broken, make_run("comparison"))

    def test_negative_value_raises(self):
        broken = make_run("baseline")
        broken.queries["q1.pb"]["samples"][0]["total_response_time"] = -1
        with self.assertRaises(ValueError):
            self.check(broken, make_run("comparison"))

    def test_different_query_sets_raise(self):
        with self.assertRaises(ValueError):
            self.check(make_run("baseline"), make_run("comparison", queries=("q2.pb",)))

    def test_incompatible_scale_factor_raises(self):
        with self.assertRaises(ValueError):
            self.check(make_run("baseline"), make_run("comparison", scale=50))

    def test_equal_labels_raise(self):
        with self.assertRaises(ValueError):
            self.check(make_run("baseline"), make_run("comparison"), {**TIMING, "comparison": {"label": "A"}})

    def test_unknown_requested_query_raises(self):
        with self.assertRaises(ValueError):
            self.check(make_run("baseline"), make_run("comparison"), {**TIMING, "queries": ["q9.pb"]})

    def test_same_directory_raises(self):
        comparison = make_run("comparison")
        comparison.directory = Path("/x/baseline")
        with self.assertRaises(ValueError):
            self.check(make_run("baseline"), comparison)

    def test_unknown_metric_raises(self):
        with self.assertRaises(ValueError):
            self.check(make_run("baseline"), make_run("comparison"), {**TIMING, "metrics": ["wall_time"]})

    def test_duplicate_scale_factor_in_cross_scale_raises(self):
        runs = [make_run("baseline"), make_run("comparison"), make_run("baseline"), make_run("comparison")]
        timing = {**TIMING, "cross_scale": {"scaling_interval": None}}
        with self.assertRaises(ValueError):
            validate.validate_loaded(runs, timing, "cross_scale")

    def test_cross_scale_settings_drift_across_scales_raises(self):
        # mat_merging may differ inside a pair (notice); any other setting must match across scale factors.
        # The session id and creation time always differ and are ignored.
        def runs(source_at_50):
            return [make_run("baseline", scale=2, plan_source="a", mat_merging={"into_join": False}),
                    make_run("comparison", scale=2, plan_source="a", mat_merging={"into_join": True}),
                    make_run("baseline", scale=50, plan_source=source_at_50, mat_merging={"into_join": False}),
                    make_run("comparison", scale=50, plan_source=source_at_50, mat_merging={"into_join": True})]
        timing = {**TIMING, "cross_scale": {"scaling_interval": [2, 50]}}
        with contextlib.redirect_stderr(io.StringIO()):
            validate.validate_loaded(runs("a"), timing, "cross_scale")
            with self.assertRaises(ValueError):
                validate.validate_loaded(runs("b"), timing, "cross_scale")
        notices.take_notices()

    def test_cross_scale_needs_two_pairs_and_an_interval_inside_them(self):
        pairs = [make_run("baseline", scale=2), make_run("comparison", scale=2),
                 make_run("baseline", scale=50), make_run("comparison", scale=50)]
        for runs, interval in ((pairs[:2], None), (pairs, [2, 100])):
            with self.subTest(pairs=len(runs) // 2, interval=interval), self.assertRaises(ValueError):
                validate.validate_loaded(runs, {**TIMING, "cross_scale": {"scaling_interval": interval}}, "cross_scale")


class NoticeTests(unittest.TestCase):
    def test_metadata_difference_is_a_notice_not_an_error(self):
        notices.take_notices()
        with contextlib.redirect_stderr(io.StringIO()):
            validate.check_pair(make_run("baseline", plan_source="a"), make_run("comparison", plan_source="b"))
        self.assertEqual(len(notices.take_notices()), 1)

    def test_prepared_checks_report_counts_zero_median_and_few_observations(self):
        notices.take_notices()
        rows = [{"name": "A", "role": "baseline", "query": "q1.pb", "metric": "m", "n": 3, "expected": 4, "median": 0.0}]
        with contextlib.redirect_stderr(io.StringIO()):
            validate.validate_prepared(rows, min_ci_n=10, ci_requested=True)
        self.assertEqual(len(notices.take_notices()), 3)


if __name__ == "__main__":
    unittest.main()
