#!/usr/bin/env python3
"""Benchmark comparison plots.

    plot.py timing [--baseline DIR --comparison DIR --plots KIND ...]
    plot.py memory [--runs DIR ... --plots KIND ...]
    plot.py update-index

Pipeline: config -> discover -> load -> validate_loaded -> prepare -> validate_prepared -> render -> publish.
Defaults come from config.yaml; flags override its keys one to one.
"""
import sys
from pathlib import Path

from helpers.notices import take_notices
from pipelinesteps import (config, discover, load, prepare_memory, prepare_timing, publish, render_memory,
                           render_timing, validate)

# Plot kind -> (prepare function, render function). One row per plot kind.
# Memory kinds in RUN_KINDS are drawn per run; the others compare several runs in one batch.
MEMORY_KINDS = {
    "timeline": (prepare_memory.prepare_timeline, render_memory.render_memory),
    "mean": (prepare_memory.prepare_mean, render_memory.render_memory),
    "stacked": (prepare_memory.prepare_stacked, render_memory.render_memory),
    "overview": (prepare_memory.prepare_overview, render_memory.render_overview),
    "cross_scale": (prepare_memory.prepare_cross_scale, render_memory.render_cross_scale),
}
RUN_KINDS = ("timeline", "mean", "stacked")
TIMING_KINDS = {
    "change_ci": (prepare_timing.prepare_change_ci, render_timing.render_change_ci),
    "rounds": (prepare_timing.prepare_rounds, render_timing.render_rounds),
    "metric_comparison": (prepare_timing.prepare_metric_comparison, render_timing.render_metric_comparison),
    "metric_relationships": (prepare_timing.prepare_metric_relationships, render_timing.render_metric_relationships),
    "duration_exceedance": (prepare_timing.prepare_duration_exceedance, render_timing.render_duration_exceedance),
    "cross_scale": (prepare_timing.prepare_cross_scale, render_timing.render_cross_scale),
}


def run_timing_batch(timing: dict, kind: str, plots: list[str]) -> Path:
    # Discover, load and validate the runs of this batch.
    if kind == "cross_scale":
        runs = load.load_timing_runs(discover.discover_cross_scale(timing))
    else:
        runs = load.load_timing_runs(discover.discover_timing_pair(timing))
    validate.validate_loaded(runs, timing, kind)

    # Name the batch first: figure captions carry it.
    output_dir = Path(timing["output_dir"])
    if kind == "cross_scale":
        description = "_".join(part for part in (timing.get("name"), "cross-scale") if part)
    else:
        description = timing.get("name") or f"{runs[0]['label']}__vs__{runs[1]['label']}"
    name = publish.batch_name(output_dir, description)

    # Prepare: counts for the checks, then the data of every figure.
    queries = prepare_timing.select_queries(runs, timing)
    if kind == "cross_scale":
        metrics = [timing["cross_scale"]["metric"]]
        names = [f"SF {run['metadata']['scale_factor']}, {run['role']}" for run in runs]
        caption = prepare_timing.cross_scale_caption(runs, name)
    else:
        metrics = timing["metrics"]
        names = [run["label"] for run in runs]
        caption = prepare_timing.pair_caption(runs, name)
    counts = prepare_timing.observation_counts(runs, names, queries, metrics)
    prepared = {}
    for plot in plots:
        prepared[plot] = TIMING_KINDS[plot][0](runs, timing, queries)
    validate.validate_prepared(counts, timing["min_ci_n"], "change_ci" in plots)

    # Render every page of every plot kind.
    figures = {}
    for plot, pages in prepared.items():
        for relative_path, data in pages:
            figures[relative_path] = TIMING_KINDS[plot][1]({**data, "caption": caption})
            print(f"Rendered {relative_path}")

    # Publish figures with a manifest of inputs, config and notices.
    inputs = [{"role": run["role"], "label": run["label"], "path": str(run["results_path"]),
               "metadata": run["metadata"]} for run in runs]
    manifest = {"kind": "timing-cross-scale" if kind == "cross_scale" else "timing",
                "config": {**timing, "plots": plots}, "inputs": inputs, "queries": queries,
                "notices": take_notices()}
    return publish.publish(output_dir, name, figures, manifest)


