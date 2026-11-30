"""Resolve the configured directories into the list of runs to load."""
from pathlib import Path

ROLES = ("baseline", "comparison")


def make_run(role: str, label: str, directory: str, pair: int = 0) -> dict:
    # A run is one benchmark directory; results.json must exist.
    path = Path(directory) / "results.json"
    if not path.is_file():
        raise FileNotFoundError(f"{path} does not exist")
    return {"role": role, "label": label, "directory": Path(directory), "results_path": path, "pair": pair}


def discover_timing_pair(timing: dict) -> list[dict]:
    # The configured baseline and comparison, in that order.
    return [make_run(role, timing[role]["label"], timing[role]["directory"]) for role in ROLES]


def discover_cross_scale(timing: dict) -> list[dict]:
    # Baseline and comparison of every configured scale-factor pair.
    runs = []
    for index, pair in enumerate(timing["cross_scale"]["pairs"]):
        for role in ROLES:
            runs.append(make_run(role, timing[role]["label"], pair[role], index))
    return runs


def discover_memory_runs(memory: dict) -> list[dict]:
    # Every run directory needs the summary, the RSS samples and the event log.
    runs = []
    for directory in memory["runs"]:
        files = {"summary": Path(directory) / "memory_summary.json",
                 "samples": Path(directory) / "memory_samples.csv",
                 "events": Path(directory) / "memtrack_events.csv"}
        for path in files.values():
            if not path.is_file():
                raise FileNotFoundError(f"{path} does not exist (memory runs need --memtrack data)")
        runs.append({"directory": Path(directory), "files": files})
    return runs
