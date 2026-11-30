"""Data structures passed between the pipeline steps.

A run is filled step by step: discover sets the paths, load the file contents, prepare_memory.prepare_curves the
curves. Metadata stays a plain dict, exactly as in the files: `benchmark` (run settings: the scalar ones in
`setup`, next to query_order and the groups optimizer_config, compilation, mat_merging; results.json adds
setup.plan_source) and `memory` (collector settings and statistics, memory runs only).
load does no checks, validate runs afterwards; the properties read the fields every step needs.
"""
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import NamedTuple

import numpy as np
import pandas as pd


@dataclass(kw_only=True)
class Run:
    directory: Path
    benchmark: dict | None = None  # metadata.benchmark: setup {session_id, scale_factor, ...}, mat_merging, ...

    @property
    def setup(self) -> dict:
        return self.benchmark.get("setup") or {}

    @property
    def settings(self) -> dict:
        # Every benchmark setting on one level: the setup fields next to the groups (optimizer_config, ...).
        groups = {key: value for key, value in self.benchmark.items() if key != "setup"}
        return {**self.setup, **groups}

    @property
    def scale_factor(self):
        return self.setup.get("scale_factor")

    @property
    def execution_mode(self):
        return self.setup.get("execution_mode")

    @property
    def workers_per_cu(self):
        return self.setup.get("workers_per_cu")

    @property
    def measured_rounds(self):
        return self.setup.get("measured_rounds")

    @property
    def merged_into_join(self):
        return (self.benchmark.get("mat_merging") or {}).get("into_join")


@dataclass(kw_only=True)
class TimingRun(Run):
    role: str  # "baseline" or "comparison"
    label: str
    results_path: Path
    queries: dict | None = None  # {query: {"samples": [{"round": int, <metric>: float | None}], "failures": [...]}}


class OperatorName(Enum):
    # Operator types of the plan files (WorkItem.proto OperatorType without the OP_ prefix), valued by proto number.
    FILTER = 1
    IDXSCAN = 2
    NLJ = 3
    HASHJOIN = 4
    MERGEJOIN = 5
    AGGREGATE = 6
    SETOPERATION = 7
    SORT = 8
    MAP = 9
    MATERIALIZE = 10
    GROUPBY = 11
    RESULT = 12
    HASHJOIN_MAT = 13


class Operator(NamedTuple):
    # One item of a plan, from plan_structure.json.
    item: int
    name: OperatorName
    dependencies: tuple[int, ...]  # item ids of the same plan this operator waits for


@dataclass
class Plan:
    # One submitted plan of memory_summary.json; times on the clock of the RSS samples.
    plan_id: int
    query: str
    round: int
    warmup: bool
    start_ns: int
    end_ns: int | None  # None if no response arrived
    operators: dict[int, Operator] | None = None  # by item id; None without plan_structure.json or entry for the query

    @property
    def completed(self) -> bool:
        return self.end_ns is not None


class OperatorKey(NamedTuple):
    plan: int
    item: int


@dataclass
class Curve:
    # Memory of one operator or one plan (sum of its operators), in bytes over nanoseconds.
    t: np.ndarray  # allocation step times
    allocation: np.ndarray  # requested capacity from each step time on
    estimate_t: np.ndarray  # estimate corner times; straight lines between corners
    estimate: np.ndarray
    start_ns: int  # operator: first temp snapshot; plan: earliest operator start
    end_ns: int  # operator: last temp snapshot; plan: latest operator end
    retained: float  # output bytes still held at the end; plan: sum over its operators


@dataclass(kw_only=True)
class MemoryRun(Run):
    summary_path: Path  # memory_summary.json
    rss_path: Path  # memory_samples.csv
    events_path: Path  # memtrack_events.csv
    structure_path: Path | None = None  # plan_structure.json; None for runs from before it was written
    memory: dict | None = None  # metadata.memory: baseline_bytes, max_gap_ms, errors, ...
    plans: list[Plan] | None = None
    rss_samples: pd.DataFrame | None = None  # timestamp_ns, rss_bytes: whole-CU RSS every few ms
    events: pd.DataFrame | None = None  # t_ns, plan, item, value, kind, alloc_id (CSV column buf)
    operator_curves: dict[OperatorKey, Curve] | None = None
    plan_curves: dict[int, Curve] | None = None  # by plan_id

    @property
    def baseline_bytes(self):
        return self.memory.get("baseline_bytes")

    @property
    def max_gap_ms(self) -> float:
        return self.memory.get("max_gap_ms", float("inf"))

    @property
    def measured_plans(self) -> dict[int, Plan]:
        # Completed plans of measured (non-warmup) rounds, by plan id.
        return {plan.plan_id: plan for plan in self.plans if not plan.warmup and plan.completed}


class PlanBar(NamedTuple):
    # Seconds relative to the trace start.
    query: str
    start: float
    end: float
    warmup: bool


class OperatorSegment(NamedTuple):
    query: str
    start: float
    end: float


@dataclass
class Trace:
    # Data of one memory figure, on one time axis.
    t: np.ndarray  # seconds relative to the trace start
    rss: np.ndarray  # MiB above the session baseline
    allocation: np.ndarray | None  # MiB; None without memtrack curves
    estimate: np.ndarray | None
    plans: list[PlanBar]
    operators: list[OperatorSegment]
    rss_band: tuple[np.ndarray, np.ndarray] | None = None  # RSS min and max over rounds (mean trace only)
