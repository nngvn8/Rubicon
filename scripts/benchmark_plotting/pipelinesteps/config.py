"""Configuration: YAML file plus command-line flags in, one JSON-compatible dict out.

The settings have the shape of config.yaml, with every path absolute:
    timing: baseline and comparison {directory, label}, metrics, queries, plots, queries_per_page,
            change_queries_per_page, min_ci_n, bootstrap {resamples, confidence, seed},
            cross_scale {metric, scaling_interval, color_limits, pairs [{baseline, comparison}]}, output_dir, name (optional)
    memory: runs [directory], plots, cross_scale {operators, metrics, color_limits, spread_limits}, output_dir
plot.py hands settings["timing"] or settings["memory"] to the steps; the runs they produce are in helpers/structures.py.
"""
import argparse
import copy
from pathlib import Path

import yaml

DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"

# Flag name -> (key path in the config, kind of value).
TIMING_FLAGS = {
    "baseline": (("timing", "baseline", "directory"), "path"),
    "comparison": (("timing", "comparison", "directory"), "path"),
    "baseline_label": (("timing", "baseline", "label"), "text"),
    "comparison_label": (("timing", "comparison", "label"), "text"),
    "metrics": (("timing", "metrics"), "list"),
    "queries": (("timing", "queries"), "list"),
    "plots": (("timing", "plots"), "list"),
    "min_ci_n": (("timing", "min_ci_n"), "int"),
    "output_dir": (("timing", "output_dir"), "path"),
}
MEMORY_FLAGS = {
    "runs": (("memory", "runs"), "paths"),
    "plots": (("memory", "plots"), "list"),
    "output_dir": (("memory", "output_dir"), "path"),
}


def parse_yaml(path: Path) -> dict:
    # Read the YAML file.
    path = Path(path).resolve()
    settings = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    base = path.parent

    # Make every path absolute, relative to the YAML file.
    timing = settings.get("timing", {})
    for role in ("baseline", "comparison"):
        if timing.get(role, {}).get("directory"):
            timing[role]["directory"] = str((base / timing[role]["directory"]).resolve())
    for pair in timing.get("cross_scale", {}).get("pairs", []):
        for role in ("baseline", "comparison"):
            pair[role] = str((base / pair[role]).resolve())
    if timing.get("output_dir"):
        timing["output_dir"] = str((base / timing["output_dir"]).resolve())
    memory = settings.get("memory", {})
    memory["runs"] = [str((base / run).resolve()) for run in memory.get("runs") or []]
    if memory.get("output_dir"):
        memory["output_dir"] = str((base / memory["output_dir"]).resolve())
    return settings


def parse_flags(argv: list[str]) -> tuple[str, Path, dict]:
    # Define the subcommands and their flags; unset flags stay out of the result.
    parser = argparse.ArgumentParser(description="Benchmark comparison plots")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("timing", "memory", "update-index"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    timing, memory = subparsers.choices["timing"], subparsers.choices["memory"]
    for sub, flags in ((timing, TIMING_FLAGS), (memory, MEMORY_FLAGS)):
        for flag, (_, kind) in flags.items():
            options = {"default": argparse.SUPPRESS, "dest": flag}
            if kind in ("list", "paths"):
                options.update(nargs="+")
            elif kind == "int":
                options.update(type=int)
            sub.add_argument("--" + flag.replace("_", "-"), **options)
    args = vars(parser.parse_args(argv))

    # Turn each given flag into a nested override with the same shape as the YAML.
    overrides: dict = {}
    for command, flags in (("timing", TIMING_FLAGS), ("memory", MEMORY_FLAGS)):
        if args["command"] != command:
            continue
        for flag, (keys, kind) in flags.items():
            if flag not in args:
                continue
            value = args[flag]
            if kind == "path":
                value = str(Path(value).resolve())
            elif kind == "paths":
                value = [str(Path(item).resolve()) for item in value]
            target = overrides
            for key in keys[:-1]:
                target = target.setdefault(key, {})
            target[keys[-1]] = value
    return args["command"], args["config"], overrides


def merge(yaml_settings: dict, overrides: dict) -> dict:
    # Copy the YAML settings, then let each flag replace its key.
    merged = copy.deepcopy(yaml_settings)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge(merged[key], value)
        else:
            merged[key] = value
    return merged