def run_timing(timing: dict) -> None:
    # Ordinary plots share one batch; the cross-scale plot has its own inputs and batch.
    unknown = set(timing["plots"]) - set(TIMING_KINDS)
    if unknown:
        raise ValueError(f"Unknown plot kinds: {sorted(unknown)}")
    ordinary = [plot for plot in timing["plots"] if plot != "cross_scale"]
    if ordinary:
        print(f"Completed batch: {run_timing_batch(timing, 'pair', ordinary)}")
    if "cross_scale" in timing["plots"]:
        print(f"Completed batch: {run_timing_batch(timing, 'cross_scale', ['cross_scale'])}")


def run_memory_batch(runs: list[dict], memory: dict, plots: list[str], description: str) -> Path:
    # Prepare and render every figure of this batch.
    output_dir = Path(memory["output_dir"])
    name = publish.batch_name(output_dir, description)
    figures = {}
    for plot in plots:
        prepare, render = MEMORY_KINDS[plot]
        for relative_path, data in prepare(runs[0] if plot in RUN_KINDS else runs, memory):
            figures[relative_path] = render(data)
            print(f"Rendered {relative_path}")

    # Publish figures with a manifest of inputs, config and notices.
    inputs = [{"path": str(run["directory"]), "metadata": run["summary"]["metadata"]} for run in runs]
    manifest = {"kind": "memory", "config": {**memory, "plots": plots}, "inputs": inputs, "notices": take_notices()}
    return publish.publish(output_dir, name, figures, manifest)


def run_memory(memory: dict) -> None:
    unknown = set(memory["plots"]) - set(MEMORY_KINDS)
    if unknown:
        raise ValueError(f"Unknown plot kinds: {sorted(unknown)}")
    if not memory["runs"]:
        raise ValueError("memory: no runs configured (use --runs DIR ...)")

    # Discover, load and validate all runs.
    run_plots = [plot for plot in memory["plots"] if plot in RUN_KINDS]
    compare_plots = [plot for plot in memory["plots"] if plot not in RUN_KINDS]
    runs = load.load_memory_runs(discover.discover_memory_runs(memory))
    validate.validate_memory_loaded(runs, memory["plots"])

    # Curves of every run once, then the checks on them; each run keeps the per-run kinds it can draw.
    runs = [prepare_memory.prepare_curves(run) for run in runs]
    plots_per_run = [validate.validate_memory_prepared(run, run_plots) for run in runs]

    # Per-run kinds: one batch per run.
    for run, plots in zip(runs, plots_per_run):
        if plots:
            benchmark = run["summary"]["metadata"].get("benchmark", {})
            variant = "merged" if benchmark.get("variant", {}).get("materialize_into_join") else "unmerged"
            description = f"{benchmark.get('execution_mode')}_{variant}_sf{benchmark.get('scale_factor')}_" \
                          f"{run['directory'].name.split('_')[0]}"
            print(f"Completed batch: {run_memory_batch([run], memory, plots, description)}")

    # Comparison kinds: one batch for each kind over all runs.
    for plot in compare_plots:
        print(f"Completed batch: {run_memory_batch(runs, memory, [plot], plot.replace('_', '-'))}")


def main(argv: list[str]) -> int:
    # Config: YAML first, then flags on top.
    command, config_path, overrides = config.parse_flags(argv)
    try:
        settings = config.merge(config.parse_yaml(config_path), overrides)
        if command == "timing":
            run_timing(settings["timing"])
        elif command == "memory":
            run_memory(settings["memory"])
        elif command == "update-index":
            for section in ("timing", "memory"):
                print(f"Updated index: {publish.write_index(Path(settings[section]['output_dir']))}")
        else:
            raise ValueError(f"unknown command {command}")
    except (OSError, ValueError, KeyError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
