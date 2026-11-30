import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from helpers.structures import MemoryRun, Operator, OperatorName
from pipelinesteps import load


def write_run(directory: Path, structure: dict | None) -> MemoryRun:
    # A memory run with two plans of different queries; plan_structure.json only if structure is given.
    plans = [{"plan_id": 10, "query": "q1.pb", "round": 1, "warmup": False, "start_ns": 0, "end_ns": 5},
             {"plan_id": 20, "query": "q2.pb", "round": 1, "warmup": False, "start_ns": 5, "end_ns": 9}]
    (directory / "memory_summary.json").write_text(json.dumps({"metadata": {}, "plans": plans}), encoding="utf-8")
    (directory / "memory_samples.csv").write_text("timestamp_ns,rss_bytes\n0,1\n", encoding="utf-8")
    (directory / "memtrack_events.csv").write_text("t_ns,plan,item,value,kind,buf\n", encoding="utf-8")
    run = MemoryRun(directory=directory, summary_path=directory / "memory_summary.json",
                    rss_path=directory / "memory_samples.csv", events_path=directory / "memtrack_events.csv")
    if structure is not None:
        run.structure_path = directory / "plan_structure.json"
        run.structure_path.write_text(json.dumps(structure), encoding="utf-8")
    return run


class LoadPlanOperatorsTests(unittest.TestCase):
    def test_plans_get_the_operators_of_their_query(self):
        structure = {"q1.pb": {"1": {"name": "OP_FILTER", "dependencies": []},
                               "2": {"name": "OP_HASHJOIN_MAT", "dependencies": [1, 3]}}}
        with tempfile.TemporaryDirectory() as directory:
            plans = load.load_memory_run(write_run(Path(directory), structure)).plans

        # q1 is described by the structure, q2 is not.
        self.assertEqual(plans[0].operators, {1: Operator(1, OperatorName.FILTER, ()),
                                              2: Operator(2, OperatorName.HASHJOIN_MAT, (1, 3))})
        self.assertIsNone(plans[1].operators)

    def test_runs_without_structure_have_no_operators(self):
        with tempfile.TemporaryDirectory() as directory:
            plans = load.load_memory_run(write_run(Path(directory), None)).plans
        self.assertEqual([plan.operators for plan in plans], [None, None])


if __name__ == "__main__":
    unittest.main()
