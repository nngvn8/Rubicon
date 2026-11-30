"""Read files into raw structures. No checks: a missing or malformed section becomes None for validate to report."""
import json
from dataclasses import replace
from pathlib import Path

import pandas as pd

from helpers.structures import MemoryRun, Operator, OperatorName, Plan, TimingRun


def section(document, key: str):
    # document[key] if the document is a mapping, else None.
    return document.get(key) if isinstance(document, dict) else None


def load_timing_run(run: TimingRun) -> TimingRun:
    # Parsed results.json: the run settings (metadata.benchmark) and the per-query results.
    document = json.loads(run.results_path.read_text(encoding="utf-8"))
    return replace(run, benchmark=section(section(document, "metadata"), "benchmark"),
                   queries=section(document, "queries"))


def load_timing_runs(runs: list[TimingRun]) -> list[TimingRun]:
    return [load_timing_run(run) for run in runs]


def load_plan_structure(path: Path) -> dict[str, dict[int, Operator]]:
    # {query: {item: Operator}} from plan_structure.json, whose item ids are strings and names carry the OP_ prefix.
    document = json.loads(path.read_text(encoding="utf-8"))
    return {query: {int(item): Operator(int(item), OperatorName[raw["name"].removeprefix("OP_")],
                                        tuple(raw["dependencies"]))
                    for item, raw in items.items()}
            for query, items in document.items()}


def load_memory_run(run: MemoryRun) -> MemoryRun:
    # Summary metadata as dicts, plans as Plan objects, samples and events as tables.
    summary = json.loads(run.summary_path.read_text(encoding="utf-8"))
    metadata = section(summary, "metadata")
    raw_plans = section(summary, "plans")

    # Operators of each query; runs from before plan_structure.json have none.
    structure = load_plan_structure(run.structure_path) if run.structure_path else {}

    # Each plan gets the operators of its query; all rounds of one query share the same dict.
    plans = None
    if isinstance(raw_plans, list):
        plans = [Plan(plan_id=raw["plan_id"], query=raw["query"], round=raw["round"], warmup=raw["warmup"],
                      start_ns=raw["start_ns"], end_ns=raw.get("end_ns"), operators=structure.get(raw["query"]))
                 for raw in raw_plans]

    # The CSV column buf is called alloc_id here.
    events = pd.read_csv(run.events_path).rename(columns={"buf": "alloc_id"})
    return replace(run, benchmark=section(metadata, "benchmark"), memory=section(metadata, "memory"), plans=plans,
                   rss_samples=pd.read_csv(run.rss_path), events=events)


def load_memory_runs(runs: list[MemoryRun]) -> list[MemoryRun]:
    return [load_memory_run(run) for run in runs]
