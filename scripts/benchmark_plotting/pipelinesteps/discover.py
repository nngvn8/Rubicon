"""Resolve the configured directories into the list of runs to load."""
from pathlib import Path

from helpers.structures import MemoryRun, TimingRun

ROLES = ("baseline", "comparison")


def make_timing_run(role: str, label: str, directory: str) -> TimingRun:
    # A run is one benchmark directory; results.json must exist.
    path = Path(directory) / "results.json"
    if not path.is_file():
        raise FileNotFoundError(f"{path} does not exist")
    return TimingRun(directory=Path(directory), role=role, label=label, results_path=path)


def discover_timing_pair(timing: dict) -> list[TimingRun]:
    # The configured baseline and comparison, in that order.
    return [make_timing_run(role, timing[role]["label"], timing[role]["directory"]) for role in ROLES]


def discover_cross_scale(timing: dict) -> list[TimingRun]:
    # Baseline and comparison of every configured scale-factor pair.
    runs = []
    for pair in timing["cross_scale"]["pairs"]:
        for role in ROLES:
            runs.append(make_timing_run(role, timing[role]["label"], pair[role]))
    return runs


def discover_memory_runs(memory: dict) -> list[MemoryRun]:
    # Every run directory needs the summary, the RSS samples and the event log.
    runs = []
    for directory in memory["runs"]:
        run = MemoryRun(directory=Path(directory), summary_path=Path(directory) / "memory_summary.json",
                        rss_path=Path(directory) / "memory_samples.csv",
                        events_path=Path(directory) / "memtrack_events.csv")
        for path in (run.summary_path, run.rss_path, run.events_path):
            if not path.is_file():
                raise FileNotFoundError(f"{path} does not exist (memory runs need --memtrack data)")

        # The plan structure is optional: older runs do not have it.
        structure_path = Path(directory) / "plan_structure.json"
        if structure_path.is_file():
            run.structure_path = structure_path
        runs.append(run)
    return runs
