"""Read files into raw structures. No checks."""
import json

import pandas as pd


def load_timing_run(run: dict) -> dict:
    # Keep the parsed results.json next to the run description.
    document = json.loads(run["results_path"].read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        document = {}
    return {**run, "metadata": document.get("metadata"), "queries": document.get("queries")}


def load_timing_runs(runs: list[dict]) -> list[dict]:
    return [load_timing_run(run) for run in runs]


def load_memory_runs(runs: list[dict]) -> list[dict]:
    # Summary as parsed JSON, samples and events as tables; the CSV column buf is called alloc_id here.
    loaded = []
    for run in runs:
        summary = json.loads(run["files"]["summary"].read_text(encoding="utf-8"))
        samples = pd.read_csv(run["files"]["samples"])
        events = pd.read_csv(run["files"]["events"]).rename(columns={"buf": "alloc_id"})
        loaded.append({**run, "summary": summary, "samples": samples, "events": events})
    return loaded
